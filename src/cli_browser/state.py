import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path

from .browser import Browser
from .page import Link, Page
from .profiles import RequestSettings


def _read_pages(records: list[dict]) -> list[Page]:
    return [Page(**(page | {"links": [Link(**link) for link in page["links"]]})) for page in records]


@contextmanager
def browser_session(path: Path, *, settings: RequestSettings | None = None) -> Iterator[Browser]:
    # Reserve a fresh session file with user-only permissions on POSIX.
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS browser_state "
            "(id INTEGER PRIMARY KEY CHECK (id = 1), pages TEXT, cookies TEXT)"
        )
        row = db.execute("SELECT pages, cookies FROM browser_state WHERE id = 1").fetchone()
        history = json.loads(row[0]) if row else []
        if isinstance(history, list):
            history = {"pages": history, "forward": []}
        pages = _read_pages(history["pages"])
        forward = _read_pages(history["forward"])
        cookies = [bytes.fromhex(cookie) for cookie in json.loads(row[1])] if row else []

        with Browser(pages, cookies, settings=settings, forward_pages=forward) as browser:
            yield browser
            if browser.pages != pages or browser.forward_pages != forward or browser.cookies != cookies:
                db.execute(
                    "INSERT OR REPLACE INTO browser_state (id, pages, cookies) VALUES (1, ?, ?)",
                    (
                        json.dumps({
                            "pages": [asdict(page) for page in browser.pages],
                            "forward": [asdict(page) for page in browser.forward_pages],
                        }, ensure_ascii=False),
                        json.dumps([cookie.hex() for cookie in browser.cookies]),
                    ),
                )
