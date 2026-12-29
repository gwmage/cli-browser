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
from .transfers import DEFAULT_DOWNLOAD_BYTES, Upload

_JSON_CONTROLS = {code: f"\\u{code:04x}" for code in range(0x7F, 0xA0)}


def _parser() -> argparse.ArgumentParser:
    from .messengers import add_messenger_commands
    from .otp import add_otp_commands
    from .passkeys import add_passkey_commands
    from .sync import add_sync_commands
    from .task_cli import add_task_commands
    from .vault import add_vault_commands

    parser = argparse.ArgumentParser(prog="cli-browser", description="Browse HTTP pages in the terminal.")
    parser.add_argument("--session", type=Path, default=Path(".cli-browser.sqlite3"), help="Path to a session database.")
    parser.add_argument("--json", action="store_true", help="Write machine-readable JSON.")
    parser.add_argument("--workspace", type=Path, default=Path(".cli-browser-work"), help="Directory for task history, notes, and routines.")
    parser.add_argument("--profile", "--preset", choices=PROFILES, default=DEFAULT_PROFILE, help="HTTP browser profile.")
    parser.add_argument("-H", "--header", action="append", metavar="NAME: VALUE", help="Override a request header. Repeat to add more.")
    parser.add_argument("--header-origin", help="Limit custom headers to this HTTP(S) origin.")
    parser.add_argument("--no-default-headers", action="store_true", help="Use the profile without its browser headers.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("profiles", help="List available browser profiles.")
    commands.add_parser("open", help="Open an HTTP or HTTPS page.").add_argument("url")
    commands.add_parser("click", help="Follow a link from the current page.").add_argument("ref")
    commands.add_parser("back", help="Return to the previous page.")
    commands.add_parser("forward", help="Return to a page after going back.")
    reload_cmd = commands.add_parser("reload", help="Refresh the current URL with a GET request.")
    reload_cmd.add_argument("--auth", action="store_true", help="Use the configured API bearer token.")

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
    select.add_argument("--offset", type=int, default=0)

    json_value = commands.add_parser("json-value", help="Extract a value from the current response using a JSON Pointer.")
    json_value.add_argument("pointer", nargs="?", default="", help="A JSON Pointer such as /data/0.")
    json_value.add_argument("--offset", type=int, default=0)
    json_value.add_argument("--limit", type=int, default=50)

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
    submit.add_argument("--file", action="append", default=[], metavar="FIELD=PATH", help="Attach a local file to a multipart form.")

    request = commands.add_parser("request", help="Call an HTTP API, including write methods.")
    request.add_argument("method", choices=("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"), type=str.upper)
    request.add_argument("url")
    data = request.add_mutually_exclusive_group()
    data.add_argument("--data", help="JSON request data. Use - to read from stdin.")
    data.add_argument("--data-file", type=Path, help="Read JSON request data from a UTF-8 file.")
    request.add_argument("--form", action="store_true", help="Send a JSON object as URL-encoded form data.")
    request.add_argument("--param", action="append", default=[], metavar="NAME=VALUE", help="Add a URL query parameter.")
    request.add_argument("--file", action="append", default=[], metavar="FIELD=PATH", help="Attach a local file and use multipart encoding.")
    request.add_argument("--auth", action="store_true", help="Use the configured API bearer token.")

    download = commands.add_parser("download", help="Save an HTTP response to a new local file.")
    download.add_argument("url")
    download.add_argument("-o", "--output", type=Path, required=True)
    download.add_argument("--max-bytes", type=int, default=DEFAULT_DOWNLOAD_BYTES)
    download.add_argument("--auth", action="store_true", help="Use the configured API bearer token.")

    commands.add_parser("reset", help="Clear cookies and page history for this session.")
    chromium = commands.add_parser("chromium", help="Run an optional headless Chromium script or interactive JSON line session.")
    chromium_input = chromium.add_mutually_exclusive_group()
    chromium_input.add_argument("--file", type=Path, help="Read a JSON array of browser actions from this file.")
    chromium_input.add_argument("--repl", action="store_true", help="Keep one browser alive and read actions one JSON object per line.")
    chromium.add_argument("--profile-dir", type=Path, help="Use a dedicated persistent Chromium profile.")
    chromium.add_argument("--storage-state", type=Path, help="Initialize an ephemeral context from a saved Playwright state.")
    chromium.add_argument("--vault", action="store_true", help="Allow Chromium to use saved origin-bound logins.")

    desktop = commands.add_parser("desktop", help="Control approved Windows or macOS applications.")
    allowed = desktop.add_mutually_exclusive_group(required=True)
    allowed.add_argument("--allow-app", type=Path, action="append", metavar="EXE")
    allowed.add_argument("--allow-bundle", action="append", metavar="BUNDLE_ID")
    desktop.add_argument("--file", type=Path, help="Read a JSON array of desktop actions.")

    mcp = commands.add_parser("mcp", help="Serve the browser tools via MCP over stdio.")
    mcp.add_argument("--chromium", action="store_true", help="Also expose optional headless Chromium tools.")
    mcp.add_argument("--chromium-profile-dir", type=Path)
    mcp.add_argument("--chromium-storage-state", type=Path)
    mcp.add_argument("--chromium-vault", action="store_true")
    mcp.add_argument("--desktop-app", type=Path, action="append", metavar="EXE", help="Allow control of a Windows application.")
    mcp.add_argument("--desktop-bundle", action="append", metavar="BUNDLE_ID", help="Allow control of a macOS application.")
    mcp.add_argument("--workspace-tools", action="store_true", help="Expose workspace tasks and memory over MCP.")
    mcp.add_argument("--http-port", type=int, help="Serve authenticated Streamable HTTP on loopback instead of stdio.")
    remote = commands.add_parser("remote", help="List or call tools on an authenticated remote MCP host.")
    remote.add_argument("url")
    remote.add_argument("tool", nargs="?", help="Omit to list the host's tools.")
    remote.add_argument("--args-file", type=Path, help="Read a tool's arguments from a JSON object file.")
    add_task_commands(commands)
    add_vault_commands(commands)
    add_otp_commands(commands)
    add_passkey_commands(commands)
    add_sync_commands(commands)
    add_messenger_commands(commands)
    return parser


def _group_values(values: list[str]) -> dict[str, list[str]]:
    fields: dict[str, list[str]] = {}
    for value in values:
        name, separator, content = value.partition("=")
        if not name or not separator:
            raise ValueError("Each input must have the form NAME=VALUE.")
        fields.setdefault(name, []).append(content)
    return fields


def _fields(values: list[str], omitted: list[str]) -> Fields:
    fields = _group_values(values)
    if fields.keys() & set(omitted):
        raise ValueError("A field cannot be both provided and omitted.")
    return fields | dict.fromkeys(omitted)


def _uploads(values: list[str]) -> list[Upload]:
    fields = _group_values(values)
    if any(not filename for paths in fields.values() for filename in paths):
        raise ValueError("An upload requires a path after the field name.")
    return [Upload(field, Path(filename).expanduser()) for field, paths in fields.items() for filename in paths]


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
            case "forward":
                return browser.forward().snapshot()
            case "reload":
                return browser.reload(authenticated=args.auth).snapshot()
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
                return browser.page.select(args.selector, args.attribute, args.limit, args.offset)
            case "json-value":
                return browser.page.json_value(args.pointer, args.offset, args.limit)
            case "crawl":
                return crawl_site(
                    browser, args.url, max_pages=args.max_pages, max_depth=args.max_depth,
                    selector=args.selector, link_selector=args.link_selector,
                    next_field=args.next_field, authenticated=args.auth,
                )
            case "forms":
                return list_forms(browser.page)
            case "submit":
                return submit_form(
                    browser, args.ref, _fields(args.field, args.omit_field), args.submitter, files=_uploads(args.file),
                ).snapshot()
            case "request":
                return browser.request(
                    args.method, args.url, _request_payload(args), form=args.form, authenticated=args.auth,
                    query=_group_values(args.param), files=_uploads(args.file),
                ).snapshot(text_limit=24000)
            case "download":
                return browser.download(args.url, args.output, authenticated=args.auth, max_bytes=args.max_bytes)
            case "reset":
                return browser.reset()
    raise AssertionError(f"Unknown command {args.command}")


def _display(result: dict) -> None:
    if result.get("reset"):
        print("Session cleared.")
        return

    if "path" in result and "bytes" in result:
        print(f"Saved {result['bytes']} bytes to {result['path']}")
        return

    if "matches" in result:
        print(result["url"])
        if not result["matches"]:
            print("No matches.")
        for item in result["matches"]:
            print(f"\n[{item['offset']}] {item['text']}")
        return

    if "status" not in result or "title" not in result:
        print(json.dumps(result, ensure_ascii=False, indent=2).translate(_JSON_CONTROLS))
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
    from .task_cli import TASK_COMMANDS, run_task_command

    args = _parser().parse_args(argv)
    if args.command != "mcp":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")

    try:
        if args.command == "chromium":
            import asyncio

            from .chromium import chromium_cli

            return asyncio.run(chromium_cli(args.profile_dir, args.storage_state, args.file, args.repl, args.vault))
        if args.command == "desktop":
            from .desktop import desktop_cli

            return desktop_cli(args.allow_app or [], args.file, args.allow_bundle)
        settings = RequestSettings.create(args.profile, args.header, not args.no_default_headers, args.header_origin)
        if args.command == "messenger":
            from .messengers import messenger_command

            return messenger_command(args, settings)
        if args.command == "mcp":
            try:
                from .mcp_server import serve
            except ModuleNotFoundError as exc:
                if exc.name != "mcp":
                    raise
                print('Install the MCP extra with pip install -e ".[mcp]".', file=sys.stderr)
                return 1
            if not args.chromium and (args.chromium_profile_dir or args.chromium_storage_state or args.chromium_vault):
                raise ValueError("Specify mcp --chromium before adding its profile, storage state, or vault settings.")
            serve(settings, chromium=args.chromium, profile_dir=args.chromium_profile_dir,
                  storage_state=args.chromium_storage_state, workspace_dir=args.workspace if args.workspace_tools else None,
                  http_port=args.http_port, vault=args.chromium_vault, desktop_apps=args.desktop_app,
                  desktop_bundles=args.desktop_bundle)
            return 0
        if args.command == "remote":
            import asyncio

            from .remote import remote_call

            arguments = json.loads(args.args_file.read_text(encoding="utf-8-sig")) if args.args_file else None
            result = asyncio.run(remote_call(args.url, args.tool, arguments))
        elif args.command == "vault":
            from .vault import vault_command

            result = vault_command(args)
        elif args.command == "otp":
            from .otp import otp_command

            result = otp_command(args)
        elif args.command == "passkey":
            from .passkeys import passkey_command

            result = passkey_command(args)
        elif args.command == "sync":
            from .sync import sync_command

            result = sync_command(args)
        else:
            result = run_task_command(args, settings) if args.command in TASK_COMMANDS else _run(args, settings)
    except KeyboardInterrupt:
        return 130
    except (BrowserError, OSError, sqlite3.Error, ValueError) as exc:
        message = clean_text(str(exc))
        print(json.dumps({"error": message}, ensure_ascii=False) if args.json else message, file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False).translate(_JSON_CONTROLS))
    elif args.command == "exec" or (args.command == "session" and args.action == "resume"):
        print(result.get("answer") or result.get("error") or f"Task {result['status']}.")
    else:
        _display(result)
    if args.command == "exec" or (args.command == "session" and args.action == "resume"):
        return 0 if result["status"] == "completed" else 1
    if args.command == "remote" and result.get("isError"):
        return 1
    if args.command == "sync" and result.get("status") == "conflict":
        return 1
    return 0
