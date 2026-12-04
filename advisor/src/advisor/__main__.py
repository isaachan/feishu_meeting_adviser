"""CLI: ``advisor serve`` wires store + ingest + supervisor + HTTP API."""

import argparse
import logging
import signal
import threading
from pathlib import Path

from . import __version__
from .api import AdvisorApi, StubCalendarValidator, build_api_server
from .auth_client import HttpAuthClient
from .gui_policy import load_gui_policy
from .ingest import IngestServer, start_ingest_thread
from meeting_shared.jsonlog import setup_logging
from .model_backend import RemoteModelBackend
from .rule_backend import RuleBackend
from .settings import AdviserSettings
from .store import SessionStore
from .stt_client import RemoteSttSessionFactory
from .supervisor import SessionSupervisor

LOG = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(description='会参谋云端会话核心（advisor 节点）')
    parser.add_argument('--version', action='version', version=__version__)
    sub = parser.add_subparsers(dest='command', required=True)

    init = sub.add_parser('init', help='initialize the session database')
    init.add_argument('--data-dir', type=Path, default=Path('data'))

    serve = sub.add_parser('serve', help='run the advisor node')
    serve.add_argument('--data-dir', type=Path, default=Path('data'))
    serve.add_argument('--api-host', default='127.0.0.1',
                       help='API bind address (default 127.0.0.1)')
    serve.add_argument('--api-port', type=int, default=8380)
    serve.add_argument('--ingest-port', type=int, default=8400)
    serve.add_argument('--ingest-url', default='ws://127.0.0.1:8400/ingest',
                       help='ingest URL rendered into recorder commands')
    serve.add_argument('--stt-url', default='ws://127.0.0.1:8392')
    serve.add_argument('--gateway-url', default='http://127.0.0.1:8377')
    serve.add_argument('--auth-url', default='http://127.0.0.1:8381')
    serve.add_argument('--observe-poll-s', type=float, default=15)
    serve.add_argument('--observe-timeout-s', type=float, default=10)
    serve.add_argument('--max-observation-age-s', type=float, default=60)
    serve.add_argument('--approval-ttl-s', type=float, default=1800)
    serve.add_argument('--drain-deadline-s', type=float, default=600)
    serve.add_argument('--reply-validity-s', type=float, default=3600)
    serve.add_argument('--model', choices=['remote', 'rule'], default='remote')
    serve.add_argument('--remote-backend', choices=['fake', 'opencode'], default='opencode',
                       help='gateway backend tag sent with inference jobs')
    serve.add_argument('--decision-output', choices=['decision-v1', 'decision-v2'],
                       default='decision-v2',
                       help='inference output contract (default: decision-v2, '
                            'reply-md-v1 Markdown; v1 is the rollback)')
    serve.add_argument('--calendar', choices=['stub', 'feishu'], default='feishu',
                       help='calendar validation mode (default: real Feishu reads)')
    serve.add_argument('--calendar-stub', action='store_true',
                       help='[deprecated] same as --calendar stub')
    serve.add_argument('--calendar-stub-description', default='')
    serve.add_argument('--nsdp', choices=['noam', 'stub'], default='noam',
                       help='NSDP organizer notification mode; stub is for test beds '
                            '(default: noam)')
    serve.add_argument('--nsdp-nag-s', type=float, default=300,
                       help='re-authorization DM reminder interval seconds')
    serve.add_argument('--gui-policy', type=Path, default=None,
                       help='path to gui/pyproject.toml for the client version gate')

    args = parser.parse_args()
    setup_logging('advisor', version=__version__)

    if args.command == 'init':
        SessionStore.initialize(args.data_dir / 'adviser.sqlite3')
        print('initialized', args.data_dir / 'adviser.sqlite3')
        return

    gui_policy = None
    try:
        gui_policy = load_gui_policy(args.gui_policy)
    except ValueError as exc:
        parser.error(str(exc))
    if gui_policy is not None:
        LOG.info('gui policy: min_supported=%s source=%s',
                 gui_policy.min_supported, args.gui_policy)

    database = args.data_dir / 'adviser.sqlite3'
    if not database.exists():
        SessionStore.initialize(database)
    if min(args.observe_poll_s, args.observe_timeout_s, args.max_observation_age_s,
           args.approval_ttl_s, args.drain_deadline_s, args.reply_validity_s) <= 0:
        parser.error('meeting observation budgets must be positive')
    settings = AdviserSettings(remote_url=args.gateway_url,
                                remote_backend=args.remote_backend,
                                decision_output=args.decision_output,
                                observe_poll_s=args.observe_poll_s,
                                observe_timeout_s=args.observe_timeout_s,
                                max_observation_age_s=args.max_observation_age_s,
                                approval_ttl_s=args.approval_ttl_s,
                                drain_deadline_s=args.drain_deadline_s,
                                reply_validity_s=args.reply_validity_s,
                                nsdp_nag_seconds=args.nsdp_nag_s)
    store = SessionStore(database)

    # The gateway's scoped tool does actual NSDP lookups on demand; advisor only
    # keeps the owner re-authorization notices (NSDP and Jira).
    from .nsdp import NsdpService
    nsdp_service = NsdpService(HttpAuthClient(args.auth_url), store)

    if args.model == 'rule':
        backend_factory = lambda: RuleBackend()  # noqa: E731
    else:
        backend_factory = lambda: RemoteModelBackend(settings)  # noqa: E731

    ingest = IngestServer(store, RemoteSttSessionFactory(args.stt_url),
                          port=args.ingest_port)
    auth_client = HttpAuthClient(args.auth_url)
    meeting_observer = None
    if args.calendar == 'feishu' and not args.calendar_stub:
        from .meeting_observer import FeishuMeetingObserver
        meeting_observer = FeishuMeetingObserver(
            store, auth_client, timeout_s=args.observe_timeout_s,
            max_age_s=args.max_observation_age_s)
    supervisor = SessionSupervisor(store, settings, backend_factory=backend_factory,
                                   ingest_activity=ingest.activity_snapshot,
                                   close_ingest=ingest.close_session,
                                   source_connected=ingest.source_connected,
                                   nsdp=nsdp_service,
                                   meeting_observer=meeting_observer)
    docs_fetcher = None
    if args.calendar == 'stub' or args.calendar_stub:
        calendar_validator = StubCalendarValidator(args.calendar_stub_description)
    else:
        from .calendar import FeishuCalendarValidator
        from .feishu_docs import FeishuDocsFetcher
        calendar_validator = FeishuCalendarValidator(HttpAuthClient(args.auth_url))
        docs_fetcher = FeishuDocsFetcher(auth_client)
    api = AdvisorApi(store, supervisor, auth_client=auth_client,
                      calendar_validator=calendar_validator,
                      ingest_url=args.ingest_url,
                      approval_ttl_s=settings.approval_ttl_s,
                      drain_deadline_s=settings.drain_deadline_s,
                      idle_timeout_s=settings.idle_timeout_s,
                      docs_fetcher=docs_fetcher)
    stop_ingest = start_ingest_thread(ingest)
    supervisor.start()
    server = build_api_server(api, host=args.api_host, port=args.api_port,
                              gui_policy=gui_policy)
    LOG.info('advisor %s: api on %s, ingest on %s (model=%s)',
             __version__, server.server_address, args.ingest_port, args.model)
    def stop(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        supervisor.stop()
        stop_ingest()
        store.close()


if __name__ == '__main__':
    main()
