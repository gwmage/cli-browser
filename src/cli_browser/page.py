from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from email.message import Message
from itertools import islice
from urllib.parse import quote, urljoin, urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag
from soupsieve import SelectorSyntaxError, compile as compile_selector

_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_WHITESPACE = re.compile(r"\s+")
_BLOCK_TAGS = frozenset(
    "address article aside blockquote br dd details div dl dt figcaption figure "
    "footer h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section summary "
    "table td th tr ul".split()
)


def clean_text(text: str) -> str:
    return _CONTROLS.sub("", text)


def http_url(value: str) -> str:
    value = value.strip()
    if any(c in value for c in "\t\r\n\\") or _CONTROLS.search(value):
        raise ValueError("The URL contains invalid characters.")
    parts = urlsplit(value)
    hostname = parts.hostname
    if parts.scheme not in {"http", "https"} or not hostname:
        raise ValueError("Enter an absolute HTTP or HTTPS URL.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Enter a URL without embedded credentials.")
    port = parts.port
    if port == 0:
        raise ValueError("The URL port must be between 1 and 65535.")
    netloc = f"[{hostname}]" if ":" in hostname else hostname.encode("idna").decode("ascii")
    if port is not None:
        netloc = f"{netloc}:{port}"
    return quote(parts._replace(netloc=netloc).geturl(), safe=":/?#[]@!$&'()*+,;=%")


def resolve_url(base: str, target: str) -> str | None:
    try:
        return http_url(urljoin(base, target))
    except ValueError:
        return None


def document_base(document: BeautifulSoup, url: str) -> str:
    base = document.find("base", href=True)
    return (resolve_url(url, base["href"]) if base else None) or url


def css_selector(selector: str):
    try:
        return compile_selector(selector)
    except (SelectorSyntaxError, NotImplementedError) as exc:
        raise ValueError(f"Invalid CSS selector. {exc}") from exc


def _html_text(root: Tag) -> str:
    pieces = []
    nodes: list[tuple[Tag | NavigableString | None, bool]] = [(root, False)]
    while nodes:
        node, preformatted = nodes.pop()
        if node is None:
            pieces.append("\n")
        elif type(node) is NavigableString:
            pieces.append(str(node) if preformatted else _WHITESPACE.sub(" ", str(node)))
        elif isinstance(node, Tag):
            if node.name in _BLOCK_TAGS:
                pieces.append("\n")
                nodes.append((None, False))
            preformatted = preformatted or node.name == "pre"
            nodes.extend((child, preformatted) for child in reversed(node.contents))

    lines = clean_text("".join(pieces)).splitlines()
    return "\n".join(line.rstrip() for line in lines if line.strip())


@dataclass(frozen=True)
class Link:
    ref: str
    text: str
    url: str


@dataclass(frozen=True)
class Page:
    url: str
    status: int
    content_type: str
    title: str
    text: str
    links: list[Link]
    markup: str = field(default="", repr=False)
    headers: dict[str, str] = field(default_factory=dict)

    def document(self) -> BeautifulSoup:
        return BeautifulSoup(self.markup, "html.parser")

    def select(self, selector: str, attribute: str | None = None, limit: int = 20) -> dict:
        if not 1 <= limit <= 100:
            raise ValueError("Selection limit must be between 1 and 100.")
        matches = []
        for element in css_selector(selector).select(self.document(), limit=limit + 1):
            value = element.get(attribute) if attribute else element.get_text(" ", strip=True)
            if isinstance(value, list):
                value = " ".join(value)
            if value is not None:
                value = clean_text(str(value))
            matches.append({
                "tag": element.name,
                "value": value[:2000] if value is not None else None,
                "truncated": value is not None and len(value) > 2000,
            })
        return {"url": self.url, "selector": selector, "elements": matches[:limit], "has_more": len(matches) > limit}

    def snapshot(
        self,
        text_offset: int = 0,
        text_limit: int = 6000,
        link_offset: int = 0,
        link_limit: int = 20,
    ) -> dict:
        if text_offset < 0 or link_offset < 0:
            raise ValueError("Offsets must be non-negative.")
        if not 0 <= text_limit <= 24000 or not 0 <= link_limit <= 100:
            raise ValueError("Text limit must be 0–24000 and link limit 0–100.")

        text_end = text_offset + text_limit
        link_end = link_offset + link_limit
        return {
            "url": self.url,
            "status": self.status,
            "content_type": self.content_type,
            "title": self.title,
            "headers": self.headers,
            "text": self.text[text_offset:text_end],
            "links": [asdict(link) for link in self.links[link_offset:link_end]],
            "next_text_offset": text_end if text_limit and text_end < len(self.text) else None,
            "next_link_offset": link_end if link_limit and link_end < len(self.links) else None,
        }

    def find(self, query: str, limit: int = 15) -> dict:
        if not query.strip() or not 1 <= limit <= 50:
            raise ValueError("Enter a search query and a limit between 1 and 50.")
        matches = re.finditer(re.escape(query), self.text, re.IGNORECASE)
        hits = [
            {
                "offset": match.start(),
                "text": self.text[max(0, match.start() - 70):match.end() + 70].strip(),
            }
            for match in islice(matches, limit)
        ]
        return {"url": self.url, "query": query, "matches": hits}


def parse_page(
    url: str, status: int, content_type: str, body: bytes, headers: dict[str, str] | None = None,
) -> Page:
    header = Message()
    header["Content-Type"] = content_type
    media_type = header.get_content_type() if content_type else ""
    if not body:
        return Page(url, status, media_type, "", "", [], headers=headers or {})
    charset = header.get_content_charset()
    html = media_type in {"text/html", "application/xhtml+xml"}
    if not media_type:
        html = body.lstrip().startswith(b"<")

    if not html:
        text = ""
        if media_type.startswith("text/") or media_type.endswith(("/json", "+json", "/xml", "+xml")):
            try:
                text = body.decode(charset or "utf-8", errors="replace")
            except LookupError:
                text = body.decode("utf-8", errors="replace")
        return Page(url, status, media_type, "", clean_text(text), [], headers=headers or {})

    soup = BeautifulSoup(body, "html.parser", from_encoding=charset)
    title = clean_text(soup.title.get_text(" ", strip=True)) if soup.title else ""
    base_url = document_base(soup, url)
    markup = body.decode(soup.original_encoding or "utf-8", errors="replace")

    for tag in soup.select("head, script, style, template, svg, [hidden], [aria-hidden=true]"):
        if tag.parent is not None:
            tag.decompose()

    root = soup.body or soup
    links = []
    for anchor in root.find_all("a", href=True):
        target = anchor["href"].strip()
        destination = resolve_url(base_url, target) if target and not target.startswith("#") else None
        if destination is None:
            continue
        label = anchor.get_text(" ", strip=True) or anchor.get("aria-label")
        if not label:
            image = anchor.find("img", alt=True)
            label = image["alt"] if image else anchor.get("title")
        links.append(Link(f"l{len(links) + 1}", clean_text(label or destination), destination))

    return Page(url, status, media_type or "text/html", title, _html_text(root), links, markup, headers or {})
