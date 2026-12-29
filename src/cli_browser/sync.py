from __future__ import annotations

import json
import os
from time import sleep
from urllib.parse import urlsplit

from .page import http_url
from .workspace import Workspace, WorkspaceError, _now

_CATEGORIES = ("memory", "routines")
_DEFINITION = ("name", "prompt", "interval_minutes", "config")
_LIMIT = 8 * 1024 * 1024
_MISSING = object()


class SyncTransientError(WorkspaceError):
    pass


def _empty() -> dict:
    return {section: {} for section in _CATEGORIES}


def _merge(base: dict, local: dict, remote: dict, preference: str | None = None) -> tuple[dict, list[dict]]:
    merged, conflicts = _empty(), []
    for section in _CATEGORIES:
        for name in sorted(base[section].keys() | local[section].keys() | remote[section].keys()):
            original = base[section].get(name, _MISSING)
            here = local[section].get(name, _MISSING)
            there = remote[section].get(name, _MISSING)
            if here == there or there == original:
                chosen = here
            elif here == original:
                chosen = there
            else:
                conflicts.append({"section": section, "name": name})
                chosen = there if preference == "remote" else here
            if chosen is not _MISSING:
                merged[section][name] = chosen
    return merged, conflicts


def _snapshot(db) -> dict:
    routines = (json.loads(row[0]) for row in db.execute("SELECT body FROM routines"))
    return {"memory": dict(db.execute("SELECT name, content FROM memory")),
            "routines": {row["name"]: {key: row[key] for key in _DEFINITION} for row in routines}}


def _valid(snapshot) -> bool:
    if not isinstance(snapshot, dict) or set(snapshot) != set(_CATEGORIES):
        return False
    memory, routines = snapshot["memory"], snapshot["routines"]
    if not isinstance(memory, dict) or not isinstance(routines, dict):
        return False
    if not all(name.strip() and isinstance(text, str) and text.strip() for name, text in memory.items()):
        return False
    return all(
        isinstance(row, dict) and set(row) == set(_DEFINITION) and name.strip() and row["name"] == name
        and isinstance(row["prompt"], str) and row["prompt"].strip()
        and type(row["interval_minutes"]) is int and row["interval_minutes"] > 0
        and isinstance(row["config"], dict)
        and isinstance(row["config"].get("model"), str) and row["config"]["model"].strip()
        and not row["config"].get("profile_dir")
        for name, row in routines.items()
    )


def _portable(snapshot: dict) -> dict:
    return {"memory": snapshot["memory"], "routines": {
        name: row | {"config": row["config"] | {"profile_dir": None}}
        for name, row in snapshot["routines"].items()
    }}


def _apply(db, previous: dict, updated: dict) -> None:
    for name in previous["memory"].keys() | updated["memory"].keys():
        if previous["memory"].get(name) == updated["memory"].get(name):
            continue
        if name in updated["memory"]:
            db.execute("INSERT OR REPLACE INTO memory VALUES (?, ?, ?)", (name, updated["memory"][name], _now()))
        else:
            db.execute("DELETE FROM memory WHERE name = ?", (name,))
        db.execute("DELETE FROM memory_vectors WHERE name = ?", (name,))
    for name in previous["routines"].keys() | updated["routines"].keys():
        if previous["routines"].get(name) == updated["routines"].get(name):
            continue
        if name not in updated["routines"]:
            db.execute("DELETE FROM routines WHERE name = ?", (name,))
            continue
        stored = db.execute("SELECT body FROM routines WHERE name = ?", (name,)).fetchone()
        old = json.loads(stored[0]) if stored else {}
        definition = updated["routines"][name]
        routine = definition | {
            "config": definition["config"] | {"profile_dir": old.get("config", {}).get("profile_dir")},
            "enabled": False, "last_task": old.get("last_task"),
            "next_run": _now() + definition["interval_minutes"] * 60,
        }
        Workspace._save_routine(db, routine)


def _components():
    try:
        import httpx
        from cryptography.fernet import Fernet, InvalidToken
    except ImportError as exc:
        raise WorkspaceError('Install device sync with pip install -e ".[sync]".') from exc
    return httpx, Fernet, InvalidToken


def _credentials() -> tuple[dict, tuple[str, str] | None]:
    token = os.getenv("CLI_BROWSER_SYNC_TOKEN")
    user = os.getenv("CLI_BROWSER_SYNC_USER")
    password = os.getenv("CLI_BROWSER_SYNC_PASSWORD")
    if (token and (user is not None or password is not None)) or (user is None) != (password is None):
        raise WorkspaceError("Configure either a sync Bearer token or a username and password.")
    return ({"Authorization": f"Bearer {token}"} if token else {}), (user, password) if user is not None else None


def _read(client, url: str, cipher, invalid_token) -> tuple[dict, str | None]:
    with client.stream("GET", url) as response:
        if response.status_code == 404:
            return _empty(), None
        if response.status_code != 200:
            error = SyncTransientError if response.status_code == 429 or response.status_code >= 500 else WorkspaceError
            raise error(f"Sync download returned HTTP {response.status_code}.")
        etag = response.headers.get("etag", "")
        if not etag.startswith('"') or not etag.endswith('"') or len(etag) < 2:
            raise WorkspaceError("The sync endpoint must return a strong ETag for existing snapshots.")
        data = bytearray()
        for chunk in response.iter_bytes():
            if len(data) + len(chunk) > _LIMIT:
                raise WorkspaceError("The sync snapshot exceeds the 8 MiB limit.")
            data.extend(chunk)
    try:
        document = json.loads(cipher.decrypt(bytes(data)))
    except (invalid_token, UnicodeError, ValueError) as exc:
        raise WorkspaceError("The remote snapshot could not be decrypted with the configured sync key.") from exc
    if not isinstance(document, dict) or document.get("version") != 1 or not _valid(document.get("data")):
        raise WorkspaceError("Unsupported sync snapshot format.")
    return document["data"], etag


def synchronize(workspace: Workspace, url: str, preference: str | None = None) -> dict:
    url = http_url(url)
    parts = urlsplit(url)
    if parts.fragment or parts.query or parts.path in {"", "/"} or parts.path.endswith("/"):
        raise WorkspaceError("Supply the HTTP(S) URL of a WebDAV file, without a query or fragment.")
    if parts.scheme != "https" and parts.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise WorkspaceError("A non-local sync endpoint requires HTTPS.")
    httpx, fernet, invalid_token = _components()
    key = os.getenv("CLI_BROWSER_SYNC_KEY", "")
    try:
        cipher = fernet(key.encode("ascii"))
    except ValueError as exc:
        raise WorkspaceError("Set CLI_BROWSER_SYNC_KEY to a key generated by sync key.") from exc
    headers, auth = _credentials()
    try:
        with httpx.Client(headers=headers, auth=auth, follow_redirects=False, timeout=25, trust_env=False) as client:
            for _ in range(3):
                remote, etag = _read(client, url, cipher, invalid_token)
                with workspace._db(write=True) as db:
                    row = db.execute("SELECT snapshot FROM sync_state WHERE remote = ?", (url,)).fetchone()
                    base = json.loads(row[0]) if row else _empty()
                    local = _portable(_snapshot(db))
                    merged, conflicts = _merge(base, local, remote, preference)
                    if conflicts and preference is None:
                        return {"status": "conflict", "conflicts": conflicts}
                    if merged != remote or etag is None:
                        payload = cipher.encrypt(json.dumps({"version": 1, "data": merged}, ensure_ascii=False).encode("utf-8"))
                        if len(payload) > _LIMIT:
                            raise WorkspaceError("The sync snapshot exceeds the 8 MiB limit.")
                        condition = {"If-Match": etag} if etag else {"If-None-Match": "*"}
                        with client.stream("PUT", url, content=payload,
                                           headers=condition | {"Content-Type": "application/octet-stream"}) as response:
                            if response.status_code == 412:
                                continue
                            if response.status_code not in {200, 201, 204}:
                                error = SyncTransientError if response.status_code == 429 or response.status_code >= 500 else WorkspaceError
                                raise error(f"Sync upload returned HTTP {response.status_code}.")
                    _apply(db, local, merged)
                    db.execute("INSERT OR REPLACE INTO sync_state VALUES (?, ?)", (url, json.dumps(merged)))
                    return {"status": "synced", "notes": len(merged["memory"]), "routines": len(merged["routines"]),
                            "resolved": conflicts}
    except httpx.RequestError as exc:
        raise SyncTransientError(f"WebDAV sync request failed ({type(exc).__name__}).") from exc
    raise SyncTransientError("The remote snapshot changed repeatedly. Run sync again.")


def add_sync_commands(commands) -> None:
    sync = commands.add_parser("sync", help="Synchronize encrypted workspace notes and routine definitions over WebDAV.")
    actions = sync.add_subparsers(dest="action", required=True)
    actions.add_parser("key", help="Generate a private encryption key for the sync group.")
    for action, description in (("run", "Merge local and remote workspace data."),
                                ("watch", "Keep the selected workspace synchronized while this process runs.")):
        run = actions.add_parser(action, help=description)
        run.add_argument("url")
        run.add_argument("--prefer", choices=("local", "remote"), help="Choose a side for conflicting edits.")
        if action == "watch":
            run.add_argument("--interval", type=int, default=60, metavar="SECONDS")


def sync_command(args) -> dict:
    if args.action == "key":
        _, fernet, _ = _components()
        return {"key": fernet.generate_key().decode("ascii")}
    workspace = Workspace(args.workspace)
    if args.action == "run":
        return synchronize(workspace, args.url, args.prefer)
    if args.interval < 1:
        raise WorkspaceError("The sync interval must be at least one second.")
    while True:
        try:
            result = synchronize(workspace, args.url, args.prefer)
        except SyncTransientError as exc:
            result = {"status": "retry", "error": str(exc)}
        if result["status"] == "conflict":
            return result
        print(json.dumps(result, ensure_ascii=True), flush=True)
        sleep(args.interval)
