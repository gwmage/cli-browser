from __future__ import annotations

import json
import os
import re
from contextlib import closing, nullcontext
from time import monotonic
from urllib.parse import urlencode, urldefrag, urlsplit

from curl_cffi import Curl, CurlError, CurlInfo, CurlOpt
from curl_cffi.curl import CURL_WRITEFUNC_ERROR

from .page import Page, clean_text, http_url, parse_page, resolve_url
from .profiles import HeaderLines, RequestSettings, origin

_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_HISTORY_SIZE = 11
_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
_REDIRECTS = {301, 302, 303, 307, 308}
_VISIBLE_HEADERS = {"location", "link", "etag", "retry-after", "allow"}


class BrowserError(Exception):
    """A browser operation could not be completed."""


def _bearer(url: str) -> bytes:
    token = os.environ.get("CLI_BROWSER_API_TOKEN", "")
    configured = os.environ.get("CLI_BROWSER_API_ORIGIN", "")
    if not token or not configured:
        raise BrowserError("Set CLI_BROWSER_API_ORIGIN and CLI_BROWSER_API_TOKEN for authenticated requests.")
    expected = origin(http_url(configured))
    if expected != origin(url):
        raise BrowserError("This URL is outside the configured API origin.")
    if expected[0] != "https" and expected[1] not in {"localhost", "127.0.0.1", "::1"}:
        raise BrowserError("Bearer authentication requires HTTPS for remote hosts.")
    if not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
        raise BrowserError("The configured bearer token contains invalid characters.")
    return f"Authorization: Bearer {token}".encode("ascii")


class Browser:
    def __init__(
        self, pages: list[Page] | None = None, cookies: list[bytes] | None = None,
        *, settings: RequestSettings | None = None,
    ):
        self.pages = list(pages or [])
        self.cookies = list(cookies or [])
        self._settings = settings or RequestSettings()
        self._curl: Curl | None = None

    def __enter__(self) -> Browser:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._curl is not None:
            self._curl.close()
            self._curl = None

    def configure(self, settings: RequestSettings) -> dict:
        if settings.headers and settings.header_origin is None:
            raise ValueError("Set a header origin when applying custom headers to an ongoing session.")
        if settings.profile != self._settings.profile or settings.default_headers != self._settings.default_headers:
            self.close()
        self._settings = settings
        return settings.summary()

    def _connection(self) -> Curl:
        if self._curl is not None:
            return self._curl

        curl = Curl()
        try:
            curl.setopt(CurlOpt.COOKIEFILE, b"")
            for cookie in self.cookies:
                curl.setopt(CurlOpt.COOKIELIST, cookie)
        except CurlError:
            curl.close()
            raise

        self._curl = curl
        return curl

    @property
    def page(self) -> Page:
        if not self.pages:
            raise BrowserError("Open a page first.")
        return self.pages[-1]

    def _transfer(
        self, curl: Curl, url: str, method: str, body: bytes | None,
        content_type: str, authorization: bytes | None, deadline: float,
        form_source: str | None, overrides: HeaderLines,
    ) -> tuple[int, str, dict[str, str], bytes]:
        time_left = int((deadline - monotonic()) * 1000)
        if time_left <= 0:
            raise BrowserError("HTTP request timed out.")
        # Reset request options while retaining libcurl's cookies and connections.
        curl.reset()
        target = self._settings.target
        if target is not None and curl.impersonate(target, self._settings.default_headers):
            raise BrowserError(f"libcurl could not enable the {self._settings.profile} profile.")
        curl.setopt(CurlOpt.PROTOCOLS_STR, b"http,https")
        curl.setopt(CurlOpt.CONNECTTIMEOUT_MS, min(8000, time_left))
        curl.setopt(CurlOpt.TIMEOUT_MS, time_left)
        curl.setopt(CurlOpt.NOSIGNAL, 1)
        curl.setopt(CurlOpt.ACCEPT_ENCODING, b"")
        curl.setopt(CurlOpt.COOKIEFILE, b"")
        curl.setopt(CurlOpt.URL, url.encode("ascii"))

        generated: dict[str, bytes] = {}
        if authorization is not None:
            generated["authorization"] = authorization
        if form_source is not None:
            source = urlsplit(form_source)
            generated["origin"] = f"Origin: {source.scheme}://{source.netloc}".encode("ascii")
            if origin(form_source) == origin(url):
                generated["referer"] = f"Referer: {urldefrag(form_source).url}".encode("ascii")
        if method == "HEAD":
            curl.setopt(CurlOpt.NOBODY, 1)
        elif body is not None or method in {"POST", "PUT", "PATCH"}:
            data = body if body is not None else b""
            curl.setopt(CurlOpt.POSTFIELDSIZE, len(data))
            curl.setopt(CurlOpt.POSTFIELDS, data)
            if content_type:
                generated["content-type"] = f"Content-Type: {content_type}".encode("ascii")
        if method != "GET":
            curl.setopt(CurlOpt.CUSTOMREQUEST, method.encode("ascii"))
        for name, _ in overrides:
            generated.pop(name, None)
        request_headers = [*generated.values(), *(wire for _, wire in overrides)]
        if request_headers:
            curl.setopt(CurlOpt.HTTPHEADER, request_headers)

        response = bytearray()
        headers: dict[str, str] = {}
        exceeded = False

        def collect(chunk: bytes) -> int:
            nonlocal exceeded
            if len(response) + len(chunk) > _MAX_RESPONSE_BYTES:
                exceeded = True
                return CURL_WRITEFUNC_ERROR
            response.extend(chunk)
            return len(chunk)

        def collect_header(line: bytes) -> int:
            if line.startswith(b"HTTP/"):
                headers.clear()
            name, _, value = line.decode("latin-1").partition(":")
            name = name.lower()
            if name in _VISIBLE_HEADERS:
                value = clean_text(value.strip())
                headers[name] = f"{headers[name]}, {value}" if name == "link" and name in headers else value
            return len(line)

        curl.setopt(CurlOpt.WRITEFUNCTION, collect)
        curl.setopt(CurlOpt.HEADERFUNCTION, collect_header)
        try:
            curl.perform()
        except CurlError as exc:
            if exceeded:
                raise BrowserError("The response exceeded 2 MiB.") from exc
            raise
        return (
            curl.getinfo(CurlInfo.RESPONSE_CODE),
            curl.getinfo(CurlInfo.CONTENT_TYPE).decode("latin-1"),
            headers,
            bytes(response),
        )

    def fetch(
        self, url: str, method: str = "GET", body: bytes | None = None, content_type: str = "",
        *, authenticated: bool = False, same_origin: bool = False, form_source: str | None = None,
    ) -> Page:
        url = http_url(url)
        method = method.upper()
        if method not in _METHODS:
            raise BrowserError(f"HTTP method must be one of {', '.join(_METHODS)}.")
        if method in {"GET", "HEAD"} and body is not None:
            raise BrowserError("GET and HEAD take parameters in the URL.")
        initial_origin = origin(url)
        scope = self._settings.header_origin
        custom = self._settings.headers if scope is None or origin(scope) == initial_origin else ()
        custom_names = {name for name, _ in custom}
        if authenticated and custom_names & {"authorization", "host"}:
            raise BrowserError("Use either the managed API token or a custom Authorization or Host header.")
        authorization = _bearer(url) if authenticated else None
        isolate = "host" in custom_names
        deadline = monotonic() + 20

        try:
            # libcurl uses a custom Host for cookie matching, so use a separate cookie jar for that request.
            connection = closing(Curl()) if isolate else nullcontext(self._connection())
            with connection as curl:
                for hop in range(11):
                    status, media_type, headers, response = self._transfer(
                        curl, url, method, body, content_type, authorization, deadline,
                        form_source if hop == 0 else None, custom if origin(url) == initial_origin else (),
                    )
                    target = resolve_url(url, headers["location"]) if status in _REDIRECTS and headers.get("location") else None
                    if target is None:
                        break
                    next_method = method
                    if (status == 303 and method != "HEAD") or (status in {301, 302} and method == "POST"):
                        next_method = "GET"
                    if origin(target) != initial_origin and (same_origin or authorization or next_method not in {"GET", "HEAD"}):
                        break
                    if hop == 10:
                        raise BrowserError("HTTP request exceeded 10 redirects.")
                    if next_method != method:
                        body, content_type = None, ""
                    method, url = next_method, target

                effective_url = curl.getinfo(CurlInfo.EFFECTIVE_URL).decode("utf-8")
                page = parse_page(http_url(effective_url), status, media_type, response, headers)
                if not isolate:
                    self.cookies = curl.getinfo(CurlInfo.COOKIELIST)
        except CurlError as exc:
            self.close()
            raise BrowserError(f"HTTP request failed. {exc}") from exc
        except BaseException:
            self.close()
            raise

        return page

    def remember(self, page: Page) -> Page:
        self.pages.append(page)
        del self.pages[:-_HISTORY_SIZE]
        return page

    def open(self, url: str) -> Page:
        return self.remember(self.fetch(url))

    def request(self, method: str, url: str, payload=None, *, form: bool = False, authenticated: bool = False) -> Page:
        body, content_type = None, ""
        if payload is not None and form:
            if not isinstance(payload, dict):
                raise ValueError("Form request data must be a JSON object.")
            body = urlencode(payload, doseq=True).encode("ascii")
            content_type = "application/x-www-form-urlencoded"
        elif payload is not None:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            content_type = "application/json"
        return self.remember(self.fetch(url, method, body, content_type, authenticated=authenticated))

    def click(self, ref: str) -> Page:
        links = self.page.links
        if re.fullmatch(r"l[1-9][0-9]{0,8}", ref):
            index = int(ref[1:]) - 1
            if index < len(links):
                return self.open(links[index].url)
        raise BrowserError("Link reference is missing from the current page.")

    def back(self) -> Page:
        if len(self.pages) < 2:
            raise BrowserError("There is no previous page.")
        self.pages.pop()
        return self.page

    def reset(self) -> dict:
        self.close()
        self.pages.clear()
        self.cookies.clear()
        return {"reset": True}
