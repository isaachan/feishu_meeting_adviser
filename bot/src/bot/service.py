"""Private Bot dialogue, card controls and durable advisor event delivery."""

import datetime
import json
import logging
import threading
import time
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from .advisor_client import AdvisorApiError
from .cards import action, navigation, plain, plain_text, view
from .commands import CommandError, parse_meeting_reference
from meeting_shared.jsonlog import log_context
from .model import ModelUnavailable
from .render import DeliveryRejected, OutboundMessage, escape_md, meeting_header
from .runtime import DialogueStore, ExpiredAction

LOG = logging.getLogger(__name__)
PHASES = {
    "running": "进行中",
    "paused": "已暂停",
    "draining": "正在停止",
    "ended": "已停止",
}
STATES = {
    "requested": "待审批",
    "approved": "已订阅",
    "denied": "未获批准",
    "expired": "已过期",
    "owner_revoked": "已撤销",
    "subscriber_cancelled": "已取消",
    "revoked": "已撤销",
}
WRITES = {"join", "end", "subscribe", "approve", "deny", "revoke", "unsubscribe"}
SILENT_NOTIFICATIONS = {"session.draining"}
STOP_CONFIRM_TITLE = "确认停止会参谋"
STOP_CONFIRM_TEXT = "将停止会参谋，订阅者不再收到回答。"
ERRORS = {
    "not_found": "未找到该会议或申请，可能已经结束。",
    "meeting_not_found": "未在日历中找到这场会议。如果是即时会议，请先进入飞书会议。",
    "meeting_ambiguous": "该会议号对应多个场次，请刷新列表并选择目标场次。",
    "stale_card": "会议场次或服务状态已经变化，请刷新后重新选择。",
    "outside_window": "请在会议开始前后开启会参谋；即时会议请先进入飞书会议。",
    "not_organizer": "你不是这场会议的组织者或主持人。",
    "not_supervisor": "只有组织者、主持人或获授权的参会者可以开启会参谋。",
    "not_owner": "只有这场会参谋会议的负责人可以操作。",
    "not_invited": "你不在这场会议的邀请名单中。",
    "not_in_meeting": "请先进入飞书会议，再开启会参谋。",
    "claim_conflict": "你已有一场会参谋会议或订阅，请先查看当前状态。",
    "session_claimed": "这场会议的会参谋已由其他人开启。",
    "instance_draining": "这场会议的会参谋正在结束中，请稍后再试。",
    "instance_ended": "这场会参谋会话已停止，请刷新列表。",
    "invalid_state": "这项操作已失效，请刷新状态或订阅列表。",
    "auth_unavailable": "授权服务暂时不可用，请稍后重试。",
    "nsdp_unavailable": "版本计划暂时无法查询，请稍后重试。",
    "advisor_unreachable": "暂时没有收到结果，请查看当前状态确认，先不要重复操作。",
}


class BotService:
    def __init__(
        self,
        advisor,
        transport=None,
        *,
        model=None,
        store=None,
        namespace="meeting-adviser",
        poll_interval=1,
        outbox_limit=10,
        clock=time.time,
    ):
        self.advisor, self.transport, self.model = advisor, transport, model
        self.store = store or DialogueStore(clock=clock)
        self.namespace, self.clock = namespace, clock
        self.poll_interval, self.outbox_limit = poll_interval, outbox_limit
        self._stop = threading.Event()
        self._threads = []
        self._operations = set()
        self._operations_lock = threading.Lock()

    def scope(self, actor, tenant=""):
        return f"{self.namespace}:{tenant}:{actor}:private"

    def handle_message(
        self,
        sender_open_id,
        text,
        message_id,
        *,
        sender_name="",
        tenant="",
        chat_type="p2p",
        chat_id="",
    ):
        if (
            not sender_open_id
            or not isinstance(text, str)
            or len(text.encode()) > 12000
        ):
            return
        if chat_type != "p2p":
            self._send(
                plain("会参谋", "请在与机器人的私聊中管理会议和订阅。"),
                sender_open_id,
                self.scope(sender_open_id, tenant),
                reply_to=message_id,
            )
            return
        self.store.enqueue(
            message_id,
            self.scope(sender_open_id, tenant),
            sender_open_id,
            message_id,
            "text",
            {"text": text},
        )

    def handle_card(self, operator, value, event_id):
        try:
            if not isinstance(value, dict) or not event_id:
                raise ExpiredAction("按钮无效，请刷新列表。")
            inserted = self.store.accept_button(
                operator, value.get("card_id"), value.get("token"), event_id
            )
            return {
                "type": "info",
                "content": "已收到，正在处理…"
                if inserted
                else "正在处理或已完成，无需重复点击。",
            }
        except ExpiredAction as exc:
            # Deterministic recovery task; the callback itself performs no network I/O.
            self.store.enqueue(
                "expired:" + event_id,
                self.store.latest_scope(operator, self.scope(operator)),
                operator,
                "",
                "button",
                {"action": "help", "arguments": {}},
            )
            return {"type": "warning", "content": str(exc)}

    def _send(self, content, actor, scope, *, reply_to="", delivery_id=""):
        if content.get("plain"):
            identifier = ""
            message = OutboundMessage(
                plain_text(content), "text", delivery_id=delivery_id
            )
        else:
            identifier = self.store.save_card(scope, actor, content)
            message = OutboundMessage.from_view(content, delivery_id=delivery_id)
        if self.transport is None:
            raise RuntimeError("no IM transport")
        mid = (
            self.transport.send_reply(reply_to, message)
            if reply_to
            else self.transport.send_dm(actor, message)
        )
        if identifier:
            self.store.bind_message(identifier, mid)
        return mid

    def process_once(self):
        task = self.store.claim()
        if task is None:
            return False
        if self.clock() - task["created_at"] > 600:
            self._finish_error(
                task, plain("操作已过期", "这项请求已超过有效时间，请刷新后重新选择。")
            )
            return True
        actor, scope = task["actor"], task["scope"]
        value = json.loads(task["input"])
        history, snapshot, revision = self.store.context(scope)
        text = value.get("text", "")
        try:
            if task["kind"] == "text":
                if self.model is None:
                    raise ModelUnavailable("model is not configured")
                now = datetime.datetime.fromtimestamp(
                    self.clock(), ZoneInfo("Asia/Shanghai")
                ).isoformat()
                intent = self.model.plan(text, history, snapshot, now=now)
                # Button clicks invalidate in-flight language interpretation.
                if not self.store.finish_turn(
                    scope,
                    revision,
                    text,
                    json.dumps(
                        {"action": intent.action, "reply": intent.reply},
                        ensure_ascii=False,
                    ),
                ):
                    self.store.task_state(task["task_id"], "stale")
                    return True
                card, new_snapshot = self._intent(task, intent, snapshot)
            else:
                card, new_snapshot = self._dispatch(
                    task, value["action"], value.get("arguments", {})
                )
            if new_snapshot is not None:
                self.store.set_snapshot(scope, revision, new_snapshot)
            if card is not None:
                self.store.task_state(
                    task["task_id"],
                    "sending",
                    prompt_version=getattr(self.model, "prompt_version", ""),
                    model=getattr(self.model, "model", ""),
                )
                self._send(
                    card,
                    actor,
                    scope,
                    reply_to=task["message_id"] if task["kind"] == "text" else "",
                    delivery_id="task:" + task["task_id"],
                )
            self.store.task_state(
                task["task_id"],
                "done",
                prompt_version=getattr(self.model, "prompt_version", ""),
                model=getattr(self.model, "model", ""),
            )
        except ModelUnavailable:
            self._finish_error(
                task,
                plain("会参谋", "对话服务暂时不可用，请稍后重试。"),
            )
        except AdvisorApiError as exc:
            if exc.code == "advisor_unreachable":
                self.store.task_state(
                    task["task_id"], "pending", error="advisor_unreachable"
                )
                self._stop.wait(0.5)
                return True
            self._finish_error(
                task,
                self._error_view(
                    exc.code,
                    exc.extra,
                    resume={
                        "action": value.get("action", "meetings"),
                        "arguments": value.get("arguments", {}),
                    },
                ),
            )
        except Exception:
            LOG.exception("Bot task failed: %s", task["task_id"])
            self.store.task_state(task["task_id"], "failed", error="processing_failed")
        return True

    def _finish_error(self, task, card):
        self.store.task_state(task["task_id"], "sending")
        try:
            self._send(
                card,
                task["actor"],
                task["scope"],
                reply_to=task["message_id"] if task["kind"] == "text" else "",
                delivery_id="task-error:" + task["task_id"],
            )
        except Exception:
            self.store.task_state(
                task["task_id"], "uncertain", error="delivery_unknown"
            )
            return
        self.store.task_state(task["task_id"], "done")

    def _intent(self, task, intent, snapshot):
        name = intent.action
        if name == "out_of_scope":
            return view(
                "会参谋", "我可以帮你管理会参谋会议和订阅，并解释这些功能的使用方式。"
            ), None
        if name in ("help", "explain"):
            return view("会参谋", intent.reply or "选择下面的功能开始。"), None
        if name in ("meetings", "status", "subscriptions"):
            return self._dispatch(
                task, name, {"filters": intent.filters} if name == "meetings" else {}
            )
        if intent.meeting_ref:
            raw = json.loads(task["input"])["text"]
            if intent.meeting_ref not in raw or name not in ("join", "subscribe"):
                return plain("请选择会议", "请从会议列表选择要操作的场次。"), None
            try:
                no, password = parse_meeting_reference(intent.meeting_ref)
            except CommandError:
                return plain("会议引用无效", "请提供完整会议链接或 9 位会议号。"), None
            return self._dispatch(
                task,
                name,
                {
                    "meeting_no": no,
                    **({"password": password} if name == "join" else {}),
                },
            )
        items = snapshot.get("items", [])
        target = next((i for i in items if i["id"] == intent.target_id), None)
        if target and name in target.get("allowed", []):
            # Snapshots written before per-action arguments carried one flat dict.
            arguments = target.get("arguments") or {}
            if isinstance(arguments, dict) and name in arguments:
                arguments = arguments[name]
            return self._dispatch(task, name, arguments)
        # Never pick the newest request or guess a target from a stale/missing snapshot.
        if name in ("join", "subscribe"):
            return self._meetings(task, {"filters": intent.filters, "choose": name})
        if name in ("end", "approve", "deny", "revoke"):
            return self._status(task)
        return self._subscriptions(task)

    def _dispatch(self, task, name, args):
        if name in WRITES:
            operation_id = str(uuid5(NAMESPACE_URL, "bot-operation:" + task["task_id"]))
            self.store.remember_operation(operation_id, task)
            accepted = self.advisor.enqueue_operation(
                operation_id, task["actor"], name, args
            )
            if accepted.get("state") != "pending":
                return plain(
                    "操作已处理",
                    "这项操作已经处理过，请查看当前状态或已收到的结果通知。",
                ), None
            # Joining completes almost immediately, so the transient ack would be
            # immediately followed by the result and only add confusion.
            if name == "join":
                return None, None
            return plain(
                "正在处理",
                "已接收操作，完成后会通知你，无需重复提交。",
            ), None
        if name == "meetings":
            return self._meetings(task, args)
        if name == "status":
            return self._status(task)
        if name == "subscriptions":
            return self._subscriptions(task)
        if name == "resume":
            return self._dispatch(task, args["action"], args.get("arguments", {}))
        return plain("会参谋", "选择功能开始。"), None

    def _meetings(self, task, args):
        result = self.advisor.list_meetings(task["actor"])
        rows = [r for r in result.get("meetings", []) if r.get("meeting_no")]
        sessions = {
            s["instance_key"]: s
            for s in self.advisor.list_sessions(task["actor"]).get("sessions", [])
            if s.get("instance_key")
        }
        filters = args.get("filters", {})
        rows = [
            r
            for r in rows
            if (not filters.get("title") or filters["title"] in r["title"])
            and r["start_ts"] >= filters.get("start_after", 0)
            and r["start_ts"] < filters.get("start_before", 10**11)
        ]
        page = max(0, int(args.get("page", 0)))
        selected = rows[page * 5 : (page + 1) * 5]
        items, targets = [], []
        for row in selected:
            arguments = {"meeting_no": row["meeting_no"]}
            if row.get("instance_key"):
                arguments["instance_key"] = row["instance_key"]
            start = datetime.datetime.fromtimestamp(
                row["start_ts"], ZoneInfo("Asia/Shanghai")
            )
            end = datetime.datetime.fromtimestamp(
                row["end_ts"], ZoneInfo("Asia/Shanghai")
            )
            session = sessions.get(row.get("instance_key") or "")
            phase_note = ""
            # Per-action arguments: one item can carry both join and end targets.
            item_arguments = {"join": dict(arguments), "subscribe": dict(arguments)}
            allowed = ["join", "subscribe"]
            if session is not None and session.get("phase") in PHASES:
                phase = session["phase"]
                phase_note = "\n会参谋：" + PHASES[phase]
                if phase in ("running", "paused"):
                    item_arguments["end"] = {"session_id": session["session_id"]}
                    allowed = ["end", "subscribe"]
                else:
                    allowed = []
            text = (
                f"**{escape_md(row['title'])}**\n"
                f"{start:%m-%d %H:%M}–{end:%m-%d %H:%M} · 会议号 {row['meeting_no']}\n"
                + ("进行中 · " if row.get("in_progress") else "")
                + ("你是组织者" if row.get("is_organizer") else "非组织者")
                + phase_note
            )
            # Subscription lookup is resolved at execution; a meeting occurrence
            # is not itself a subscription grant.
            buttons = []
            if "end" in allowed:
                buttons.append(
                    action(
                        "停止会参谋",
                        "end",
                        item_arguments["end"],
                        danger=True,
                        confirm_title="确认停止会参谋",
                        confirm_text=STOP_CONFIRM_TEXT,
                    )
                )
            if "join" in allowed:
                buttons.append(action("入会", "join", arguments))
            if "subscribe" in allowed:
                buttons.append(action("申请订阅", "subscribe", arguments))
            items.append({"text": text, "actions": buttons})
            targets.append(
                {
                    "id": row.get("instance_key")
                    or f"meeting:{row['meeting_no']}:{row['start_ts']}",
                    "label": row["title"],
                    "arguments": item_arguments,
                    "allowed": allowed,
                }
            )
        nav = []
        if page:
            nav.append(
                action("上一页", "meetings", {"page": page - 1, "filters": filters})
            )
        if (page + 1) * 5 < len(rows):
            nav.append(
                action("下一页", "meetings", {"page": page + 1, "filters": filters})
            )
        nav += [
            action("刷新列表", "meetings", {"page": page, "filters": filters}),
            *navigation()[1:],
        ]
        return view(
            "会议列表",
            "点击对应会议右侧的按钮。" if items else "没有符合条件的会议。",
            items=items,
            actions=nav,
        ), {"items": targets, "page": page}

    def _status(self, task):
        actor = task["actor"]
        sessions = self.advisor.list_sessions(actor).get("sessions", [])
        items, targets = [], []
        for session in sessions:
            status = self.advisor.session_status(session["session_id"])
            sid = session["session_id"]
            args = {"session_id": sid}
            collecting = any(
                s.get("state") == "live" for s in status.get("sources", [])
            )
            buttons = (
                [
                    action(
                        "停止会参谋",
                        "end",
                        args,
                        danger=True,
                        confirm_title=STOP_CONFIRM_TITLE,
                        confirm_text=STOP_CONFIRM_TEXT,
                    )
                ]
                if status["phase"] in ("running", "paused")
                else []
            )
            items.append(
                {
                    "text": meeting_header(session["title"], session["meeting_no"])
                    + "\n"
                    + PHASES.get(status["phase"], "状态未知")
                    + "\n"
                    + ("客户端采集连接已建立" if collecting else "等待客户端开始采集"),
                    "actions": buttons,
                }
            )
            targets.append(
                {
                    "id": sid,
                    "label": session["title"],
                    "arguments": args,
                    "allowed": ["end"],
                }
            )
            for sub in status.get("subscriptions", []):
                state = sub["state"]
                number = sub["request_no"]
                if state not in ("requested", "approved"):
                    continue
                args = {"request_no": number}
                buttons = (
                    [action("同意", "approve", args), action("拒绝", "deny", args)]
                    if state == "requested"
                    else [action("撤销订阅", "revoke", args, danger=True)]
                )
                label = (
                    sub.get("subscriber_name")
                    or sub.get("subscriber_open_id")
                    or "参会者"
                )
                items.append(
                    {
                        "text": escape_md(label) + " · " + STATES[state],
                        "actions": buttons,
                    }
                )
                targets.append(
                    {
                        "id": f"subscription:{number}",
                        "label": label,
                        "arguments": args,
                        "allowed": ["approve", "deny"]
                        if state == "requested"
                        else ["revoke"],
                    }
                )
        return view(
            "当前状态", "" if items else "当前没有进行中的会参谋会话。", items=items
        ), {"items": targets}

    def _subscriptions(self, task):
        rows = self.advisor.my_subscriptions(task["actor"]).get("subscriptions", [])
        items, targets = [], []
        for row in rows:
            if row["state"] not in ("requested", "approved"):
                continue
            args = {"request_no": row["request_no"]}
            items.append(
                {
                    "text": meeting_header(row.get("title"), row["meeting_no"])
                    + "\n"
                    + STATES[row["state"]],
                    "actions": [
                        action(
                            "撤回申请" if row["state"] == "requested" else "取消订阅",
                            "unsubscribe",
                            args,
                        )
                    ],
                }
            )
            targets.append(
                {
                    "id": f"subscription:{row['request_no']}",
                    "label": row.get("title", ""),
                    "arguments": args,
                    "allowed": ["unsubscribe"],
                }
            )
        return view(
            "我的订阅", "" if items else "当前没有待审批或已批准的订阅。", items=items
        ), {"items": targets}

    def _error_view(self, code, extra, *, resume=None):
        if code != "authorization_required":
            return plain(
                "操作未完成", ERRORS.get(code, "操作失败，请刷新状态后重试。")
            )
        labels = {
            "feishu": "授权飞书",
            "nsdp": "提交版本计划凭据",
            "jira": "提交 Jira 凭据",
        }
        missing = extra.get("missing_credentials") or [extra]
        actions = []
        for item in missing:
            url = item.get("authorize_url") or item.get("submit_url")
            if isinstance(url, str) and url.startswith(
                ("https://", "http://127.0.0.1:", "http://localhost:")
            ):
                actions.append(
                    {"label": labels.get(item.get("provider"), "前往授权"), "url": url}
                )
        if resume:
            actions.append(action("检查并继续", "resume", resume))
        actions += navigation()
        return view(
            "需要完成授权",
            "请在授权页面完成操作，然后点击「检查并继续」。链接 10 分钟内有效。",
            actions=actions,
        )

    def _notification_view(self, kind, payload, actor):
        if kind.startswith("operation."):
            name = payload["action"]
            if kind != "operation.succeeded":
                error = payload.get("error", {})
                return self._error_view(
                    error.get("code", ""),
                    error,
                    resume={"action": name, "arguments": payload.get("arguments", {})},
                )
            result = payload.get("result", {})
            text = {
                "join": "已入会，会参谋会话已建立。请确保会参谋客户端已开启；采集状态请查看当前状态。",
                "end": "已接收停止请求，收尾完成后会另行通知。",
                "subscribe": "订阅申请已提交，等待会议负责人同意。",
                "approve": "已批准订阅，之后的新回答会发送给对方。",
                "deny": "已拒绝订阅申请。",
                "revoke": "已撤销订阅，对方不再接收新的回答。",
                "unsubscribe": "已取消订阅或撤回待审批申请。",
            }[name]
            if name == "join" and result.get("phase") != "running":
                text = (
                    "会参谋会话已建立，当前状态："
                    + PHASES.get(result.get("phase"), "状态未知")
                    + "。"
                )
            if name == "unsubscribe" and result.get("state") == "subscriber_cancelled":
                text = "已撤回待审批申请或取消订阅，不再接收新的回答。"
            if name == "subscribe" and result.get("state") == "approved":
                text = "你已订阅该会议，之后的新回答将发送给你。"
            expected = {
                "approve": "approved",
                "deny": "denied",
                "revoke": "owner_revoked",
                "unsubscribe": "subscriber_cancelled",
            }
            if name in expected and result.get("state") != expected[name]:
                text = (
                    "该订阅当前状态："
                    + STATES.get(result.get("state"), "状态未知")
                    + "，本次没有改变已有结果。"
                )
            if name == "end" and result.get("phase") == "ended":
                text = "会参谋已停止。"
            return plain("入会成功" if name == "join" else "操作结果", text)
        if kind == "subscription.requested":
            args = {"request_no": payload["request_no"]}
            return view(
                "订阅申请",
                f"{escape_md(payload.get('subscriber_display') or payload['subscriber_open_id'])} "
                f"申请接收「{escape_md(payload['title'])}」（会议号 {payload['meeting_no']}）的会参谋回答。",
                actions=[
                    action("同意", "approve", args),
                    action("拒绝", "deny", args),
                    *navigation(),
                ],
            )
        if kind.startswith("subscription."):
            state = kind.split(".", 1)[1]
            return plain(
                "订阅结果", payload.get("text") or STATES.get(state, "订阅状态已更新")
            )
        labels = {
            "session.paused": "会参谋已暂停",
            "session.running": "会参谋已恢复",
            "session.draining": "会参谋正在停止",
            "session.ended": "会参谋已停止",
        }
        reason = {
            "owner_presence": "负责人离会或回会，服务状态已同步。",
            "meeting_ended": "飞书会议已结束。",
            "idle_timeout": "长时间没有收到音频。",
            "drain_deadline": "收尾达到时限，服务已停止。",
            "manual": "停止请求已生效。",
        }
        return plain(
            labels.get(kind, "会参谋通知"),
            meeting_header(
                payload.get("title"), payload.get("meeting_no", ""), markdown=False
            )
            + "\n"
            + payload.get("text", reason.get(payload.get("reason"), "状态已更新。")),
        )

    def _update_source(self, payload, card):
        context = self.store.operation_context(payload.get("operation_id", ""))
        old = self.store.card(context.get("source_card", ""))
        if (
            self.transport is not None
            and old
            and old["message_id"]
            and hasattr(self.transport, "update_card")
        ):
            replacement = json.loads(old["view"])
            args = payload.get("arguments", {})
            name = payload.get("action")
            result = payload.get("result") or {}
            updated = False
            for item in replacement.get("items", []):
                matching = [
                    a
                    for a in item.get("actions", [])
                    if a["action"] == name and a.get("arguments") == args
                ]
                if matching:
                    original = {
                        a["action"]: a.get("arguments", {})
                        for a in item.get("actions", [])
                    }
                    item["text"] += "\n**" + card["title"] + "**\n" + card["text"]
                    item["actions"] = [
                        a for a in item["actions"] if a["action"] not in WRITES
                    ]
                    self._rearm_source_item(item, name, original, result, context)
                    updated = True
            if not updated:
                replacement = view(card["title"], card["text"])
            updated_card = self.store.save_card(old["scope"], old["actor"], replacement)
            self.store.bind_message(updated_card, old["message_id"])
            try:
                self.transport.update_card(
                    old["message_id"], OutboundMessage.from_view(replacement)
                )
            except Exception:
                LOG.warning(
                    "source card update failed; result notification remains authoritative"
                )

    def _rearm_source_item(self, item, name, original, result, context):
        """After a join/end result, keep the meeting item actionable: a joined
        item gains 停止会参谋, a stopped item regains 入会 for the same window."""
        if not result:
            return
        actions = []
        if name == "join" and result.get("session_id") and result.get(
            "phase", "running"
        ) in ("running", "paused"):
            actions.append(
                action(
                    "停止会参谋",
                    "end",
                    {"session_id": result["session_id"]},
                    danger=True,
                    confirm_title=STOP_CONFIRM_TITLE,
                    confirm_text=STOP_CONFIRM_TEXT,
                )
            )
        if name == "end" and result.get("session_id"):
            join_arguments = self._rejoin_arguments(
                context.get("scope", ""), result["session_id"]
            )
            if join_arguments:
                actions.append(action("入会", "join", join_arguments))
        subscribe = original.get("subscribe")
        if subscribe:
            actions.append(action("申请订阅", "subscribe", subscribe))
        item["actions"] = actions + item["actions"]

    def _rejoin_arguments(self, scope, session_id):
        _, snapshot, _ = self.store.context(scope)
        for item in (snapshot or {}).get("items", []):
            arguments = item.get("arguments") or {}
            if not isinstance(arguments, dict):
                continue
            end = arguments.get("end")
            join = arguments.get("join")
            if isinstance(end, dict) and end.get("session_id") == session_id:
                return join if isinstance(join, dict) else None
        return None

    def poll_once(self):
        if self.transport is None:
            return
        # Existing meeting-model replies retain Markdown and their established outbox contract.
        for row in self.advisor.pending_outbox(limit=self.outbox_limit).get("rows", []):
            payload = row.get("payload") or {}
            if not row.get("recipient_open_id") or not payload.get("text"):
                continue
            with log_context(session_id=row.get("session_id")):
                self._deliver_outbox(row, payload)
        for row in self.advisor.pending_notifications().get("notifications", []):
            with log_context(session_id=row.get("session_id")):
                self._deliver_notification(row)

    def _deliver_outbox(self, row, payload):
        assert self.transport is not None
        text = payload.get("text", "")
        if row.get("kind") == "reply" and row.get("meeting_no"):
            text = (
                meeting_header(row.get("title"), row["meeting_no"]) + "\n\n" + text
            )
        try:
            self.advisor.outbox_result(row["uuid"], "sending")
            self.transport.send_dm(
                row["recipient_open_id"],
                OutboundMessage(
                    text, payload.get("format", "text"), delivery_id=row["uuid"]
                ),
            )
        except Exception:
            self.advisor.outbox_result(
                row["uuid"], "uncertain", error="delivery_unknown"
            )
        else:
            self.advisor.outbox_result(row["uuid"], "sent")

    def _deliver_notification(self, row):
        actor = row["recipient"]
        payload = json.loads(row["payload"])
        if not self.advisor.notification_result(row["uuid"], "sending").get(
            "claimed"
        ):
            return
        # Draining is almost always followed by the ended notification; showing
        # the transient "stopping" message only confuses users.
        if row["kind"] in SILENT_NOTIFICATIONS:
            self.advisor.notification_result(row["uuid"], "sent")
            return
        scope = self.store.latest_scope(actor, self.scope(actor))
        card = self._notification_view(row["kind"], payload, actor)
        try:
            mid = self._send(card, actor, scope, delivery_id=row["uuid"])
        except DeliveryRejected:
            self.advisor.notification_result(
                row["uuid"], "pending", error="explicit_rejection"
            )
        except Exception:
            self.advisor.notification_result(
                row["uuid"], "uncertain", error="delivery_unknown"
            )
        else:
            self.advisor.notification_result(row["uuid"], "sent", message_id=mid)
            self._update_source(payload, card)
            self.store.observe_event(scope, row["uuid"], card["title"])

    def _execute_operations(self):
        while not self._stop.is_set():
            try:
                rows = self.advisor.pending_operations().get("operations", [])
                for row in rows:
                    identifier = row["operation_id"]
                    with self._operations_lock:
                        if identifier in self._operations or len(self._operations) >= 4:
                            continue
                        self._operations.add(identifier)

                    def execute(op=identifier):
                        try:
                            self.advisor.execute_operation(op)
                        except Exception:
                            LOG.warning(
                                "operation execution interrupted; durable job will resume"
                            )
                        finally:
                            with self._operations_lock:
                                self._operations.discard(op)

                    thread = threading.Thread(
                        target=execute, name="bot-operation", daemon=True
                    )
                    thread.start()
            except Exception:
                LOG.warning("operation queue unavailable")
            self._stop.wait(self.poll_interval)

    def start_polling(self):
        if self._threads:
            return
        self._stop.clear()

        def tasks():
            while not self._stop.is_set():
                if not self.process_once():
                    self._stop.wait(0.05)

        def notifications():
            while not self._stop.is_set():
                try:
                    self.poll_once()
                except Exception:
                    LOG.warning("notification poll interrupted")
                self._stop.wait(self.poll_interval)

        for target in (tasks, tasks, notifications, self._execute_operations):
            thread = threading.Thread(target=target, daemon=True)
            self._threads.append(thread)
            thread.start()

    def stop_polling(self, timeout=65):
        self._stop.set()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))
        self._threads = []
