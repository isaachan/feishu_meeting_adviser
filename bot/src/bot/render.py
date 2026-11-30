"""Feishu outbound rendering: plain text or restricted Markdown (reply-md-v1).

The bot owns presentation. Advisor/Gateway only produce semantic content; this
module turns an OutboundMessage into a Feishu message type and content payload.
Anything doubtful falls back to plain text so a reply is never lost.
"""

from dataclasses import dataclass
from .cards import render_view, text_fallback
import logging
import re


LOG = logging.getLogger(__name__)


class DeliveryRejected(Exception):
    """Feishu explicitly rejected a send: retrying cannot duplicate a delivery."""


MAX_MARKDOWN_BYTES = 12_000
CARD_MARKDOWN_TAG = "lark_md"

_HTML = re.compile(r"<[^>]*>")
_IMAGE = re.compile(r'!\[([^\]]*)\]\(([^)]*)(?:\s+"[^"]*")?\)')
_LINK = re.compile(r'\[([^\]]+)\]\(([^)]*)(?:\s+"[^"]*")?\)')
_FENCE = re.compile(r"^[ \t]*```[^\n]*$", re.MULTILINE)
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.*)$", re.MULTILINE)
_NESTED_LIST = re.compile(r"^[ \t]+(?=(?:[-*+]|\d+\.)[ \t])", re.MULTILINE)
_TABLE_SEPARATOR = re.compile(r"^[ \t]*\|?[ :|-]+\|?[ \t]*$", re.MULTILINE)
_BLANK_RUN = re.compile(r"\n{3,}")
_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>~|])")


def escape_md(text: str) -> str:
    """Escape inline Markdown specials in user-controlled text."""
    return _MD_SPECIAL.sub(r"\\\1", text)


def meeting_header(title, meeting_no, *, markdown=True) -> str:
    """One-line meeting label for outbound replies: ``标题（会议号 …）``."""
    label = " ".join((title or "").split())
    if not label:
        return f"会议 {meeting_no}"
    if not markdown:
        return f"{label}（会议号 {meeting_no}）"
    return f"**{escape_md(label)}**（会议号 {meeting_no}）"


class OutboundMessage(str):
    """A message body carrying its rendering format.

    Subclasses ``str`` so existing call sites and tests can keep treating it as
    text while transports read ``format`` to decide whether to render Markdown.
    """

    msg_format: str
    delivery_id: str
    view: dict | None

    def __new__(cls, text: str, format: str = "text", *, delivery_id=""):
        message = super().__new__(cls, text)
        message.msg_format = format if format in ("text", "markdown") else "text"
        message.delivery_id = delivery_id
        message.view = None
        return message

    @classmethod
    def from_view(cls, view, *, delivery_id=""):
        message = cls(text_fallback(view), "markdown", delivery_id=delivery_id)
        message.view = view
        return message


@dataclass(frozen=True)
class Rendered:
    msg_type: str
    content: dict


def render(
    message: str | OutboundMessage,
    *,
    rich_text: bool = True,
    jira_url: str = "",
    jira_project_keys: tuple = (),
) -> Rendered:
    text = str(message)
    fmt = message.msg_format if isinstance(message, OutboundMessage) else "text"
    if isinstance(message, OutboundMessage) and message.view is not None:
        return Rendered(
            "interactive",
            render_view(
                message.view,
                lambda value: (
                    sanitize_markdown(
                        value, jira_url=jira_url, jira_project_keys=jira_project_keys
                    )
                    or value
                ),
            ),
        )
    if not rich_text or fmt != "markdown":
        return _text(text)
    cleaned = sanitize_markdown(
        text, jira_url=jira_url, jira_project_keys=jira_project_keys
    )
    if cleaned is None:
        LOG.warning(
            "markdown render fell back to text (%s bytes)", len(text.encode("utf-8"))
        )
        return _text(text)
    return Rendered(
        "interactive",
        render_view({"title": "会参谋回答", "text": cleaned}, lambda value: value),
    )


def sanitize_markdown(
    text: str, *, jira_url: str = "", jira_project_keys: tuple = ()
) -> str | None:
    """Return the reply-md-v1 subset, or None when it must be sent as text."""
    if not isinstance(text, str) or not text.strip():
        return None
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _FENCE.sub("", cleaned)
    cleaned = _IMAGE.sub("", cleaned)
    cleaned = linkify_jira_keys(
        cleaned, jira_url=jira_url, project_keys=jira_project_keys
    )
    cleaned = _LINK.sub(_safe_link, cleaned)
    # Normalize Markdown's <URL> link targets before stripping HTML tags.
    cleaned = _HTML.sub("", cleaned)
    cleaned = _HEADING.sub(lambda match: f"**{match.group(1).strip()}**", cleaned)
    cleaned = _NESTED_LIST.sub("", cleaned)
    cleaned = _TABLE_SEPARATOR.sub("", cleaned)
    cleaned = _BLANK_RUN.sub("\n\n", cleaned)
    cleaned = cleaned.strip()
    if not cleaned or len(cleaned.encode("utf-8")) > MAX_MARKDOWN_BYTES:
        return None
    return cleaned


def linkify_jira_keys(
    text: str, *, jira_url: str = "", project_keys: tuple = ()
) -> str:
    """Wrap bare allowlisted Jira issue keys in Markdown links.

    ``project_keys`` is an explicit allowlist so lookalikes such as ``UTF-8``
    stay untouched. A code span containing only an issue key becomes a link;
    other inline code, existing links and bare URLs are kept verbatim.
    """
    base = (jira_url or "").strip().rstrip("/")
    keys = tuple(key for key in (project_keys or ()) if key)
    if not base or not keys:
        return text
    prefixes = "|".join(re.escape(key) for key in sorted(keys, key=len, reverse=True))
    issue_key = rf"(?:{prefixes})-\d+"
    pattern = re.compile(
        rf"(?P<code>`[^`\n]*`)"
        rf"|(?P<kept>\[[^\]]*\]\([^)]*\)|https?://[^\s)\]]*)"
        rf"|(?<![A-Za-z0-9_-])(?P<key>{issue_key})(?![A-Za-z0-9_-])"
    )

    def replace(match: re.Match) -> str:
        if match.group("kept") is not None:
            return match.group("kept")
        key = match.group("key")
        if match.group("code") is not None:
            key = match.group("code")[1:-1]
            if not re.fullmatch(issue_key, key):
                return match.group("code")
        return f"[{key}]({base}/browse/{key})"

    return pattern.sub(replace, text)


def _safe_link(match: re.Match) -> str:
    label, url = match.group(1), match.group(2)
    if url.startswith("<") and url.endswith(">"):
        url = url[1:-1]
    if not re.match(r"https?://", url, re.IGNORECASE):
        return label
    return f"[{label}]({url})"


def _text(text: str) -> Rendered:
    return Rendered("text", {"text": text})
