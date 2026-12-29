from __future__ import annotations

import re

from curl_cffi import Curl, CurlError, CurlInfo, CurlOpt
from curl_cffi.curl import CURL_WRITEFUNC_ERROR
from curl_cffi.requests.impersonate import DEFAULT_CHROME

from .page import Page, http_url, parse_page

_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_HISTORY_SIZE = 11


class BrowserError(Exception):
    """A browser operation could not be completed."""


class Browser:
    def __init__(self, pages: list[Page] | None = None, cookies: list[bytes] | None = None):
        self.pages = list(pages or [])
        self.cookies = list(cookies or [])
        self._curl: Curl | None = None

    def __enter__(self) -> Browser:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._curl is not None:
            self._curl.close()
            self._curl = None

    def _connection(self) -> Curl:
        if self._curl is not None:
            return self._curl

        curl = Curl()
        try:
            if curl.impersonate(DEFAULT_CHROME):
                raise BrowserError("libcurl could not enable its Chrome profile.")
            curl.setopt(CurlOpt.PROTOCOLS_STR, b"http,https")
            curl.setopt(CurlOpt.REDIR_PROTOCOLS_STR, b"http,https")
            curl.setopt(CurlOpt.FOLLOWLOCATION, 1)
            curl.setopt(CurlOpt.MAXREDIRS, 10)
            curl.setopt(CurlOpt.CONNECTTIMEOUT, 8)
            curl.setopt(CurlOpt.TIMEOUT, 20)
            curl.setopt(CurlOpt.NOSIGNAL, 1)
            curl.setopt(CurlOpt.ACCEPT_ENCODING, b"")
            curl.setopt(CurlOpt.COOKIEFILE, b"")
            for cookie in self.cookies:
                curl.setopt(CurlOpt.COOKIELIST, cookie)
        except (CurlError, BrowserError):
            curl.close()
            raise

        self._curl = curl
        return curl

    @property
    def page(self) -> Page:
        if not self.pages:
            raise BrowserError("Open a page first.")
        return self.pages[-1]

    def open(self, url: str) -> Page:
        url = http_url(url)
        body = bytearray()
        exceeded = False

        def collect(chunk: bytes) -> int:
            nonlocal exceeded
            if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                exceeded = True
                return CURL_WRITEFUNC_ERROR
            body.extend(chunk)
            return len(chunk)

        try:
            curl = self._connection()
            curl.setopt(CurlOpt.URL, url.encode("ascii"))
            curl.setopt(CurlOpt.WRITEFUNCTION, collect)
            curl.perform()
            page = parse_page(
                http_url(curl.getinfo(CurlInfo.EFFECTIVE_URL).decode("utf-8")),
                curl.getinfo(CurlInfo.RESPONSE_CODE),
                curl.getinfo(CurlInfo.CONTENT_TYPE).decode("latin-1"),
                bytes(body),
            )
            cookies = curl.getinfo(CurlInfo.COOKIELIST)
        except CurlError as exc:
            self.close()
            if exceeded:
                raise BrowserError("The response exceeded 2 MiB.") from exc
            raise BrowserError(f"HTTP request failed. {exc}") from exc
        except BaseException:
            self.close()
            raise

        self.cookies = cookies
        self.pages.append(page)
        del self.pages[:-_HISTORY_SIZE]
        return page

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
