"""CLI: ``bot serve`` wires the service against advisor + Feishu long connection."""

import argparse
import logging
import os

from . import __version__
from .advisor_client import AdvisorClient
from .service import BotService
from .model import DirectModel
from .runtime import DialogueStore

LOG = logging.getLogger(__name__)


def _env_flag(name, default=True):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _jira_project_keys(value):
    """Parse a comma-separated Jira project-key allowlist."""
    return tuple(key.strip() for key in (value or "").split(",") if key.strip())


def main() -> None:
    parser = argparse.ArgumentParser(description="会参谋 bot（IM 控制面/通知面）")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the bot node")
    serve.add_argument(
        "--database",
        default=os.environ.get("BOT_DATABASE", "data/bot/dialogue.sqlite3"),
    )
    serve.add_argument("--llm-base-url", default=os.environ.get("BOT_LLM_BASE_URL", ""))
    serve.add_argument("--llm-model", default=os.environ.get("BOT_LLM_MODEL", ""))
    serve.add_argument("--llm-api-key", default=os.environ.get("BOT_LLM_API_KEY", ""))
    serve.add_argument("--llm-timeout", type=float, default=15)
    serve.add_argument("--prompt-file", default=os.environ.get("BOT_PROMPT_FILE"))
    serve.add_argument("--context-seconds", type=int, default=7200)
    serve.add_argument("--advisor-url", default="http://127.0.0.1:8380")
    serve.add_argument("--app-id", default=os.environ.get("BOT_APP_ID", ""))
    serve.add_argument("--app-secret", default=os.environ.get("BOT_APP_SECRET", ""))
    serve.add_argument("--poll-interval", type=float, default=1.0)
    serve.add_argument(
        "--rich-text",
        action=argparse.BooleanOptionalAction,
        default=_env_flag("BOT_RICH_TEXT"),
        help="render Markdown replies as Feishu rich text (default: BOT_RICH_TEXT, on)",
    )
    serve.add_argument(
        "--jira-url",
        default=os.environ.get("JIRA_URL", ""),
        help="Jira base URL used to linkify ticket keys (default: JIRA_URL)",
    )
    serve.add_argument(
        "--jira-project-keys",
        default=os.environ.get("JIRA_PROJECT_KEYS", ""),
        help="comma-separated Jira project-key allowlist for "
        "linkifying (default: JIRA_PROJECT_KEYS)",
    )

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )

    if not (args.app_id and args.app_secret):
        raise SystemExit(
            "BOT_APP_ID/BOT_APP_SECRET (or --app-id/--app-secret) required"
        )

    if not (args.llm_base_url and args.llm_model and args.llm_api_key):
        raise SystemExit("BOT_LLM_BASE_URL/BOT_LLM_MODEL/BOT_LLM_API_KEY required")
    if not 1 <= args.context_seconds <= 7200 or not 0 < args.llm_timeout <= 60:
        raise SystemExit(
            "context must be 1..7200 seconds; model timeout must be 0..60 seconds"
        )
    model = DirectModel(
        args.llm_base_url,
        args.llm_model,
        args.llm_api_key,
        timeout=args.llm_timeout,
        prompt_path=args.prompt_file,
    )
    store = DialogueStore(args.database, context_seconds=args.context_seconds)
    from .lark_bot import run

    service = BotService(
        AdvisorClient(args.advisor_url),
        transport=None,
        poll_interval=args.poll_interval,
        model=model,
        store=store,
        namespace=args.app_id,
    )
    LOG.info("bot %s starting (advisor %s)", __version__, args.advisor_url)
    try:
        run(
            service,
            args.app_id,
            args.app_secret,
            rich_text=args.rich_text,
            jira_url=args.jira_url,
            jira_project_keys=_jira_project_keys(args.jira_project_keys),
        )
    finally:
        service.stop_polling()
        store.close()


if __name__ == "__main__":
    main()
