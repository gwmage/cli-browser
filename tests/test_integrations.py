import asyncio
import base64
import json
import os
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cli_browser.desktop import DesktopError
from cli_browser.mac_desktop import MacDesktop
from cli_browser.messengers import Inbox, Message
from cli_browser.otp import otp_command, read_code
from cli_browser.passkeys import _invoke, _manage
from cli_browser.profiles import RequestSettings
from cli_browser.sync import synchronize
from cli_browser.vault import VaultError
from cli_browser.workspace import Workspace, WorkspaceError

try:
    import cryptography
    import httpx
except ImportError:
    cryptography = httpx = None

try:
    import fido2
    import pyotp
except ImportError:
    fido2 = pyotp = None


class IntegrationsTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))

    @unittest.skipIf(cryptography is None or httpx is None, "sync extra is not installed")
    def test_webdav_encrypted_sync_handles_conflicts_and_keeps_imported_routines_paused(self):
        from cryptography.fernet import Fernet

        class WebDAV(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body=b"", etag=None):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                if etag is not None:
                    self.send_header("ETag", etag)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                with self.server.lock:
                    if self.server.document is None:
                        self.reply(404)
                    else:
                        self.reply(200, self.server.document, self.server.etag)

            def do_PUT(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                with self.server.lock:
                    if self.server.fail_once:
                        self.server.fail_once = False
                        self.reply(412)
                        return
                    field, expected = ("If-None-Match", "*") if self.server.document is None else ("If-Match", self.server.etag)
                    if self.headers.get(field) != expected:
                        self.reply(412)
                        return
                    self.server.document = data
                    self.server.revision += 1
                    self.server.etag = f'"{self.server.revision}"'
                    self.reply(201)

        first, second = Workspace(self.directory / "one"), Workspace(self.directory / "two")
        first.remember("note", "original private text")
        first.add_routine("daily", 60, "do a task", {"model": "local-test", "profile_dir": "C:/local-only"})
        with ThreadingHTTPServer(("127.0.0.1", 0), WebDAV) as server:
            server.document, server.etag, server.revision, server.fail_once = None, None, 0, True
            server.lock = Lock()
            Thread(target=server.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{server.server_port}/sync.enc"
            try:
                with patch.dict("os.environ", {"CLI_BROWSER_SYNC_KEY": Fernet.generate_key().decode()}):
                    self.assertEqual(synchronize(first, url)["status"], "synced")
                    self.assertNotIn(b"original private text", server.document)
                    self.assertEqual(synchronize(second, url)["notes"], 1)
                    imported = second.list_routines()["routines"][0]
                    self.assertFalse(imported["enabled"])
                    self.assertIsNone(imported["config"]["profile_dir"])
                    self.assertEqual(first.list_routines()["routines"][0]["config"]["profile_dir"], "C:/local-only")
                    first.remember("note", "first edit")
                    second.remember("note", "second edit")
                    synchronize(first, url)
                    self.assertEqual(synchronize(second, url), {"status": "conflict",
                                                                "conflicts": [{"section": "memory", "name": "note"}]})
                    self.assertEqual(second.search_memory("")["entries"][0]["content"], "second edit")
                    synchronize(second, url, "remote")
                    self.assertEqual(second.search_memory("")["entries"][0]["content"], "first edit")
                    second.forget("note")
                    synchronize(second, url)
                    synchronize(first, url)
                    self.assertEqual(first.search_memory("")["entries"], [])
                with patch.dict("os.environ", {"CLI_BROWSER_SYNC_KEY": Fernet.generate_key().decode()}):
                    with self.assertRaisesRegex(WorkspaceError, "could not be decrypted"):
                        synchronize(first, url)
            finally:
                server.shutdown()

    def test_messenger_requires_user_and_channel_and_deduplicates_each_event(self):
        workspace = Workspace(self.directory)

        async def check():
            inbox = Inbox(workspace, {"model": "fixture"}, RequestSettings(), ["user"], ["channel"])
            reply = AsyncMock()
            with patch("cli_browser.messengers.run_task", new_callable=AsyncMock) as run:
                run.return_value = {"status": "completed", "answer": "fixture result"}
                await inbox.handle(Message("slack", "2", "unknown", "channel", "bad"), reply)
                await inbox.handle(Message("discord", "3", "user", "unknown", "bad"), reply)
                message = Message("telegram", "4", "user", "channel", "read public docs")
                await asyncio.gather(inbox.handle(message, reply), inbox.handle(message, reply))
                run.assert_awaited_once()
                reply.assert_awaited_once()
                self.assertIn("fixture result", reply.call_args.args[0])

        asyncio.run(check())
        self.assertEqual([item["prompt"] for item in workspace.list_tasks()["tasks"]], ["read public docs"])

    def test_mac_accessibility_limits_app_and_element_and_protects_password_fields(self):
        app = SimpleNamespace(bundleIdentifier=lambda: "com.example.approved", processIdentifier=lambda: 21, isTerminated=lambda: False)
        other = SimpleNamespace(bundleIdentifier=lambda: "com.example.other", processIdentifier=lambda: 22, isTerminated=lambda: False)
        nodes = {21: {"pid": 21, "AXWindows": ["main"]}, "main": {"pid": 21, "AXIdentifier": "window", "AXChildren": ["field", "password", "other"]},
                 "field": {"pid": 21, "AXIdentifier": "editor", "AXRole": "AXTextField"},
                 "password": {"pid": 21, "AXIdentifier": "secret", "AXSubrole": "AXSecureTextField"},
                 "other": {"pid": 22, "AXIdentifier": "excluded"}}
        edits = []
        desktop = MacDesktop.__new__(MacDesktop)
        desktop._workspace = SimpleNamespace(runningApplications=lambda: [app, other])
        desktop._allowed = {"com.example.approved"}
        desktop._ax = SimpleNamespace(AXUIElementCreateApplication=lambda pid: pid,
                                      AXUIElementGetPid=lambda item, _: (0, nodes[item]["pid"]),
                                      AXUIElementCopyAttributeValue=lambda item, name, _: (0, nodes[item].get(name)),
                                      AXUIElementSetAttributeValue=lambda node, key, text: edits.append((node, key, text)) or 0,
                                      AXUIElementPerformAction=lambda node, action: 0)
        windows = desktop.step({"action": "windows"})["windows"]
        self.assertEqual([window["bundle"] for window in windows], ["com.example.approved"])
        handle = windows[0]["handle"]
        controls = desktop.step({"action": "inspect", "handle": handle})["controls"]
        self.assertEqual([item["automation_id"] for item in controls], ["editor", "secret"])
        desktop.step({"action": "set_text", "handle": handle, "automation_id": "editor", "text": "hello"})
        self.assertEqual(edits, [("field", "AXValue", "hello")])
        with self.assertRaisesRegex(DesktopError, "non-password"):
            desktop.step({"action": "set_text", "handle": handle, "automation_id": "secret", "text": "blocked"})

    @unittest.skipIf(pyotp is None, "vault extra is not installed")
    def test_totp_stays_bound_to_its_origin_and_matches_a_standard_vector(self):
        entries = {}
        backend = SimpleNamespace(get_password=lambda *key: entries.get(key),
                                  set_password=lambda service, label, value: entries.__setitem__((service, label), value))
        args = SimpleNamespace(action="set", origin="https://login.example.test", label="work", replace=False)
        secret = base64.b32encode(b"12345678901234567890").decode("ascii")
        uri = f"otpauth://totp/Fixture:work?secret={secret}&digits=8&issuer=Fixture"
        with patch("cli_browser.otp._backend", return_value=backend), patch("cli_browser.otp._prompt_secret", return_value=uri):
            self.assertEqual(otp_command(args), {"label": "work", "saved": True})
            self.assertEqual(read_code(args.origin, "work", 59), {"label": "work", "code": "94287082", "valid_for_seconds": 1})
            with self.assertRaisesRegex(VaultError, "no saved TOTP"):
                read_code("https://other.example.test", "work", 59)

    @unittest.skipIf(fido2 is None, "vault extra is not installed")
    def test_webauthn_options_are_validated_by_the_relying_party_collector(self):
        from fido2.client import ClientError, DefaultClientDataCollector

        options = {"challenge": "dGVzdC1jaGFsbGVuZ2U"}
        origin = "https://example.test"

        def assertion(parsed):
            _, rp = DefaultClientDataCollector(origin).collect_client_data(parsed)
            self.assertEqual(rp, "example.test")
            return SimpleNamespace(get_assertions=lambda: [object()], get_response=lambda index: {"id": str(index)})

        args = SimpleNamespace(action="authenticate", origin=origin, account=None)
        client = SimpleNamespace(get_assertion=assertion)
        self.assertEqual(_invoke(client, args, options), {"id": "0"})
        with self.assertRaises(ClientError):
            _invoke(client, args, options | {"rpId": "other.test"})
        with self.assertRaisesRegex(VaultError, "--confirm"):
            _manage(SimpleNamespace(action="remove", confirm=False))
