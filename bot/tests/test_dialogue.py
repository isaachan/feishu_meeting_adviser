"""Independent direct model protocol and durable bounded dialogue context."""

import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import request

from bot.model import DirectModel, ModelUnavailable, validate_intent
from bot.runtime import DialogueStore


class ContextTests(unittest.TestCase):
    def test_recent_history_persists_but_expires_and_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private" / "bot.sqlite3"
            now = [100]
            store = DialogueStore(
                path, clock=lambda: now[0], max_turns=2, max_context_bytes=100
            )
            store.enqueue("one", "scope", "actor", "msg", "text", {})
            for number in range(3):
                store.finish_turn("scope", 0, str(number), "reply")
            self.assertEqual(len(store.context("scope")[0]), 4)
            store.close()
            store = DialogueStore(path, clock=lambda: now[0])
            self.addCleanup(store.close)
            self.assertEqual(len(store.context("scope")[0]), 6)
            now[0] = 7301
            self.assertEqual(store.context("scope")[0], [])

    def test_interrupted_tasks_recover_and_sending_is_uncertain(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private" / "bot.sqlite3"
            store = DialogueStore(path)
            store.enqueue("one", "a", "actor", "msg", "text", {})
            store.claim()
            store.enqueue("two", "b", "other", "msg2", "text", {})
            store.claim()
            store.task_state("two", "sending")
            store.close()
            store = DialogueStore(path)
            self.addCleanup(store.close)
            self.assertEqual(store.claim()["task_id"], "one")
            self.assertEqual(
                store.db.execute(
                    "SELECT state FROM tasks WHERE task_id='two'"
                ).fetchone()[0],
                "uncertain",
            )

    def test_same_dialogue_serialized_other_users_continue(self):
        store = DialogueStore()
        self.addCleanup(store.close)
        store.enqueue("one", "a", "actor", "m", "text", {})
        store.enqueue("two", "a", "actor", "n", "text", {})
        store.enqueue("three", "b", "other", "o", "text", {})
        self.assertEqual(store.claim()["task_id"], "one")
        self.assertEqual(store.claim()["task_id"], "three")
        self.assertIsNone(store.claim())


class DirectModelTests(unittest.TestCase):
    def test_direct_http_request_uses_own_prompt_and_one_bounded_route(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                seen.append(
                    json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                )
                body = json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "tool_calls": [
                                        {
                                            "function": {
                                                "name": "route_bot",
                                                "arguments": json.dumps(
                                                    {
                                                        "action": "meetings",
                                                        "reply": "**查看会议**",
                                                    }
                                                ),
                                            }
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            model = DirectModel(
                f"http://127.0.0.1:{server.server_port}/v1",
                "test-model",
                "secret",
                opener=request.build_opener(request.ProxyHandler({})),
            )
            result = model.plan("下午有什么会", [], {}, now="2026-11-30T12:00:00+08:00")
            self.assertEqual(result.action, "meetings")
            self.assertEqual(seen[0]["tools"][0]["function"]["name"], "route_bot")
            self.assertIn("唯一职责", seen[0]["messages"][0]["content"])
            self.assertNotIn("secret", json.dumps(seen[0]))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_rejects_unknown_actions_parameters_and_explanation_topics(self):
        for value in (
            {"action": "shell", "reply": "x"},
            {"action": "join", "reply": "x", "owner": "someone"},
            {"action": "explain", "reply": "x", "topic": "coding"},
            {"action": "meetings", "reply": "x", "start_after": "yesterday"},
        ):
            with self.assertRaises(ModelUnavailable):
                validate_intent(value)
