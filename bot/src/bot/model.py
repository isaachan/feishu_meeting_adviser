"""One bounded direct-API routing call. The model never executes business actions."""

from dataclasses import dataclass, field
import json
import hashlib
from pathlib import Path
from urllib import error, request

PROMPT_VERSION = "bot-dialogue-v1"
ACTIONS = (
    "meetings",
    "status",
    "subscriptions",
    "join",
    "end",
    "subscribe",
    "approve",
    "deny",
    "revoke",
    "unsubscribe",
    "help",
    "explain",
    "out_of_scope",
)
TOPICS = ("meetings", "join", "status", "end", "subscriptions", "authorization")
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "action": {"type": "string", "enum": list(ACTIONS)},
        "reply": {"type": "string"},
        "topic": {"type": "string", "enum": list(TOPICS)},
        "target_id": {"type": "string"},
        "meeting_ref": {"type": "string"},
        "title": {"type": "string"},
        "start_after": {"type": "number"},
        "start_before": {"type": "number"},
    },
    "required": ["action", "reply"],
}
TOOL = {
    "type": "function",
    "function": {
        "name": "route_bot",
        "description": "识别会参谋控制/订阅意图。返回意图供程序校验执行；不代表操作完成。",
        "parameters": SCHEMA,
    },
}


class ModelUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Intent:
    action: str
    reply: str = ""
    topic: str = ""
    target_id: str = ""
    meeting_ref: str = ""
    filters: dict = field(default_factory=dict)


def validate_intent(value):
    if not isinstance(value, dict) or set(value) - set(SCHEMA["properties"]):
        raise ModelUnavailable("invalid model result")
    action = value.get("action")
    if action not in ACTIONS or not isinstance(value.get("reply"), str):
        raise ModelUnavailable("invalid model intent")
    for key in ("topic", "target_id", "meeting_ref", "title"):
        if key in value and (not isinstance(value[key], str) or len(value[key]) > 1000):
            raise ModelUnavailable("invalid model parameter")
    if action == "explain" and value.get("topic") not in TOPICS:
        raise ModelUnavailable("invalid explanation topic")
    for key in ("start_after", "start_before"):
        if key in value and (
            type(value[key]) not in (int, float) or not 0 <= value[key] <= 10**11
        ):
            raise ModelUnavailable("invalid time filter")
    reply = value["reply"]
    if len(reply.encode("utf-8")) > 4000:
        raise ModelUnavailable("model reply too long")
    return Intent(
        action,
        reply,
        value.get("topic", ""),
        value.get("target_id", ""),
        value.get("meeting_ref", ""),
        {k: value[k] for k in ("title", "start_after", "start_before") if k in value},
    )


class DirectModel:
    def __init__(
        self, base_url, model, api_key, *, timeout=15, prompt_path=None, opener=None
    ):
        if not base_url.startswith(
            ("https://", "http://127.0.0.1:", "http://localhost:")
        ):
            raise ValueError("Bot model requires HTTPS (or a local test endpoint)")
        if not model or not api_key:
            raise ValueError("BOT_LLM_MODEL and BOT_LLM_API_KEY are required")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model, self.api_key, self.timeout = model, api_key, timeout
        self.prompt = Path(
            prompt_path or Path(__file__).with_name("prompts") / "dialogue.txt"
        ).read_text()
        self.prompt_version = (
            PROMPT_VERSION
            + ":"
            + hashlib.sha256(
                (self.prompt + json.dumps(SCHEMA, sort_keys=True)).encode()
            ).hexdigest()[:16]
        )
        self.opener = opener or request.build_opener()

    def plan(self, text, history, snapshot, *, now):
        messages = [
            {"role": "system", "content": self.prompt},
            *history,
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "now": now,
                        "interaction_snapshot": snapshot,
                        "user_message": text,
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        body = {
            "model": self.model,
            "messages": messages,
            "tools": [TOOL],
            "tool_choice": "auto",
            "max_tokens": 700,
            "temperature": 0,
        }
        req = request.Request(
            self.url,
            data=json.dumps(body).encode(),
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/json",
            },
        )
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError("model response too large")
            message = json.loads(raw)["choices"][0]["message"]
            calls = message.get("tool_calls")
            if calls:
                if len(calls) != 1 or calls[0]["function"]["name"] != "route_bot":
                    raise ValueError("invalid tool call")
                value = json.loads(calls[0]["function"]["arguments"])
            else:
                value = json.loads(message["content"])
            return validate_intent(value)
        except (error.URLError, OSError, ValueError, KeyError, IndexError, TypeError):
            raise ModelUnavailable(
                "Bot model unavailable or invalid response"
            ) from None
