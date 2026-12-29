import asyncio
import json
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

try:
    import openai
except ImportError:
    openai = None

from cli_browser.agent import agent_config, run_task
from cli_browser.profiles import RequestSettings
from cli_browser.semantic import search_semantic
from cli_browser.workspace import Workspace, WorkspaceError


class TaskTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.workspace = Workspace(Path(folder))

    def test_task_lease_stop_and_follow_up(self):
        created = self.workspace.create("Initial request", agent_config("test-model"))
        task = self.workspace.claim(created["id"])
        with self.assertRaisesRegex(WorkspaceError, "Another process"):
            self.workspace.claim(created["id"])
        self.workspace.steer(task["id"], "Second instruction")
        self.assertFalse(self.workspace.checkpoint(task, collect_input=True))
        self.assertEqual(task["messages"][-1]["content"], "Second instruction")
        self.assertTrue(self.workspace.stop(task["id"])["stop_requested"])
        self.assertTrue(self.workspace.checkpoint(task))
        task["status"] = "paused"
        self.workspace.checkpoint(task)
        self.assertNotEqual(self.workspace.claim(task["id"])["owner"], task["owner"])

    def test_memory_and_due_routines_are_local_and_deduplicated(self):
        self.workspace.remember("Docs", "Python 프로젝트 문서")
        self.assertEqual(self.workspace.search_memory("PYTHON 프로젝트")["entries"][0]["name"], "Docs")
        cfg = agent_config("test-model")
        with patch("cli_browser.workspace._now", return_value=1000):
            self.workspace.add_routine("morning", 1, "Check the dashboard", cfg)
            self.assertEqual(self.workspace.due_tasks(), [])
        with patch("cli_browser.workspace._now", return_value=1060):
            created = self.workspace.due_tasks()
            self.assertEqual(len(created), 1)
            self.assertEqual(self.workspace.due_tasks(), [])
            self.assertEqual(self.workspace.task(created[0])["prompt"], "Check the dashboard")

    @unittest.skipIf(openai is None, "requires the agent extra")
    def test_semantic_memory_ranks_and_reuses_note_vectors(self):
        self.workspace.remember("vegetables", "Carrots and greens")
        self.workspace.remember("work", "Monthly laptop budget")
        sent = []

        async def fake_vectors(client, model, texts):
            sent.append(texts)
            return [[1.0, 0.0] if "computer" in text or "laptop" in text else [0.0, 1.0] for text in texts]

        with patch.dict("os.environ", {"OPENAI_API_KEY": "local-test-only"}), patch("cli_browser.semantic._vectors", fake_vectors):
            first = asyncio.run(search_semantic(self.workspace, "computer", model="test-embedding"))
            again = asyncio.run(search_semantic(self.workspace, "computer", model="test-embedding"))
        self.assertEqual(first["entries"][0]["name"], "work")
        self.assertEqual(first, again)
        self.assertEqual([len(batch) for batch in sent], [3, 1])

    @unittest.skipIf(openai is None, "requires the agent extra")
    def test_openai_tool_round_trip_and_write_permissions(self):
        class Fixture(BaseHTTPRequestHandler):
            def reply(self, body, media="application/json"):
                self.send_response(200)
                self.send_header("Content-Type", media)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.reply(b"<main><h1>verified page</h1></main>", "text/html")

            def do_POST(self):
                if self.path != "/v1/responses":
                    self.server.site_posts += 1
                    self.reply(b"{}")
                    return
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages = request["input"]
                prompt = messages[0]["content"]
                output = next((item["output"] for item in messages if item.get("type") == "function_call_output"), None)
                if output is None:
                    url = f"http://127.0.0.1:{self.server.server_port}/page"
                    tool = "request" if "write" in prompt else "open_page"
                    arguments = {"url": url, "method": "POST"} if tool == "request" else {"url": url}
                    response = {"type": "function_call", "id": "fc_mock", "call_id": "call_mock", "name": tool,
                                "status": "completed", "arguments": json.dumps(arguments)}
                else:
                    self.server.outputs.append(json.loads(output))
                    response = {"type": "message", "id": "msg_mock", "role": "assistant", "status": "completed",
                                "content": [{"type": "output_text", "text": "done", "annotations": []}]}
                self.reply(json.dumps({"id": "resp_mock", "object": "response", "created_at": 1,
                                       "model": "test-model", "status": "completed", "output": [response]}).encode())

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            server.outputs = []
            server.site_posts = 0
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                with patch.dict("os.environ", {"OPENAI_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                                               "OPENAI_API_KEY": "local-test-only"}):
                    for prompt in ("read the page", "write to the page"):
                        task = self.workspace.create(prompt, agent_config("test-model"))
                        result = asyncio.run(run_task(self.workspace, task["id"], RequestSettings()))
                        self.assertEqual(result["status"], "completed", result)
                        self.assertEqual(result["answer"], "done")
                    interrupted = self.workspace.create("resume interrupted write", agent_config("test-model", allow_write=True))
                    interrupted = self.workspace.claim(interrupted["id"])
                    interrupted["messages"].append({
                        "type": "function_call", "name": "request", "call_id": "call_interrupted", "arguments": json.dumps({
                            "method": "POST", "url": f"http://127.0.0.1:{server.server_port}/page",
                        }),
                    })
                    interrupted.update(status="paused", pending_call="call_interrupted")
                    self.workspace.checkpoint(interrupted)
                    recovered = asyncio.run(run_task(self.workspace, interrupted["id"], RequestSettings()))
                    self.assertEqual(recovered["status"], "completed", recovered)
                self.assertEqual(server.outputs[0]["text"], "verified page")
                self.assertIn("--allow-write", server.outputs[1]["error"])
                self.assertIn("may have completed", server.outputs[2]["error"])
                self.assertEqual(server.site_posts, 0)
            finally:
                server.shutdown()
