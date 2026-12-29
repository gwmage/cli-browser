import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .browser import BrowserError
from .crawl import crawl_site
from .forms import Fields, list_forms, submit_form
from .page import clean_text
from .profiles import DEFAULT_PROFILE, PROFILES, RequestSettings, available_profiles
from .state import browser_session


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cli-browser", description="Browse HTTP pages in the terminal.")
    parser.add_argument("--session", type=Path, default=Path(".cli-browser.sqlite3"), help="Path to a session database.")
    parser.add_argument("--json", action="store_true", help="Write machine-readable JSON.")
    parser.add_argument("--profile", "--preset", choices=PROFILES, default=DEFAULT_PROFILE, help="HTTP browser profile.")
    parser.add_argument("-H", "--header", action="append", metavar="NAME: VALUE", help="Override a request header. Repeat to add more.")
    parser.add_argument("--header-origin", help="Limit custom headers to this HTTP(S) origin.")
    parser.add_argument("--no-default-headers", action="store_true", help="Use the profile without its browser headers.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("profiles", help="List available browser profiles.")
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

    select = commands.add_parser("select", help="Extract elements from the current HTML using CSS.")
    select.add_argument("selector")
    select.add_argument("--attribute", help="Return this attribute in place of element text.")
    select.add_argument("--limit", type=int, default=20)

    crawl = commands.add_parser("crawl", help="Follow same-origin links and collect page data.")
    crawl.add_argument("url")
    crawl.add_argument("--max-pages", type=int, default=10)
    crawl.add_argument("--max-depth", type=int, default=2)
    crawl.add_argument("--selector", help="CSS selector for content to extract from each page.")
    crawl.add_argument("--link-selector", help="CSS selector for links to follow.")
    crawl.add_argument("--next-field", help="Dotted JSON path containing the next page URL.")
    crawl.add_argument("--auth", action="store_true", help="Use the configured API bearer token.")

    commands.add_parser("forms", help="List fields and buttons for the current HTML forms.")
    submit = commands.add_parser("submit", help="Submit a form on the current page.")
    submit.add_argument("ref")
    submit.add_argument("--field", action="append", default=[], metavar="NAME=VALUE")
    submit.add_argument("--omit-field", action="append", default=[], metavar="NAME")
    submit.add_argument("--submitter", help="Send the action for this submit button.")

    request = commands.add_parser("request", help="Call an HTTP API, including write methods.")
    request.add_argument("method", choices=("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"), type=str.upper)
    request.add_argument("url")
    data = request.add_mutually_exclusive_group()
    data.add_argument("--data", help="JSON request data. Use - to read from stdin.")
    data.add_argument("--data-file", type=Path, help="Read JSON request data from a UTF-8 file.")
    request.add_argument("--form", action="store_true", help="Send a JSON object as URL-encoded form data.")
    request.add_argument("--auth", action="store_true", help="Use the configured API bearer token.")

    commands.add_parser("reset", help="Clear cookies and page history for this session.")
    commands.add_parser("mcp", help="Serve the browser tools via MCP over stdio.")
    return parser


def _fields(values: list[str], omitted: list[str]) -> Fields:
    fields: dict[str, list[str]] = {}
    for value in values:
        name, separator, content = value.partition("=")
        if not name or not separator:
            raise ValueError("Each field must have the form NAME=VALUE.")
        fields.setdefault(name, []).append(content)
    if fields.keys() & set(omitted):
        raise ValueError("A field cannot be both provided and omitted.")
    return fields | dict.fromkeys(omitted)


def _request_payload(args: argparse.Namespace):
    if args.data_file is not None:
        return json.loads(args.data_file.read_text(encoding="utf-8-sig"))
    if args.data == "-":
        return json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    return json.loads(args.data) if args.data is not None else None


def _run(args: argparse.Namespace, settings: RequestSettings) -> dict:
    if args.command == "profiles":
        return available_profiles()

    with browser_session(args.session, settings=settings) as browser:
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
            case "select":
                return browser.page.select(args.selector, args.attribute, args.limit)
            case "crawl":
                return crawl_site(
                    browser, args.url, max_pages=args.max_pages, max_depth=args.max_depth,
                    selector=args.selector, link_selector=args.link_selector,
                    next_field=args.next_field, authenticated=args.auth,
                )
            case "forms":
                return list_forms(browser.page)
            case "submit":
                return submit_form(browser, args.ref, _fields(args.field, args.omit_field), args.submitter).snapshot()
            case "request":
                return browser.request(
                    args.method, args.url, _request_payload(args), form=args.form, authenticated=args.auth,
                ).snapshot(text_limit=24000)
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

    if "status" not in result:
        print(json.dumps(result, ensure_ascii=False, indent=2))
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
    if args.command != "mcp":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")

    try:
        settings = RequestSettings.create(args.profile, args.header, not args.no_default_headers, args.header_origin)
        if args.command == "mcp":
            try:
                from .mcp_server import serve
            except ModuleNotFoundError as exc:
                if exc.name != "mcp":
                    raise
                print('Install the MCP extra with pip install -e ".[mcp]".', file=sys.stderr)
                return 1
            serve(settings)
            return 0
        result = _run(args, settings)
    except (BrowserError, OSError, sqlite3.Error, ValueError) as exc:
        message = clean_text(str(exc))
        print(json.dumps({"error": message}, ensure_ascii=False) if args.json else message, file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        _display(result)
    return 0
