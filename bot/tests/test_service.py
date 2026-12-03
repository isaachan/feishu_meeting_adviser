"""Dialogue, item-level card controls, reliable notifications and context races."""

import json
import threading
import unittest

from bot.advisor_client import AdvisorApiError
from bot.cards import plain
from bot.commands import CommandError, parse_meeting_reference
from bot.model import Intent, ModelUnavailable
from bot.runtime import DialogueStore
from bot.service import BotService


class FakeTransport:
    def __init__(self):
        self.replies = []
        self.dms = []
        self.updates = []

    def send_reply(self, identifier, message):
        self.replies.append((identifier, message))
        return "reply-" + str(len(self.replies))

    def send_dm(self, actor, message):
        self.dms.append((actor, message))
        return "dm-" + str(len(self.dms))

    def update_card(self, identifier, message):
        self.updates.append((identifier, message))


class FakeModel:
    model = "fake-direct"
    prompt_version = "test-v1"

    def __init__(self, intent):
        self.intent = intent
        self.calls = []

    def plan(self, text, history, snapshot, **kwargs):
        self.calls.append((text, history, snapshot))
        if isinstance(self.intent, Exception):
            raise self.intent
        return self.intent


class FakeAdvisor:
    def __init__(self):
        self.calls = []
        self.notifications = []
        self.claimed = set()
        self.error = None
        self.sessions = [
            {
                "session_id": "s-one",
                "title": "周会",
                "meeting_no": "123456789",
                "phase": "running",
            }
        ]
        self.meetings = [
            {
                "meeting_no": str(123456789 + i),
                "title": "会议" + str(i),
                "instance_key": "occurrence-" + str(i),
                "start_ts": 1000 + i * 3600,
                "end_ts": 4600 + i * 3600,
                "is_organizer": True,
                "in_progress": False,
            }
            for i in range(7)
        ]

    def list_meetings(self, actor):
        if self.error:
            raise self.error
        return {"meetings": self.meetings}

    def list_sessions(self, actor):
        return {"sessions": self.sessions}

    def session_status(self, identifier):
        return {
            "phase": "running",
            "sources": [],
            "subscriptions": [
                {"request_no": 7, "state": "requested", "subscriber_open_id": "ou_B"}
            ],
        }

    def my_subscriptions(self, actor):
        return {
            "subscriptions": [
                {
                    "request_no": 8,
                    "state": "approved",
                    "meeting_no": "123456789",
                    "title": "周会",
                }
            ]
        }

    def enqueue_operation(self, identifier, actor, name, args):
        self.calls.append((identifier, actor, name, args))
        return {"state": "pending"}

    def pending_outbox(self, **kwargs):
        return {"rows": []}

    def pending_notifications(self):
        return {"notifications": self.notifications}

    def notification_result(self, identifier, state, **kwargs):
        if state == "sending":
            if identifier in self.claimed:
                return {"claimed": False}
            self.claimed.add(identifier)
        return {"claimed": True}


class BotServiceTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.store = DialogueStore(clock=lambda: self.now)
        self.addCleanup(self.store.close)
        self.model = FakeModel(Intent("meetings"))
        self.transport = FakeTransport()
        self.advisor = FakeAdvisor()
        self.bot = BotService(
            self.advisor,
            self.transport,
            store=self.store,
            model=self.model,
            clock=lambda: self.now,
        )
        self.counter = 0

    def say(self, text="自然语言", actor="ou_A"):
        self.counter += 1
        self.bot.handle_message(actor, text, "message-" + str(self.counter))
        self.assertTrue(self.bot.process_once())
        return self.transport.replies[-1][1]

    def click(self, item, actor="ou_A", event="event-one"):
        return self.bot.handle_card(actor, item["value"], event)

    def test_one_card_with_per_item_join_buttons_and_pagination(self):
        message = self.say()
        self.assertEqual(len(self.transport.replies), 1)
        self.assertEqual(len(message.view["items"]), 5)
        self.assertTrue(
            all(item["actions"][0]["label"] == "入会" for item in message.view["items"])
        )
        next_button = next(a for a in message.view["actions"] if a["label"] == "下一页")
        self.click(next_button)
        self.bot.process_once()
        self.assertEqual(len(self.transport.dms[-1][1].view["items"]), 2)
        self.assertEqual(
            self.store.context(self.bot.scope("ou_A"))[1]["items"][0]["id"],
            "occurrence-5",
        )

    def test_button_bypasses_model_uses_bound_occurrence_and_deduplicates(self):
        message = self.say()
        button = message.view["items"][1]["actions"][0]
        self.click(button)
        self.bot.process_once()
        self.click(button, event="another-event")
        self.assertFalse(self.bot.process_once())
        self.assertEqual(len(self.model.calls), 1)
        self.assertEqual(len(self.advisor.calls), 1)
        self.assertEqual(
            self.advisor.calls[0][3],
            {"meeting_no": "123456790", "instance_key": "occurrence-1"},
        )

    def test_foreign_and_expired_buttons_cannot_execute(self):
        message = self.say()
        button = message.view["items"][0]["actions"][0]
        self.assertEqual(self.click(button, actor="ou_B")["type"], "warning")
        self.bot.process_once()
        self.now = 701
        self.assertEqual(self.click(button, event="expired")["type"], "warning")
        self.bot.process_once()
        self.assertEqual(self.advisor.calls, [])

    def test_reference_to_second_item_uses_displayed_snapshot(self):
        self.say()
        self.model.intent = Intent("join", target_id="occurrence-1")
        self.say("加入第二个")
        self.assertEqual(self.advisor.calls[-1][3]["instance_key"], "occurrence-1")
        self.assertEqual(self.model.calls[-1][2]["items"][1]["id"], "occurrence-1")

    def test_expired_snapshot_and_forged_model_target_show_selection(self):
        self.say()
        self.now = 701
        self.model.intent = Intent("join", target_id="occurrence-1")
        self.say("加入第二个")
        self.assertEqual(self.advisor.calls, [])
        self.assertEqual(len(self.transport.replies[-1][1].view["items"]), 5)

    def test_joined_meeting_shows_stop_and_routes_end_target(self):
        self.advisor.sessions = [
            {
                "session_id": "s-live",
                "title": "会议0",
                "meeting_no": "123456789",
                "phase": "running",
                "instance_key": "occurrence-0",
            }
        ]
        message = self.say()
        joined = message.view["items"][0]
        self.assertIn("会参谋：进行中", joined["text"])
        self.assertEqual(
            [a["label"] for a in joined["actions"]], ["停止会参谋", "申请订阅"]
        )
        stop = joined["actions"][0]
        self.assertEqual(stop["arguments"], {"session_id": "s-live"})
        self.assertEqual(stop["confirm_title"], "确认停止会参谋")
        self.assertEqual(
            stop["confirm_text"], "将停止会参谋，订阅者不再收到回答。"
        )
        self.model.intent = Intent("end", target_id="occurrence-0")
        self.say("停止第一个")
        self.assertEqual(self.advisor.calls[-1][2], "end")
        self.assertEqual(self.advisor.calls[-1][3], {"session_id": "s-live"})

    def test_draining_joined_meeting_has_no_write_buttons(self):
        self.advisor.sessions = [
            {
                "session_id": "s-drain",
                "title": "会议0",
                "meeting_no": "123456789",
                "phase": "draining",
                "instance_key": "occurrence-0",
            }
        ]
        message = self.say()
        item = message.view["items"][0]
        self.assertIn("会参谋：正在停止", item["text"])
        self.assertEqual(item["actions"], [])
        snapshot = self.store.context(self.bot.scope("ou_A"))[1]
        self.assertEqual(snapshot["items"][0]["allowed"], [])

    def test_join_result_adds_stop_button_to_source_card(self):
        message = self.say()
        button = message.view["items"][0]["actions"][0]
        self.click(button)
        self.bot.process_once()
        self.advisor.notifications = [
            {
                "uuid": "n-join",
                "recipient": "ou_A",
                "kind": "operation.succeeded",
                "payload": json.dumps(
                    {
                        "operation_id": self.advisor.calls[0][0],
                        "action": "join",
                        "arguments": {
                            "meeting_no": "123456789",
                            "instance_key": "occurrence-0",
                        },
                        "result": {"session_id": "s-new", "phase": "running"},
                    }
                ),
            }
        ]
        self.bot.poll_once()
        self.assertEqual(len(self.transport.updates), 1)
        item = self.transport.updates[0][1].view["items"][0]
        self.assertIn("入会成功", item["text"])
        self.assertEqual(
            [a["label"] for a in item["actions"]], ["停止会参谋", "申请订阅"]
        )
        self.assertEqual(item["actions"][0]["arguments"], {"session_id": "s-new"})

    def test_end_result_restores_join_button_on_source_card(self):
        self.advisor.sessions = [
            {
                "session_id": "s-live",
                "title": "会议0",
                "meeting_no": "123456789",
                "phase": "running",
                "instance_key": "occurrence-0",
            }
        ]
        message = self.say()
        stop = message.view["items"][0]["actions"][0]
        self.click(stop)
        self.bot.process_once()
        self.advisor.notifications = [
            {
                "uuid": "n-end",
                "recipient": "ou_A",
                "kind": "operation.succeeded",
                "payload": json.dumps(
                    {
                        "operation_id": self.advisor.calls[0][0],
                        "action": "end",
                        "arguments": {"session_id": "s-live"},
                        "result": {"session_id": "s-live", "phase": "draining"},
                    }
                ),
            }
        ]
        self.bot.poll_once()
        item = self.transport.updates[-1][1].view["items"][0]
        self.assertEqual(
            [a["label"] for a in item["actions"]], ["入会", "申请订阅"]
        )
        self.assertEqual(
            item["actions"][0]["arguments"],
            {"meeting_no": "123456789", "instance_key": "occurrence-0"},
        )

    def test_status_card_stop_button_uses_shared_confirm_copy(self):
        self.model.intent = Intent("status")
        message = self.say("现在怎么样")
        stop = message.view["items"][0]["actions"][0]
        self.assertEqual(stop["label"], "停止会参谋")
        self.assertEqual(stop["confirm_title"], "确认停止会参谋")
        self.assertEqual(
            stop["confirm_text"], "将停止会参谋，订阅者不再收到回答。"
        )

    def test_explicit_reference_must_be_present_in_current_message(self):
        self.model.intent = Intent("join", meeting_ref="123456789")
        self.say("加入刚才那个")
        self.assertFalse(self.advisor.calls)
        self.say("帮我开启 123456789")
        self.assertEqual(self.advisor.calls[-1][3]["meeting_no"], "123456789")

    def test_unrelated_input_is_not_answered(self):
        self.model.intent = Intent("out_of_scope", reply="通用问题的答案")
        message = self.say("写个排序算法")
        self.assertNotIn("通用问题的答案", message)
        self.assertTrue(message.view["actions"])

    def test_no_legacy_parser_when_model_unavailable(self):
        self.model.intent = ModelUnavailable()
        message = self.say("入会 123456789")
        self.assertFalse(self.advisor.calls)
        self.assertIsNone(message.view)
        self.assertIn("对话服务暂时不可用", str(message))

    def test_authorization_card_continues_original_target_without_text(self):
        self.advisor.notifications = [
            {
                "uuid": "n-auth",
                "recipient": "ou_A",
                "kind": "operation.authorization_required",
                "payload": json.dumps(
                    {
                        "action": "join",
                        "arguments": {"meeting_no": "123456789", "instance_key": "one"},
                        "error": {
                            "code": "authorization_required",
                            "missing_credentials": [
                                {
                                    "provider": "feishu",
                                    "authorize_url": "https://auth.example/one",
                                }
                            ],
                        },
                    }
                ),
            }
        ]
        self.bot.poll_once()
        message = self.transport.dms[-1][1]
        resume = next(a for a in message.view["actions"] if a["label"] == "检查并继续")
        self.click(resume)
        self.bot.process_once()
        self.click(resume, event="resume-repeat")
        self.assertFalse(self.bot.process_once())
        self.assertEqual(
            self.advisor.calls[-1][3],
            {"meeting_no": "123456789", "instance_key": "one"},
        )

    def test_notification_claim_prevents_repeated_delivery(self):
        self.advisor.notifications = [
            {
                "uuid": "n",
                "recipient": "ou_A",
                "kind": "session.paused",
                "payload": json.dumps(
                    {
                        "meeting_no": "123456789",
                        "title": "周会",
                        "reason": "owner_presence",
                    }
                ),
            }
        ]
        self.bot.poll_once()
        self.bot.poll_once()
        self.assertEqual(len(self.transport.dms), 1)
        message = self.transport.dms[0][1]
        self.assertIsNone(message.view)
        self.assertTrue(str(message).startswith("会参谋已暂停"))
        self.assertIn("周会（会议号 123456789）", str(message))

    def test_draining_notification_is_consumed_without_display(self):
        self.advisor.notifications = [
            {
                "uuid": "n-drain",
                "recipient": "ou_A",
                "kind": "session.draining",
                "payload": json.dumps(
                    {"meeting_no": "123456789", "title": "周会", "reason": "manual"}
                ),
            }
        ]
        self.bot.poll_once()
        self.bot.poll_once()
        self.assertEqual(self.transport.dms, [])
        self.assertIn("n-drain", self.advisor.claimed)

    def test_status_notifications_are_plain_text(self):
        self.advisor.notifications = [
            {
                "uuid": "n-join",
                "recipient": "ou_A",
                "kind": "operation.succeeded",
                "payload": json.dumps(
                    {"action": "join", "arguments": {}, "result": {"phase": "running"}}
                ),
            },
            {
                "uuid": "n-sub",
                "recipient": "ou_A",
                "kind": "subscription.approved",
                "payload": json.dumps({"text": "你已订阅该会议。"}),
            },
            {
                "uuid": "n-end",
                "recipient": "ou_A",
                "kind": "session.ended",
                "payload": json.dumps({"title": "周会", "meeting_no": "123456789"}),
            },
        ]
        self.bot.poll_once()
        messages = [message for _, message in self.transport.dms]
        self.assertTrue(all(message.view is None for message in messages))
        sent = [str(message) for message in messages]
        self.assertTrue(any(text.startswith("入会成功") for text in sent), sent)
        self.assertTrue(any(text.startswith("订阅结果") for text in sent), sent)
        self.assertTrue(any(text.startswith("会参谋已停止") for text in sent), sent)

    def test_click_invalidates_model_inflight_result(self):
        message = self.say()
        button = message.view["items"][0]["actions"][0]
        entered = threading.Event()
        release = threading.Event()

        def plan(*args, **kwargs):
            entered.set()
            release.wait(3)
            return Intent("join", target_id="occurrence-1")

        self.model.plan = plan
        self.bot.handle_message("ou_A", "加入第二个", "slow")
        worker = threading.Thread(target=self.bot.process_once)
        worker.start()
        self.assertTrue(entered.wait(1))
        self.click(button)
        release.set()
        worker.join(3)
        self.assertFalse(self.advisor.calls)
        self.bot.process_once()
        self.assertEqual(self.advisor.calls[0][3]["instance_key"], "occurrence-0")

    def test_expired_card_recovery_keeps_tenant_dialogue(self):
        self.bot.handle_message(
            "ou_A", "看看会议", "tenant-message", tenant="tenant-one"
        )
        self.bot.process_once()
        button = self.transport.replies[-1][1].view["items"][0]["actions"][0]
        self.now = 701
        self.click(button, event="expired-tenant")
        task = self.store.claim()
        self.assertEqual(task["scope"], self.bot.scope("ou_A", "tenant-one"))

    def test_old_queued_text_cannot_join_a_later_occurrence_after_restart(self):
        self.model.intent = Intent("join", meeting_ref="123456789")
        self.bot.handle_message("ou_A", "开启 123456789", "old-queued-message")
        self.now = 701
        self.bot.process_once()
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self.advisor.calls, [])
        self.assertTrue(str(self.transport.replies[-1][1]).startswith("操作已过期"))

    def test_recovered_already_completed_action_does_not_claim_still_processing(self):
        self.model.intent = Intent("join", meeting_ref="123456789")
        self.advisor.enqueue_operation = lambda *args: {"state": "succeeded"}
        message = self.say("开启 123456789")
        self.assertIsNone(message.view)
        self.assertTrue(str(message).startswith("操作已处理"))

    def test_join_does_not_send_a_transient_ack(self):
        self.model.intent = Intent("join", meeting_ref="123456789")
        self.bot.handle_message("ou_A", "入会 123456789", "join-message")
        self.assertTrue(self.bot.process_once())
        self.assertEqual(self.transport.replies, [])
        self.assertEqual(self.advisor.calls[-1][2], "join")

    def test_same_message_deduplicated_and_context_isolated(self):
        self.say("我的会议", "ou_A")
        self.bot.handle_message("ou_A", "重复", "message-1")
        self.assertFalse(self.bot.process_once())
        self.say("另一个人", "ou_B")
        self.assertEqual(self.model.calls[-1][1], [])
        self.assertEqual(self.model.calls[-1][2], {})

    def test_model_reply_remains_markdown(self):
        self.model.intent = Intent(
            "explain", reply="**说明**\n- 等待负责人批准", topic="subscriptions"
        )
        message = self.say("如何订阅")
        self.assertEqual(message.msg_format, "markdown")
        self.assertIn("**说明**", message.view["text"])

    def test_plain_message_sends_text_and_persists_no_card(self):
        self.bot._send(
            plain("操作已过期", "请刷新后重试。"), "ou_A", self.bot.scope("ou_A")
        )
        message = self.transport.dms[-1][1]
        self.assertEqual(message.msg_format, "text")
        self.assertEqual(str(message), "操作已过期\n请刷新后重试。")
        self.assertEqual(
            self.store.db.execute("SELECT count(*) FROM cards").fetchone()[0], 0
        )


class MeetingReferenceTests(unittest.TestCase):
    def test_validation_retained_without_command_parser(self):
        self.assertEqual(
            parse_meeting_reference("https://vc.feishu.cn/j/012345678?pwd=one"),
            ("012345678", "one"),
        )
        for bad in (
            "12345",
            "https://evil.example/j/012345678",
            "http://vc.feishu.cn/j/012345678",
        ):
            with self.assertRaises(CommandError):
                parse_meeting_reference(bad)


class NotificationRetryTests(unittest.TestCase):
    setUp = BotServiceTests.setUp

    def test_known_rejection_can_retry_but_unknown_send_stays_uncertain(self):
        from bot.render import DeliveryRejected

        outcomes = []
        original = self.advisor.notification_result

        def ack(identifier, state, **kwargs):
            outcomes.append(state)
            return original(identifier, state, **kwargs)

        self.advisor.notification_result = ack
        self.advisor.notifications = [
            {
                "uuid": "retry-one",
                "recipient": "ou_A",
                "kind": "session.ended",
                "payload": json.dumps({"title": "周会", "meeting_no": "123456789"}),
            }
        ]
        self.transport.send_dm = lambda *a: (_ for _ in ()).throw(DeliveryRejected())
        self.bot.poll_once()
        self.assertEqual(outcomes, ["sending", "pending"])
        outcomes.clear()
        self.advisor.claimed.clear()
        self.transport.send_dm = lambda *a: (_ for _ in ()).throw(TimeoutError())
        self.bot.poll_once()
        self.assertEqual(outcomes, ["sending", "uncertain"])
