import json
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs

from cli_browser.browser import Browser, BrowserError
from cli_browser.crawl import crawl_site
from cli_browser.forms import list_forms, submit_form
from cli_browser.profiles import RequestSettings


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, status, text="", content_type="text/html", **headers):
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            self.respond(200, """<main><article><h1>First</h1></article>
                <a class="next" href="/two">Next</a><a class="next" href="/two#top">Duplicate</a>
                <a class="next" href="/leave">Redirect</a></main>
                <form id="editor" method="post" action="/unused">
                    <input type="hidden" name="csrf" value="a123">
                    <fieldset disabled><input name="ignored" value="ignored"></fieldset>
                    <textarea name="message">draft</textarea>
                    <input type="checkbox" name="visible" value="yes" checked>
                    <button name="action" value="publish" formaction="/publish">Publish</button>
                </form><input form="editor" name="label" value="outside form">""",
                Set_Cookie="session=active; Path=/")
        elif self.path == "/two":
            self.respond(200, '<article><h1>Second</h1></article><a class="next" href="/">Return</a>')
        elif self.path == "/leave":
            self.respond(302, Location=self.server.external_url)
        elif self.path == "/saved":
            self.respond(200, "<p>Saved</p>")
        elif self.path == "/pages/1":
            self.respond(200, '{"paging":{"next":"/pages/2"}}', "application/json")
        elif self.path == "/pages/2":
            self.respond(200, '{"paging":{}}', "application/json")
        elif self.path == "/headers":
            names = {name.lower() for name in self.headers.keys()}
            received = {name: self.headers.get_all(name) for name in names}
            self.respond(200, json.dumps(received), "application/json")
        elif self.path == "/headers-next":
            self.respond(302, Location="/headers")
        elif self.path == "/headers-external":
            self.respond(302, Location=self.server.external_url.rsplit("/", 1)[0] + "/headers")
        else:
            self.handle_api()

    def do_POST(self):
        if self.path == "/publish":
            fields = parse_qs(self.read_body().decode("ascii"))
            self.server.form_result = (fields, self.headers.get("Cookie"), self.headers.get("Origin"))
            self.respond(303, Location="/saved")
        else:
            self.handle_api()

    def read_body(self):
        return self.rfile.read(int(self.headers.get("Content-Length", "0")))

    def handle_api(self):
        if self.path == "/out":
            self.read_body()
            self.server.external_hits.append(self.headers.get("Authorization"))
            self.respond(200)
            return
        if self.headers.get("Authorization") != "Bearer local-test-token":
            self.respond(401)
            return
        data = self.read_body()
        if self.path == "/redirect":
            self.respond(307, Location=self.server.external_url)
        elif self.command == "POST":
            self.server.item = json.loads(data)
            self.respond(201, json.dumps(self.server.item), "application/json", Location="/items/1")
        elif self.command == "PUT":
            self.server.item = json.loads(data)
            self.respond(200, json.dumps(self.server.item), "application/json")
        elif self.command == "PATCH":
            self.server.item.update(json.loads(data))
            self.respond(200, json.dumps(self.server.item), "application/json")
        elif self.command == "DELETE":
            self.server.item = None
            self.respond(204)
        elif self.server.item is not None:
            self.respond(200, json.dumps(self.server.item), "application/json")
        else:
            self.respond(404)

    do_PUT = do_PATCH = do_DELETE = handle_api


class HttpWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.server, self.base = self.start_server()
        self.external, other_origin = self.start_server()
        self.server.external_url = other_origin + "/out"
        self.enterContext(patch.dict("os.environ", {
            "CLI_BROWSER_API_ORIGIN": self.base,
            "CLI_BROWSER_API_TOKEN": "local-test-token",
        }))
        self.browser = self.enterContext(Browser())

    def start_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.external_hits = []
        server.item = None
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_port}"

    def test_crawl_extracts_and_deduplicates_links_without_leaving_origin(self):
        result = crawl_site(self.browser, self.base, selector="article h1", link_selector=".next")
        self.assertEqual([page["status"] for page in result["pages"]], [200, 200, 302])
        self.assertEqual([page["elements"][0]["value"] for page in result["pages"][:2]], ["First", "Second"])
        self.assertEqual(self.external.external_hits, [])
        pages = crawl_site(self.browser, self.base + "/pages/1", next_field="paging.next")["pages"]
        self.assertEqual([page["depth"] for page in pages], [0, 1])

    def test_form_keeps_hidden_fields_cookie_and_button_override_across_redirect(self):
        page = self.browser.open(self.base)
        self.assertNotIn("a123", json.dumps(list_forms(page)))
        result = submit_form(self.browser, "f1", {"message": "Hello"}, "b1")
        fields, cookie, origin = self.server.form_result
        self.assertEqual(fields, {"csrf": ["a123"], "message": ["Hello"], "visible": ["yes"],
                                  "action": ["publish"], "label": ["outside form"]})
        self.assertEqual(cookie, "session=active")
        self.assertEqual(origin, self.base)
        self.assertEqual(result.url, self.base + "/saved")
        self.assertEqual(self.browser.back().url, page.url)

    def test_authenticated_crud_and_cross_origin_redirects(self):
        url = self.base + "/items/1"
        created = self.browser.request("POST", url, {"message": "first"}, authenticated=True)
        self.assertEqual((created.status, created.headers["location"]), (201, "/items/1"))
        self.assertEqual(json.loads(self.browser.request("GET", url, authenticated=True).text), {"message": "first"})
        self.browser.request("PUT", url, {"message": "replaced"}, authenticated=True)
        updated = self.browser.request("PATCH", url, {"published": True}, authenticated=True)
        self.assertEqual(json.loads(updated.text), {"message": "replaced", "published": True})
        self.assertEqual(self.browser.request("DELETE", url, authenticated=True).status, 204)
        self.assertEqual(self.browser.request("GET", url, authenticated=True).status, 404)
        redirect = self.browser.request("POST", self.base + "/redirect", {"private": True}, authenticated=True)
        self.assertEqual(redirect.status, 307)
        self.assertEqual(self.external.external_hits, [])
        with self.assertRaisesRegex(BrowserError, "outside the configured API origin"):
            self.browser.request("GET", self.server.external_url, authenticated=True)

    def test_browser_presets_and_custom_headers_reach_server(self):
        for profile, marker in {
            "chrome": "Chrome/", "firefox": "Firefox/", "safari": "Macintosh",
            "chrome-android": "Android", "safari-ios": "iPhone",
        }.items():
            with self.subTest(profile=profile), Browser(settings=RequestSettings.create(profile)) as browser:
                received = json.loads(browser.open(self.base + "/headers").text)
                self.assertIn(marker, received["user-agent"][0])

        custom = RequestSettings.create("chrome", ["uSeR-aGeNt: client-test", "Accept:", "X-Empty;",
                                                    "X-Repeat: one", "x-repeat: two"])
        with Browser(settings=custom) as browser:
            received = json.loads(browser.open(self.base + "/headers-next").text)
            self.assertEqual(received["user-agent"], ["client-test"])
            self.assertNotIn("accept", received)
            self.assertEqual(received["x-empty"], [""])
            self.assertEqual(received["x-repeat"], ["one", "two"])

        for settings in (RequestSettings.create("plain"), RequestSettings.create("chrome", default_headers=False)):
            with Browser(settings=settings) as browser:
                self.assertNotIn("user-agent", json.loads(browser.open(self.base + "/headers").text))

    def test_custom_headers_are_origin_bound_and_host_uses_a_separate_cookie_jar(self):
        self.browser.open(self.base)
        self.browser.configure(RequestSettings.create(
            "firefox", ["Authorization: Bearer fake", "X-API-Key: local-key"], header_origin=self.base,
        ))
        received = json.loads(self.browser.open(self.base + "/headers-next").text)
        self.assertEqual(received["x-api-key"], ["local-key"])
        cross_origin = json.loads(self.browser.open(self.base + "/headers-external").text)
        self.assertNotIn("x-api-key", cross_origin)
        self.assertNotIn("authorization", cross_origin)

        host = RequestSettings.create("plain", ["Host: 127.0.0.1"], header_origin=self.base)
        self.browser.configure(host)
        altered_host = json.loads(self.browser.open(self.base + "/headers").text)
        self.assertEqual(altered_host["host"], ["127.0.0.1"])
        self.assertNotIn("cookie", altered_host)

        self.browser.configure(RequestSettings.create("plain"))
        restored = json.loads(self.browser.open(self.base + "/headers").text)
        self.assertEqual(restored["cookie"], ["session=active"])
