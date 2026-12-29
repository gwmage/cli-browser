import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .browser import BrowserError
from .page import clean_text
from .state import browser_session


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cli-browser", description="Browse HTTP pages in the terminal.")
    parser.add_argument("--session", type=Path, default=Path(".cli-browser.sqlite3"), help="Path to a session database.")
    parser.add_argument("--json", action="store_true", help="Write machine-readable JSON.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("open", help="Open an HTTP or HTTPS page.").add_argument("url")
    commands.add_parser("click", help="Follow a link from the current page.").add_argument("ref")
    commands.add_parser("back", help="Return to the previous page.")

    snapshot = commands.add_parser("snapshot", help="Read a window of page text and links.")
    snapshot.add_argument("--text-offset", type=int, default=0)
    snapshot.add_argument("--text-limit", type=int, default=6000)
    snapshot.add_argument("--link-offset", type=int, default=0)
    snapshot.add_argument("--link-limit", type=int, default=20)

    find = commands.add_parser("find", help="Find text on the current page.")
    find.add_argument("query")
    find.add_argument("--limit", type=int, default=15)

    commands.add_parser("reset", help="Clear cookies and page history for this session.")
    commands.add_parser("mcp", help="Serve the browser tools via MCP over stdio.")
    return parser


def _run(args: argparse.Namespace) -> dict:
    with browser_session(args.session) as browser:
        match args.command:
            case "open":
                return browser.open(args.url).snapshot()
            case "click":
                return browser.click(args.ref).snapshot()
            case "back":
                return browser.back().snapshot()
            case "snapshot":
                return browser.page.snapshot(
                    text_offset=args.text_offset,
                    text_limit=args.text_limit,
                    link_offset=args.link_offset,
                    link_limit=args.link_limit,
                )
            case "find":
                return browser.page.find(args.query, args.limit)
            case "reset":
                return browser.reset()
    raise AssertionError(f"Unknown command {args.command}")


def _display(result: dict) -> None:
    if result.get("reset"):
        print("Session cleared.")
        return

    if "matches" in result:
        print(result["url"])
        if not result["matches"]:
            print("No matches.")
        for item in result["matches"]:
            print(f"\n[{item['offset']}] {item['text']}")
        return

    if result["title"]:
        print(result["title"])
    print(f"HTTP {result['status']}  {result['url']}")
    if result["text"]:
        print(f"\n{result['text']}")
    if result["links"]:
        print()
        for link in result["links"]:
            print(f"[{link['ref']}] {link['text']}  {link['url']}")
    for kind in ("text", "link"):
        offset = result[f"next_{kind}_offset"]
        if offset is not None:
            print(f"\nMore {kind} via snapshot --{kind}-offset {offset}")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "mcp":
        try:
            from .mcp_server import serve
        except ModuleNotFoundError as exc:
            if exc.name != "mcp":
                raise
            print('Install the MCP extra with pip install -e ".[mcp]".', file=sys.stderr)
            return 1
        serve()
        return 0

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")

    try:
        result = _run(args)
    except (BrowserError, OSError, sqlite3.Error, ValueError) as exc:
        message = clean_text(str(exc))
        print(json.dumps({"error": message}, ensure_ascii=False) if args.json else message, file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        _display(result)
    return 0
