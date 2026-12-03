"""Schema 2.0 presentation shared by dialogue, controls, notifications and replies."""


def action(label, name, arguments=None, *, danger=False, confirm_title="", confirm_text=""):
    return {
        "label": label,
        "action": name,
        "arguments": arguments or {},
        "danger": danger,
        "confirm_title": confirm_title,
        "confirm_text": confirm_text,
    }


def navigation():
    return [
        action("会议列表", "meetings"),
        action("当前状态", "status"),
        action("我的订阅", "subscriptions"),
    ]


def view(title, text="", *, items=None, actions=None):
    return {
        "title": title,
        "text": text,
        "items": items or [],
        "actions": navigation() if actions is None else actions,
    }


def plain(title, text=""):
    """A status/result message rendered as a plain text message, not a card."""
    return {
        "title": title,
        "text": text,
        "items": [],
        "actions": [],
        "plain": True,
    }


def plain_text(value):
    return "\n".join(part for part in (value["title"], value.get("text", "")) if part)


def _button(item):
    result = {
        "tag": "button",
        "text": {"tag": "plain_text", "content": item["label"]},
        "type": "danger" if item.get("danger") else "default",
    }
    if item.get("url"):
        result["behaviors"] = [{"type": "open_url", "default_url": item["url"]}]
    else:
        result["behaviors"] = [{"type": "callback", "value": item["value"]}]
    if item.get("danger"):
        result["confirm"] = {
            "title": {
                "tag": "plain_text",
                "content": item.get("confirm_title") or "确认操作",
            },
            "text": {
                "tag": "plain_text",
                "content": item.get("confirm_text") or ("确认" + item["label"] + "？"),
            },
        }
    return result


def render_view(value, markdown):
    elements = []
    if value.get("text"):
        elements.append({"tag": "markdown", "content": markdown(value["text"])})
    for index, item in enumerate(value.get("items", [])):
        if index:
            elements.append({"tag": "hr"})
        columns = [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "elements": [{"tag": "markdown", "content": markdown(item["text"])}],
            }
        ]
        if item.get("actions"):
            columns.append(
                {
                    "tag": "column",
                    "width": "auto",
                    "vertical_align": "center",
                    "elements": [_button(a) for a in item["actions"]],
                }
            )
        elements.append({"tag": "column_set", "flex_mode": "none", "columns": columns})
    if value.get("actions"):
        elements.append(
            {
                "tag": "column_set",
                "flex_mode": "none",
                "columns": [
                    {
                        "tag": "column",
                        "width": "weighted",
                        "weight": 1,
                        "elements": [_button(a)],
                    }
                    for a in value["actions"]
                ],
            }
        )
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": value["title"]},
            "template": "blue",
        },
        "body": {"elements": elements or [{"tag": "markdown", "content": "暂无内容"}]},
    }


def text_fallback(value):
    parts = [value["title"], value.get("text", "")]
    parts.extend(item["text"] for item in value.get("items", []))
    parts.extend(
        a["label"] + "：" + a["url"] for a in value.get("actions", []) if a.get("url")
    )
    parts.append("交互卡片暂不可用，可用自然语言描述要进行的会议或订阅操作。")
    return "\n\n".join(p for p in parts if p)
