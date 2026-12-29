import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from curl_cffi.requests.impersonate import (
    DEFAULT_CHROME,
    DEFAULT_CHROME_ANDROID,
    DEFAULT_FIREFOX,
    DEFAULT_SAFARI,
    DEFAULT_SAFARI_IOS,
)

from .page import http_url

DEFAULT_PROFILE = "chrome"
PROFILES = {
    "chrome": (DEFAULT_CHROME, "Desktop Chrome"),
    "firefox": (DEFAULT_FIREFOX, "Desktop Firefox"),
    "safari": (DEFAULT_SAFARI, "Safari on macOS"),
    "chrome-android": (DEFAULT_CHROME_ANDROID, "Chrome on Android"),
    "safari-ios": (DEFAULT_SAFARI_IOS, "Safari on iOS"),
    "plain": (None, "Native libcurl defaults"),
}

HeaderLines = tuple[tuple[str, bytes], ...]
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")


def origin(url: str) -> tuple[str, str | None, int]:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def available_profiles() -> dict:
    return {"profiles": [
        {"name": name, "description": label, "target": target, "default": name == DEFAULT_PROFILE}
        for name, (target, label) in PROFILES.items()
    ]}


def _header(line: str) -> tuple[str, bytes]:
    if _CONTROL.search(line):
        raise ValueError("Header lines must not contain control characters other than a tab.")

    name, separator, value = line.partition(":")
    if separator:
        stripped = value.strip(" \t")
        wire = f"{name}: {stripped}" if stripped else f"{name}:"
    elif line.endswith(";"):
        name = line[:-1]
        wire = line
    else:
        raise ValueError("Use 'Name: value' to set a header, 'Name:' to remove it, or 'Name;' to send an empty value.")
    if not _HEADER_NAME.fullmatch(name):
        raise ValueError("Invalid HTTP header name.")
    return name.lower(), wire.encode("utf-8")


@dataclass(frozen=True)
class RequestSettings:
    profile: str = DEFAULT_PROFILE
    default_headers: bool = True
    headers: HeaderLines = field(default=(), repr=False)
    header_origin: str | None = None

    @classmethod
    def create(
        cls, profile: str = DEFAULT_PROFILE, headers: list[str] | None = None,
        default_headers: bool = True, header_origin: str | None = None,
    ) -> "RequestSettings":
        if profile not in PROFILES:
            raise ValueError(f"Unknown profile. Choose from {', '.join(PROFILES)}.")
        if header_origin is not None:
            parts = urlsplit(http_url(header_origin))
            if parts.path not in {"", "/"} or parts.query or parts.fragment:
                raise ValueError("Header origin must contain a scheme and host with an optional port.")
            header_origin = f"{parts.scheme}://{parts.netloc}"
        return cls(profile, default_headers, tuple(_header(line) for line in headers or []), header_origin)

    @property
    def target(self) -> str | None:
        return PROFILES[self.profile][0]

    def summary(self) -> dict:
        return {
            "profile": self.profile,
            "default_headers": self.default_headers and self.target is not None,
            "headers": list(dict.fromkeys(name for name, _ in self.headers)),
            "header_origin": self.header_origin,
        }
