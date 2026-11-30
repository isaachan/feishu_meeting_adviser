"""Feishu long connection, quick durable callbacks and schema 2.0 transport."""

import json
import logging
from uuid import NAMESPACE_URL, uuid4, uuid5

import lark_oapi as lark

from .render import DeliveryRejected, OutboundMessage, render
from .service import BotService

LOG = logging.getLogger(__name__)


class LarkTransport:
    def __init__(
        self, app_id, app_secret, *, rich_text=True, jira_url="", jira_project_keys=()
    ):
        self.api = lark.Client.builder().app_id(app_id).app_secret(app_secret).build()
        self.rich_text = rich_text
        self.jira_url = jira_url
        self.jira_project_keys = tuple(jira_project_keys)

    def _render(self, message, rich_text):
        if (
            isinstance(message, OutboundMessage)
            and message.view is not None
            and not rich_text
        ):
            return render(str(message), rich_text=False)
        return render(
            message,
            rich_text=self.rich_text and rich_text,
            jira_url=self.jira_url,
            jira_project_keys=self.jira_project_keys,
        )

    def send_dm(self, open_id, message) -> str:
        response = self.api.im.v1.message.create(self._create_request(open_id, message))
        if (
            not response.success()
            and response.code in (230001, 230099)
            and self._is_rich(message)
        ):
            LOG.warning("rich DM rejected (code=%s); retrying as text", response.code)
            response = self.api.im.v1.message.create(
                self._create_request(open_id, message, rich_text=False)
            )
        if not response.success():
            raise DeliveryRejected(f"lark create failed: {response.code}")
        return response.data.message_id

    def send_reply(self, message_id, message) -> str:
        response = self.api.im.v1.message.reply(
            self._reply_request(message_id, message)
        )
        if (
            not response.success()
            and response.code in (230001, 230099)
            and self._is_rich(message)
        ):
            LOG.warning(
                "rich reply rejected (code=%s); retrying as text", response.code
            )
            response = self.api.im.v1.message.reply(
                self._reply_request(message_id, message, rich_text=False)
            )
        if not response.success():
            raise DeliveryRejected(f"lark reply failed: {response.code}")
        return response.data.message_id

    def _is_rich(self, message):
        return (
            self.rich_text
            and isinstance(message, OutboundMessage)
            and message.msg_format == "markdown"
        )

    def _create_request(self, open_id, message, *, rich_text=True):
        rendered = self._render(message, rich_text)
        body = (
            lark.im.v1.CreateMessageRequestBody.builder()
            .receive_id(open_id)
            .msg_type(rendered.msg_type)
            .content(json.dumps(rendered.content, ensure_ascii=False))
            .uuid(
                str(
                    uuid5(
                        NAMESPACE_URL,
                        getattr(message, "delivery_id", "") or str(uuid4()),
                    )
                )
            )
            .build()
        )
        return (
            lark.im.v1.CreateMessageRequest.builder()
            .receive_id_type("open_id")
            .request_body(body)
            .build()
        )

    def _reply_request(self, message_id, message, *, rich_text=True):
        suffix = "" if rich_text else ":text"
        uuid = str(uuid5(NAMESPACE_URL, message_id + str(message) + suffix))
        rendered = self._render(message, rich_text)
        body = (
            lark.im.v1.ReplyMessageRequestBody.builder()
            .msg_type(rendered.msg_type)
            .content(json.dumps(rendered.content, ensure_ascii=False))
            .uuid(uuid)
            .build()
        )
        return (
            lark.im.v1.ReplyMessageRequest.builder()
            .message_id(message_id)
            .request_body(body)
            .build()
        )

    def update_card(self, message_id, message):
        content = self._render(message, True).content
        body = (
            lark.im.v1.PatchMessageRequestBody.builder()
            .content(json.dumps(content, ensure_ascii=False))
            .build()
        )
        request = (
            lark.im.v1.PatchMessageRequest.builder()
            .message_id(message_id)
            .request_body(body)
            .build()
        )
        response = self.api.im.v1.message.patch(request)
        if not response.success():
            raise RuntimeError(f"lark card update failed: {response.code}")


def run(
    service: BotService,
    app_id: str,
    app_secret: str,
    *,
    rich_text=True,
    jira_url="",
    jira_project_keys=(),
):
    """Receive messages/cards quickly; durable workers own all slow operations."""
    service.transport = LarkTransport(
        app_id,
        app_secret,
        rich_text=rich_text,
        jira_url=jira_url,
        jira_project_keys=jira_project_keys,
    )
    service.start_polling()

    def on_message(event):
        message = getattr(getattr(event, "event", None), "message", None)
        if message is None or message.message_type != "text":
            return
        sender = getattr(event.event, "sender", None)
        if sender is None or getattr(sender, "sender_type", None) == "app":
            return
        if message.chat_type == "group" and not getattr(message, "mentions", None):
            return
        open_id = getattr(getattr(sender, "sender_id", None), "open_id", None)
        try:
            body = json.loads(message.content or "{}")
        except (ValueError, TypeError):
            return
        text = body.get("text", "") if isinstance(body, dict) else ""
        service.handle_message(
            open_id,
            text,
            message.message_id,
            tenant=getattr(getattr(event, "header", None), "tenant_key", "") or "",
            chat_type=message.chat_type,
            chat_id=message.chat_id,
        )

    def on_card(event):
        raw = json.loads(lark.JSON.marshal(event))
        data = raw.get("event") or {}
        toast = service.handle_card(
            (data.get("operator") or {}).get("open_id", ""),
            (data.get("action") or {}).get("value"),
            (raw.get("header") or {}).get("event_id", ""),
        )
        from lark_oapi.event.callback.model.p2_card_action_trigger import (
            P2CardActionTriggerResponse,
        )

        return P2CardActionTriggerResponse({"toast": toast})

    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .register_p2_card_action_trigger(on_card)
        .build()
    )
    client = lark.ws.Client(
        app_id, app_secret, event_handler=handler, log_level=lark.LogLevel.INFO
    )
    LOG.info("会参谋 Bot 已启动（对话与卡片回调长连接）")
    try:
        client.start()
    finally:
        service.stop_polling()
