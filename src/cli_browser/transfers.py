import mimetypes
import os
import re
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from curl_cffi import Curl, CurlMime

DEFAULT_DOWNLOAD_BYTES = 64 * 1024 * 1024
_INVALID_PART = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class Upload:
    field: str
    path: Path


@dataclass(frozen=True)
class Multipart:
    fields: list[tuple[str, str]]
    files: list[Upload]

    @contextmanager
    def attach(self, curl: Curl):
        with closing(CurlMime(curl)) as mime:
            for name, value in self.fields:
                if not name or _INVALID_PART.search(name):
                    raise ValueError("Invalid multipart field name.")
                mime.addpart(name=name, data=value.encode("utf-8"))
            for file in self.files:
                if not file.field or _INVALID_PART.search(file.field) or _INVALID_PART.search(file.path.name):
                    raise ValueError("Invalid multipart field or file name.")
                if not file.path.is_file():
                    raise ValueError(f"Upload must be a local file. {file.path}")
                mime.addpart(
                    name=file.field,
                    filename=file.path.name,
                    local_path=file.path,
                    content_type=mimetypes.guess_type(file.path.name)[0] or "application/octet-stream",
                )
            mime.attach()
            yield


def mcp_file(path: str | Path) -> Path:
    configured = os.getenv("CLI_BROWSER_FILES_DIR")
    if not configured:
        raise ValueError("Set CLI_BROWSER_FILES_DIR to enable local file transfers in MCP.")
    root = Path(configured).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("CLI_BROWSER_FILES_DIR must point to a directory.")
    requested = Path(path)
    target = (root / requested).resolve()
    if requested.anchor or target == root or not target.is_relative_to(root):
        raise ValueError("Use a relative file path inside CLI_BROWSER_FILES_DIR.")
    return target
