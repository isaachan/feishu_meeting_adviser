"""Deterministic model stand-in for existing business-chain scenarios only.

Production Bot has no command parser. These phrases are stable fixture inputs;
new direct-API integration tests exercise the actual wire protocol separately.
"""

import re
from bot.model import Intent


class ScenarioModel:
    model = "scenario-fixture"
    prompt_version = "scenario-v1"

    def plan(self, text, history, snapshot, **kwargs):
        if text.startswith("入会 "):
            return Intent("join", meeting_ref=text.split(" ", 1)[1])
        if "我想收到会议" in text:
            return Intent("subscribe", meeting_ref=re.search(r"\d{9}", text).group())
        if text == "状态":
            return Intent("status")
        if text == "会议列表":
            return Intent("meetings")
        if text == "我的订阅":
            return Intent("subscriptions")
        names = {
            "结束会议": "end",
            "同意": "approve",
            "拒绝": "deny",
            "撤销": "revoke",
            "取消订阅": "unsubscribe",
        }
        for prefix, action in names.items():
            if text.startswith(prefix):
                items = [
                    i
                    for i in snapshot.get("items", [])
                    if action in i.get("allowed", [])
                ]
                if "#" in text:
                    number = text.split("#", 1)[1]
                    items = [i for i in items if i["id"] == f"subscription:{number}"]
                return Intent(
                    action, target_id=items[0]["id"] if len(items) == 1 else ""
                )
        return Intent("out_of_scope")
