"""Validation of explicit meeting references. No legacy command parser.

Meeting-reference rules are ported verbatim from the legacy advisor
``parse_meeting_reference`` (nine-digit number or https://vc.feishu.cn/j/ link
with optional single ``pwd`` query parameter).
"""

import re
from urllib.parse import parse_qsl, urlsplit

MEETING_LINK_HOST = "vc.feishu.cn"
_MEETING_NO = re.compile(r"[0-9]{9}")


class CommandError(Exception):
    def __init__(self, hint):
        self.hint = hint
        super().__init__(hint)


def validate_meeting_no(value) -> str:
    if not isinstance(value, str) or not _MEETING_NO.fullmatch(value):
        raise CommandError("会议号必须是 9 位数字")
    return value


def parse_meeting_reference(value) -> tuple[str, str]:
    """Returns (meeting_no, password); ported from the legacy advisor rules."""
    if not isinstance(value, str) or not value.strip():
        raise CommandError("需要 9 位会议号或会议链接")
    text = value.strip()
    if "://" not in text:
        return validate_meeting_no(text), ""
    try:
        url = urlsplit(text)
    except ValueError:
        raise CommandError("会议链接无效") from None
    if (
        url.scheme != "https"
        or url.hostname != MEETING_LINK_HOST
        or url.username
        or url.password
        or url.fragment
    ):
        raise CommandError(f"会议链接必须是 https://{MEETING_LINK_HOST}/j/ 形式")
    match = re.fullmatch(r"/j/([0-9]{9})", url.path.rstrip("/"))
    if not match:
        raise CommandError("会议链接必须指向 9 位会议号")
    passwords = [
        item
        for key, item in parse_qsl(url.query, keep_blank_values=True)
        if key == "pwd" and item
    ]
    if len(set(passwords)) > 1:
        raise CommandError("会议链接携带了多个不同的密码")
    password = passwords[-1] if passwords else ""
    if len(password) > 64 or not password.isprintable():
        raise CommandError("会议链接中的密码无效")
    return match.group(1), password
