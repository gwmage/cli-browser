import asyncio
import os
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from cli_browser.chromium import Chromium, ChromiumError
from cli_browser.desktop import DesktopError, WindowsDesktop
from cli_browser.vault import VaultError, read_login, vault_command


class OptionalBackendTests(unittest.TestCase):
    def test_desktop_rejects_controls_outside_approved_windows(self):
        desktop = WindowsDesktop.__new__(WindowsDesktop)
        edit = MagicMock()
        edit.element_info = SimpleNamespace(
            name="Draft", automation_id="content", control_type="Edit", element=SimpleNamespace(CurrentIsPassword=False),
        )
        window = MagicMock()
        window.handle = 10
        window.window_text.return_value = "Draft window"
        desktop._windows = lambda: iter([(window, "approved.exe")])
        desktop._elements = lambda _: iter([edit])

        with self.assertRaisesRegex(DesktopError, "outside the approved"):
            desktop.step({"action": "set_text", "handle": 99, "automation_id": "content", "text": "x"})
        self.assertEqual(desktop.step({"action": "inspect", "handle": 10})["controls"][0]["name"], "Draft")
        desktop.step({"action": "set_text", "handle": 10, "automation_id": "content", "text": "allowed"})
        edit.set_edit_text.assert_called_once_with("allowed")
        edit.element_info.element.CurrentIsPassword = True
        with self.assertRaisesRegex(DesktopError, "non-password"):
            desktop.step({"action": "set_text", "handle": 10, "name": "Draft", "text": "blocked"})

    def test_vault_uses_site_specific_storage_and_does_not_return_secrets(self):
        entries = {}
        backend = SimpleNamespace(
            get_password=lambda *key: entries.get(key),
            set_password=lambda service, label, value: entries.__setitem__((service, label), value),
        )
        with patch("cli_browser.vault._backend", return_value=backend), patch("cli_browser.vault.getpass", return_value="fixture-only"):
            args = SimpleNamespace(action="set", origin="https://example.test", label="test", replace=False, username="user")
            self.assertEqual(vault_command(args), {"label": "test", "saved": True})
            self.assertEqual(read_login("https://example.test:443/sign-in", "test"), ("user", "fixture-only"))
            with self.assertRaisesRegex(VaultError, "no saved login"):
                read_login("https://example.test:8443", "test")
            with self.assertRaisesRegex(VaultError, "require HTTPS"):
                read_login("http://example.test", "test")

    @unittest.skipUnless(os.getenv("CLI_BROWSER_TEST_CHROMIUM"), "requires the optional Chromium browser")
    def test_rendering_tabs_png_and_origin_bound_login(self):
        class Site(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/complete":
                    body = b"<h1>Signed in</h1>"
                else:
                    body = (b'<p id="state">initial</p><button id="update" onclick="state.innerText=\'rendered\'">Update</button>'
                            b'<form method="POST"><input id="username" name="user"><input type="password" '
                            b'id="password" name="password"><button id="submit">Login</button></form>')
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                self.server.posted = self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(303)
                self.send_header("Location", "/complete")
                self.end_headers()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Site) as server, TemporaryDirectory() as directory:
            origin = f"http://127.0.0.1:{server.server_port}"
            Thread(target=server.serve_forever, daemon=True).start()

            async def check():
                async with Chromium(Path(directory) / "profile", vault=True) as chromium:
                    self.assertEqual((await chromium.step({"action": "tabs"}))["tabs"], [])
                    tab = (await chromium.step({"action": "open", "url": origin}))["tab"]
                    await chromium.step({"action": "click", "selector": "#update"})
                    snapshot = await chromium.step({"action": "snapshot", "selector": "#state"})
                    self.assertEqual(snapshot["text"], "rendered")
                    self.assertTrue((await chromium.capture()).startswith(b"\x89PNG"))
                    with patch("cli_browser.vault.read_login", return_value=("fixture", "fake-password")):
                        await chromium.step({"action": "login", "label": "fixture", "username_selector": "#username",
                                             "password_selector": "#password", "submit_selector": "#submit"})
                        await chromium.step({"action": "wait", "selector": "h1"})
                    self.assertEqual(server.posted, b"user=fixture&password=fake-password")
                    await chromium.step({"action": "open", "url": origin, "tab": tab})
                    with patch("cli_browser.otp.read_code", return_value={"code": "123456"}):
                        result = await chromium.step({"action": "otp", "label": "fixture", "code_selector": "#password",
                                                      "submit_selector": "#submit"})
                        await chromium.step({"action": "wait", "selector": "h1"})
                    self.assertEqual(server.posted, b"user=&password=123456")
                    self.assertNotIn("123456", str(result))
                    await chromium.step({"action": "open", "url": origin, "tab": tab})
                    await chromium.step({"action": "evaluate", "script": "document.forms[0].action = 'https://example.test/'"})
                    with self.assertRaises(ChromiumError):
                        await chromium.step({"action": "login", "label": "fixture", "username_selector": "#username",
                                             "password_selector": "#password", "submit_selector": "#submit"})

            try:
                asyncio.run(check())
            finally:
                server.shutdown()
