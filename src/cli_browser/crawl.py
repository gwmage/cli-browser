import json
from collections import deque
from urllib.parse import urldefrag

from .browser import Browser, BrowserError
from .page import Page, css_selector, document_base, http_url, resolve_url
from .profiles import origin


def _discovered_links(page: Page, link_selector, next_field: str | None) -> list[str]:
    if next_field:
        try:
            value = json.loads(page.text)
        except ValueError:
            return []
        for key in next_field.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        target = resolve_url(page.url, value) if isinstance(value, str) and value else None
        return [target] if target else []

    if link_selector is None:
        return [link.url for link in page.links]

    document = page.document()
    base = document_base(document, page.url)
    matches = []
    for node in link_selector.iselect(document):
        href = node.get("href")
        if isinstance(href, str) and href.strip() and not href.strip().startswith("#"):
            url = resolve_url(base, href.strip())
            if url:
                matches.append(url)
    return matches


def crawl_site(
    browser: Browser, url: str, *, max_pages: int = 10, max_depth: int = 2,
    selector: str | None = None, link_selector: str | None = None,
    next_field: str | None = None, authenticated: bool = False,
) -> dict:
    if not 1 <= max_pages <= 50 or not 0 <= max_depth <= 8:
        raise ValueError("Crawl pages must be 1–50 and depth 0–8.")
    if next_field is not None and (not all(next_field.split(".")) or link_selector is not None):
        raise ValueError("A JSON next field takes a dotted path and is used without a link selector.")
    if selector is not None:
        css_selector(selector)
    link_query = css_selector(link_selector) if link_selector is not None else None

    seed = urldefrag(http_url(url)).url
    scope = origin(seed)
    frontier = deque([(seed, 0)])
    seen = {seed}
    visited = set()
    pages, errors = [], []
    stopped = None
    attempts = 0

    while frontier and attempts < max_pages:
        target, depth = frontier.popleft()
        if target in visited:
            continue
        attempts += 1
        try:
            page = browser.fetch(target, authenticated=authenticated, same_origin=True)
        except BrowserError as exc:
            if depth == 0:
                raise
            errors.append({"url": target, "error": str(exc)})
            continue

        final_url = urldefrag(page.url).url
        if final_url in visited:
            continue
        visited.update((target, final_url))
        row = {"url": page.url, "status": page.status, "title": page.title, "depth": depth, "headers": page.headers}
        if selector is not None:
            extraction = page.select(selector, limit=5)
            row.update(elements=extraction["elements"], has_more_elements=extraction["has_more"])
        else:
            row.update(text=page.text[:2000], text_truncated=len(page.text) > 2000)
        pages.append(row)

        if page.status == 429:
            stopped = "rate_limited"
            break
        if depth == max_depth or not 200 <= page.status < 300:
            continue
        for found in _discovered_links(page, link_query, next_field):
            found = urldefrag(found).url
            if found not in seen and found not in visited and origin(found) == scope:
                seen.add(found)
                frontier.append((found, depth + 1))

    return {"seed": seed, "pages": pages, "errors": errors, "remaining": len(frontier), "stopped": stopped}
