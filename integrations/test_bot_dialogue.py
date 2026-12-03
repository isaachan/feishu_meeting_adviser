"""Direct LLM API -> grouped card -> callback -> durable advisor event -> restart."""

import json
from pathlib import Path
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import request

from test_bed import TestBed, message_title, wait_until
from bot.advisor_client import AdvisorClient
from bot.model import DirectModel
from bot.render import render
from bot.runtime import DialogueStore
from bot.service import BotService


class BotDialogueIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.route = {"action": "meetings", "reply": "查看近期会议。"}
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                owner.requests.append(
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
                                                "arguments": json.dumps(owner.route),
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

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.bed = TestBed().start()
        self.addCleanup(self.bed.stop)
        self.bed.service.stop_polling()
        self.bed.service.store.close()
        self.database = Path(self.bed.tmp) / "bot" / "dialogue.sqlite3"
        self.restart_bot()

    def restart_bot(self):
        model = DirectModel(
            f"http://127.0.0.1:{self.server.server_port}/v1",
            "direct-fixture",
            "test-key",
            opener=request.build_opener(request.ProxyHandler({})),
        )
        self.bed.service = BotService(
            AdvisorClient(f"http://127.0.0.1:{self.bed.ports['api']}"),
            self.bed.bus,
            model=model,
            store=DialogueStore(self.database),
            poll_interval=0.05,
        )
        self.bed.service.start_polling()

    def wait_card(self, title, *, after=0):
        def match():
            return any(
                actor == "ou_A" and message_title(m) == title
                for actor, m in self.bed.bus.dms[after:]
            )

        self.assertTrue(wait_until(match, timeout=10), self.bed.bus.dms_to("ou_A"))
        return next(
            m
            for actor, m in self.bed.bus.dms[after:]
            if actor == "ou_A" and message_title(m) == title
        )

    def test_single_card_buttons_and_context_survive_bot_restart(self):
        bed = self.bed
        bed.authorize("ou_A")
        card = bed.bus.user_says(bed.service, "ou_A", "帮我看看接下来的会议")
        rendered = render(card)
        self.assertEqual(rendered.content["schema"], "2.0")
        self.assertEqual(len(card.view["items"]), 1)
        button = card.view["items"][0]["actions"][0]
        bed.service.handle_card("ou_A", button["value"], "click-one")
        bed.service.handle_card("ou_A", button["value"], "click-two")
        self.wait_card("入会成功")
        self.assertEqual(len(self.requests), 1, "buttons must not invoke the model")
        self.assertEqual(len(bed.advisor_db_read("SELECT session_id FROM sessions")), 1)
        self.assertEqual(
            len(bed.advisor_db_read("SELECT operation_id FROM bot_operations")), 1
        )
        bed.service.stop_polling()
        bed.service.store.close()
        self.restart_bot()
        self.route = {"action": "status", "reply": "查看当前状态。"}
        bed.bus.user_says(bed.service, "ou_A", "刚才那场现在怎么样了")
        self.assertIn(
            "帮我看看接下来的会议",
            json.dumps(self.requests[-1]["messages"], ensure_ascii=False),
        )
        self.assertNotIn("test-key", json.dumps(self.requests[-1]))

    def test_authorization_then_resume_original_item_without_text(self):
        bed = self.bed
        # A literal meeting reference is supported through the model, without a legacy parser.
        self.route = {
            "action": "join",
            "reply": "准备开启会参谋。",
            "meeting_ref": "123456789",
        }
        bed.bus.user_says(bed.service, "ou_A", "请开启 123456789 的会参谋")
        card = self.wait_card("需要完成授权")
        bed.authorize("ou_A")
        resume = next(a for a in card.view["actions"] if a["label"] == "检查并继续")
        bed.service.handle_card("ou_A", resume["value"], "resume-one")
        self.wait_card("入会成功")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(bed.advisor_db_read("SELECT session_id FROM sessions")), 1)

    def test_queued_operation_and_notification_survive_bot_downtime(self):
        bed = self.bed
        bed.authorize("ou_A")
        bed.service.stop_polling()
        bed.service.store.close()
        client = AdvisorClient(f"http://127.0.0.1:{bed.ports['api']}")
        client.enqueue_operation(
            "queued-while-down", "ou_A", "join", {"meeting_no": "123456789"}
        )
        self.restart_bot()
        self.wait_card("入会成功")
        self.assertEqual(len(self.requests), 0)
        self.assertEqual(
            bed.advisor_db_read(
                "SELECT state FROM bot_operations WHERE operation_id='queued-while-down'"
            )[0][0],
            "succeeded",
        )
        self.assertTrue(
            wait_until(
                lambda: bool(
                    bed.advisor_db_read(
                        "SELECT uuid FROM bot_notifications WHERE state='sent'"
                    )
                ),
                timeout=5,
            )
        )

    def test_stop_button_on_joined_meeting_card(self):
        bed = self.bed
        bed.authorize("ou_A")
        self.route = {"action": "meetings", "reply": "查看近期会议。"}
        card = bed.bus.user_says(bed.service, "ou_A", "帮我看看接下来的会议")
        self.assertEqual(card.view["items"][0]["actions"][0]["label"], "入会")
        bed.service.handle_card(
            "ou_A", card.view["items"][0]["actions"][0]["value"], "join-click"
        )
        self.wait_card("入会成功")

        self.route = {"action": "meetings", "reply": "查看近期会议。"}
        card = bed.bus.user_says(bed.service, "ou_A", "会议列表")
        item = card.view["items"][0]
        self.assertIn("会参谋：进行中", item["text"])
        self.assertEqual(
            [a["label"] for a in item["actions"]], ["停止会参谋", "申请订阅"]
        )
        stop = item["actions"][0]
        bed.service.handle_card("ou_A", stop["value"], "stop-click")
        self.wait_card("操作结果")
        phase = bed.advisor_db_read("SELECT phase FROM sessions")[0][0]
        self.assertIn(phase, ("draining", "ended"))
        # 来源卡片随结果原地更新：入会后补「停止会参谋」，停止后恢复「入会」。
        self.assertTrue(wait_until(lambda: len(bed.bus.updates) >= 2), bed.bus.updates)
        joined = bed.bus.updates[0][1].view["items"][0]
        self.assertIn("入会成功", joined["text"])
        self.assertEqual(
            [a["label"] for a in joined["actions"]], ["停止会参谋", "申请订阅"]
        )
        stopped = bed.bus.updates[-1][1].view["items"][0]
        self.assertIn("操作结果", stopped["text"])
        self.assertEqual(
            [a["label"] for a in stopped["actions"]], ["入会", "申请订阅"]
        )
