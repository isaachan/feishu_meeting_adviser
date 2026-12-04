"""Session domain persistence: schema, store and unit-of-work repositories.

Ported from legacy advisor adviser_schema/adviser_store/adviser_repositories
(2026-11-10), adapted per plan C: sessions replace meetings+local_sessions and
carry owner/meeting_no/event binding/stream token/lease; channels are local+im
only (no Feishu meeting channel); subscriptions per STATE_MACHINES.md.
"""
from collections.abc import Callable
import json
import sqlite3
from uuid import NAMESPACE_URL, uuid5

from .errors import StateError, StorageError
from .control import SCHEMA as CONTROL_SCHEMA
from .models import JobState, ReplyState

SCHEMA_VERSION = 15

# Synthetic calendar id for instant meetings that have no calendar event. The
# recorder/ingest binding stays ``<calendar_id>/<event_id>``; for instant
# meetings it is ``adhoc/<vc_meeting_id>`` and the VC id is the instance anchor.
ADHOC_CALENDAR_ID = 'adhoc'

SCHEMA = (
    '''CREATE TABLE sessions (
        session_id TEXT PRIMARY KEY, owner_open_id TEXT NOT NULL,
        meeting_no TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
        event_calendar_id TEXT NOT NULL, event_id TEXT NOT NULL,
        meeting_instance_key TEXT NOT NULL,
        phase TEXT NOT NULL DEFAULT 'running', stream_token TEXT NOT NULL,
        organizer_open_id TEXT NOT NULL DEFAULT '',
        generation INTEGER NOT NULL DEFAULT 0, decided_generation INTEGER NOT NULL DEFAULT 0,
        error TEXT, retry_at REAL NOT NULL DEFAULT 0, cooldown_until REAL NOT NULL DEFAULT 0,
        material_version TEXT, material_state TEXT NOT NULL DEFAULT 'disabled',
        created_ns INTEGER NOT NULL, started_at REAL NOT NULL, ended_ns INTEGER,
        last_audio_at REAL, drain_deadline_at REAL,
        owner_presence TEXT, observed_at REAL, vc_meeting_id TEXT,
        drain_diagnostics TEXT,
        idle_timeout_s INTEGER NOT NULL DEFAULT 900,
        nsdp_hold INTEGER NOT NULL DEFAULT 0,
        lease_owner TEXT, lease_expires_at REAL)''',
    'CREATE UNIQUE INDEX sessions_instance ON sessions(meeting_instance_key) '
    "WHERE phase IN ('running','paused','draining')",
    'CREATE UNIQUE INDEX sessions_vc_meeting ON sessions(vc_meeting_id) '
    "WHERE vc_meeting_id IS NOT NULL AND phase IN ('running','paused','draining')",
    'CREATE INDEX sessions_owner ON sessions(owner_open_id, phase)',
    'CREATE INDEX sessions_meeting ON sessions(meeting_no, phase)',
    '''CREATE TABLE inputs (
        delivery_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, sequence INTEGER NOT NULL,
        body TEXT NOT NULL, created_ns INTEGER NOT NULL)''',
    'CREATE INDEX input_session ON inputs(session_id,sequence)',
    '''CREATE TABLE context (
        session_id TEXT NOT NULL, sentence_key TEXT NOT NULL, body TEXT NOT NULL,
        suppressed INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL,
        PRIMARY KEY (session_id,sentence_key))''',
    '''CREATE TABLE jobs (
        job_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, generation INTEGER NOT NULL,
        snapshot TEXT NOT NULL, role_version TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending', result TEXT, created_ns INTEGER NOT NULL,
        context_version TEXT, timings TEXT)''',
    'CREATE INDEX job_session ON jobs(session_id,generation)',
    '''CREATE TABLE outbox (
        uuid TEXT PRIMARY KEY, session_id TEXT NOT NULL, kind TEXT NOT NULL,
        content TEXT NOT NULL, evidence TEXT NOT NULL, generation INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending', error TEXT, created_ns INTEGER NOT NULL,
        sent_at REAL, context_version TEXT, answer_uuid TEXT NOT NULL,
        channel TEXT NOT NULL, recipient_id TEXT,
        delivery_deadline_at REAL)''',
    'CREATE INDEX outbox_answer ON outbox(answer_uuid)',
    'CREATE INDEX outbox_session ON outbox(session_id,state)',
    '''CREATE TABLE session_materials (
        session_id TEXT PRIMARY KEY, body TEXT NOT NULL, loaded_ns INTEGER NOT NULL)''',
    '''CREATE TABLE sources (
        session_id TEXT NOT NULL, source TEXT NOT NULL,
        acked_sequence INTEGER NOT NULL DEFAULT 0, last_sequence INTEGER,
        last_seen_ns INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'live',
        lost_from INTEGER, lost_to INTEGER, speaker TEXT,
        PRIMARY KEY (session_id,source))''',
    '''CREATE TABLE subscriptions (
        request_no INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
        subscriber_open_id TEXT NOT NULL, state TEXT NOT NULL,
        created_ns INTEGER NOT NULL, decided_ns INTEGER,
        approval_deadline_at REAL, closed_by TEXT)''',
    'CREATE INDEX subscriptions_session ON subscriptions(session_id,state)',
    'CREATE INDEX subscriptions_deadline ON subscriptions(state,approval_deadline_at)',
    '''CREATE TABLE session_claims (
        user_open_id TEXT NOT NULL, session_id TEXT NOT NULL,
        kind TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
        created_ns INTEGER NOT NULL, released_ns INTEGER,
        PRIMARY KEY (user_open_id, session_id))''',
    'CREATE UNIQUE INDEX session_claims_active ON session_claims(user_open_id) WHERE active=1',
    '''CREATE TABLE supervisor_grants (
        login_name TEXT PRIMARY KEY, open_id TEXT, enabled INTEGER NOT NULL DEFAULT 0,
        updated_ns INTEGER NOT NULL, updated_by TEXT NOT NULL DEFAULT 'admin')''',
    '''CREATE TABLE app_config (
        key TEXT PRIMARY KEY, value TEXT NOT NULL,
        updated_ns INTEGER NOT NULL, updated_by TEXT NOT NULL DEFAULT 'admin')''',
    '''CREATE TABLE idempotency (
        key TEXT PRIMARY KEY, fingerprint TEXT, response TEXT NOT NULL,
        created_ns INTEGER NOT NULL)''',
    '''CREATE TABLE gui_devices (
        token_sha256 TEXT PRIMARY KEY, open_id TEXT NOT NULL,
        user_name TEXT, user_email TEXT,
        created_ns INTEGER NOT NULL, last_seen_ns INTEGER NOT NULL)''',
    'CREATE INDEX gui_devices_owner ON gui_devices(open_id)',
    '''CREATE TABLE users (
        open_id TEXT PRIMARY KEY, name TEXT, en_name TEXT, email TEXT, user_id TEXT,
        checked_ns INTEGER NOT NULL DEFAULT 0)''',
)

SCHEMA += CONTROL_SCHEMA

SESSION_PHASES = ('running', 'paused', 'draining', 'ended')
SESSION_TRANSITIONS = {('running', 'paused'), ('paused', 'running'),
                       ('running', 'draining'), ('paused', 'draining'),
                       ('draining', 'ended')}
SUBSCRIPTION_STATES = ('requested', 'approved', 'denied', 'expired',
                       'subscriber_cancelled', 'owner_revoked', 'revoked')
DEFAULT_DRAIN_DEADLINE_S = 600  # engineering default (STATE_MACHINES v2 §5)


def meeting_instance_key(meeting_no: str, event_calendar_id: str, event_id: str,
                         occurrence_start: int) -> str:
    """STATE_MACHINES v2 §0: meeting_no + authoritative occurrence identity."""
    normalized = event_id if '/' in event_id else f'{event_calendar_id}/{event_id}'
    return f'{meeting_no}|{normalized}|{int(occurrence_start)}'


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def decode_mapping(raw):
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise StorageError('invalid stored mapping')
    return value


FaultHook = Callable[[str], None]


def payload_bytes(connection: sqlite3.Connection) -> int:
    return sum(connection.execute(
        f'SELECT COALESCE(SUM(length(CAST({column} AS BLOB))),0) FROM {table}'
    ).fetchone()[0]
        for table, column in (('inputs', 'body'), ('context', 'body'),
                              ('jobs', 'snapshot'), ('jobs', 'result'),
                              ('outbox', 'content'), ('outbox', 'evidence'),
                              ('session_materials', 'body')))


class JobRepository:
    def __init__(self, connection: sqlite3.Connection, checkpoint: FaultHook):
        self.connection = connection
        self.checkpoint = checkpoint

    def decision_state(self, job_id: str) -> JobState:
        row = self.connection.execute('SELECT state FROM jobs WHERE job_id=?', (job_id,)).fetchone()
        if row is None:
            raise StorageError('unknown adviser job')
        try:
            return JobState(row['state'])
        except ValueError:
            raise StorageError('invalid adviser job state') from None

    def abandon(self, job_id: str) -> None:
        changed = self.connection.execute(
            'UPDATE jobs SET state=? WHERE job_id=? AND state IN (?,?)',
            (JobState.ABANDONED, job_id, JobState.PENDING, JobState.RUNNING)).rowcount
        if changed != 1:
            raise StorageError('illegal adviser job transition')
        self.checkpoint('after_job_abandoned')

    def complete(self, job_id: str, *, result: str, snapshot: str) -> None:
        changed = self.connection.execute(
            'UPDATE jobs SET state=?,result=?,snapshot=? WHERE job_id=? AND state IN (?,?)',
            (JobState.COMPLETE, result, snapshot, job_id,
             JobState.PENDING, JobState.RUNNING)).rowcount
        if changed != 1:
            raise StorageError('illegal adviser job transition')
        self.checkpoint('after_job_completed')

    def claim(self, job_id: str) -> None:
        changed = self.connection.execute(
            'UPDATE jobs SET state=? WHERE job_id=? AND state=?',
            (JobState.RUNNING, job_id, JobState.PENDING)).rowcount
        if changed != 1:
            raise StorageError('adviser job is no longer pending')

    def retry(self, job_id: str) -> None:
        changed = self.connection.execute(
            'UPDATE jobs SET state=? WHERE job_id=? AND state=?',
            (JobState.PENDING, job_id, JobState.RUNNING)).rowcount
        if changed != 1:
            raise StorageError('adviser job is not running')

    def recover_running(self) -> None:
        self.connection.execute(
            'UPDATE jobs SET state=? WHERE state=?', (JobState.PENDING, JobState.RUNNING))

    def pending_for(self, session_id: str) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            "SELECT job_id,snapshot FROM jobs WHERE session_id=? "
            "AND state IN ('pending','running')", (session_id,))]

    def pending_snapshots_before(self, session_id: str, generation: int) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            "SELECT job_id,snapshot FROM jobs WHERE session_id=? AND state='pending' "
            'AND generation<?', (session_id, generation))]

    def abandon_with_snapshot(self, job_id: str, snapshot: str) -> None:
        self.connection.execute(
            "UPDATE jobs SET state='abandoned',snapshot=? WHERE job_id=?",
            (snapshot, job_id))

    def insert_if_absent(self, *, job_id: str, session_id: str, generation: int,
                         snapshot: str, role_version: str, created_ns: int,
                         context_version: str | None) -> None:
        self.connection.execute(
            'INSERT OR IGNORE INTO jobs(job_id,session_id,generation,snapshot,role_version,'
            'created_ns,context_version) VALUES (?,?,?,?,?,?,?)',
            (job_id, session_id, generation, snapshot, role_version, created_ns,
             context_version))

    def replace_pending_snapshot(self, job_id: str, snapshot: str) -> None:
        self.connection.execute(
            "UPDATE jobs SET snapshot=? WHERE job_id=? AND state='pending'",
            (snapshot, job_id))

    def count_inflight(self, session_id: str) -> int:
        return self.connection.execute(
            "SELECT count(*) FROM jobs WHERE session_id=? "
            "AND state IN ('pending','running')", (session_id,)).fetchone()[0]

    def abandon_pending(self, session_id: str) -> None:
        self.connection.execute(
            "UPDATE jobs SET state='abandoned' WHERE session_id=? "
            "AND state IN ('pending','running')", (session_id,))

    def abandon_if_active(self, job_id: str) -> None:
        self.connection.execute(
            "UPDATE jobs SET state='abandoned' "
            "WHERE job_id=? AND state IN ('pending','running')", (job_id,))

    def get(self, job_id: str) -> dict | None:
        row = self.connection.execute(
            'SELECT * FROM jobs WHERE job_id=?', (job_id,)).fetchone()
        return dict(row) if row else None

    def record_timings(self, job_id: str, raw: str) -> None:
        self.connection.execute('UPDATE jobs SET timings=? WHERE job_id=?', (raw, job_id))

    def timings_rows(self, session_id: str) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            'SELECT job_id,generation,state,created_ns,timings FROM jobs '
            'WHERE session_id=? ORDER BY created_ns', (session_id,))]

    def state(self, job_id: str) -> str | None:
        row = self.connection.execute(
            'SELECT state FROM jobs WHERE job_id=?', (job_id,)).fetchone()
        return row['state'] if row else None

    def has_running(self, session_id: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM jobs WHERE session_id=? AND state='running' LIMIT 1",
            (session_id,)).fetchone()
        return row is not None


class SessionRepository:
    def __init__(self, connection: sqlite3.Connection, checkpoint: FaultHook):
        self.connection = connection
        self.checkpoint = checkpoint

    def require(self, session_id: str) -> dict:
        row = self.connection.execute(
            'SELECT * FROM sessions WHERE session_id=?', (session_id,)).fetchone()
        if row is None:
            raise StorageError('unknown adviser session')
        return dict(row)

    def complete_decision(self, session_id: str, *, generation: int) -> None:
        changed = self.connection.execute(
            '''UPDATE sessions SET decided_generation=MAX(decided_generation,?),
               error=NULL,retry_at=0 WHERE session_id=?''',
            (generation, session_id)).rowcount
        if changed != 1:
            raise StorageError('unknown adviser session')
        self.checkpoint('after_session_updated')

    def record_job_failure(self, session_id: str, *, reason: str, retry_at: float) -> None:
        changed = self.connection.execute(
            'UPDATE sessions SET error=?,retry_at=? WHERE session_id=?',
            (reason, retry_at, session_id)).rowcount
        if changed != 1:
            raise StorageError('unknown adviser session')

    def schedule_reply_recheck(self, session_id: str) -> None:
        changed = self.connection.execute(
            'UPDATE sessions SET generation=generation+1,retry_at=0 WHERE session_id=?',
            (session_id,)).rowcount
        if changed != 1:
            raise StorageError('unknown adviser session')

    def bump_generation(self, session_id: str, generation: int) -> None:
        self.connection.execute(
            'UPDATE sessions SET generation=? WHERE session_id=?',
            (generation, session_id))

    def set_cooldown(self, session_id: str, until: float) -> None:
        changed = self.connection.execute(
            'UPDATE sessions SET cooldown_until=? WHERE session_id=?',
            (until, session_id)).rowcount
        if changed != 1:
            raise StorageError('unknown adviser session')

    def find_binding(self, meeting_no: str, event_calendar_id: str,
                     event_id: str) -> dict | None:
        row = self.connection.execute(
            "SELECT * FROM sessions WHERE meeting_no=? AND event_calendar_id=? "
            "AND event_id=? AND phase IN ('running','paused') "
            'ORDER BY started_at DESC LIMIT 1',
            (meeting_no, event_calendar_id, event_id)).fetchone()
        return dict(row) if row else None

    def find_instance(self, key: str) -> dict | None:
        row = self.connection.execute(
            "SELECT * FROM sessions WHERE meeting_instance_key=? "
            "AND phase IN ('running','paused','draining') "
            'ORDER BY started_at DESC LIMIT 1', (key,)).fetchone()
        return dict(row) if row else None

    def find_vc(self, vc_meeting_id: str) -> dict | None:
        row = self.connection.execute(
            "SELECT * FROM sessions WHERE vc_meeting_id=? "
            "AND phase IN ('running','paused','draining') "
            'ORDER BY started_at DESC LIMIT 1', (vc_meeting_id,)).fetchone()
        return dict(row) if row else None

    def insert(self, *, session_id: str, owner_open_id: str, meeting_no: str,
               title: str, event_calendar_id: str, event_id: str, instance_key: str,
               stream_token: str, organizer_open_id: str, material_version: str | None,
               material_state: str, created_ns: int, started_at: float,
               idle_timeout_s: int, vc_meeting_id: str | None) -> None:
        self.connection.execute(
            '''INSERT INTO sessions(
                   session_id,owner_open_id,meeting_no,title,
                   event_calendar_id,event_id,meeting_instance_key,phase,
                   stream_token,organizer_open_id,material_version,
                   material_state,created_ns,started_at,last_audio_at,
                   idle_timeout_s,vc_meeting_id)
               VALUES (?,?,?,?,?,?,?,'running',?,?,?,?,?,?,?,?,?)''',
            (session_id, owner_open_id, meeting_no, title[:200],
             event_calendar_id, event_id, instance_key, stream_token, organizer_open_id,
             material_version, material_state, created_ns, started_at, started_at,
             idle_timeout_s, vc_meeting_id))

    def phase(self, session_id: str) -> str | None:
        row = self.connection.execute(
            'SELECT phase FROM sessions WHERE session_id=?', (session_id,)).fetchone()
        return row['phase'] if row else None

    def transition(self, session_id: str, phase: str, *, ended_ns: int | None,
                   deadline: float | None) -> None:
        self.connection.execute(
            'UPDATE sessions SET phase=?,ended_ns=?,drain_deadline_at='
            'COALESCE(?,drain_deadline_at) WHERE session_id=?',
            (phase, ended_ns, deadline, session_id))

    def set_drain_deadline(self, session_id: str, deadline: float) -> None:
        self.connection.execute(
            "UPDATE sessions SET drain_deadline_at=? WHERE session_id=? "
            "AND phase='draining' AND drain_deadline_at IS NULL",
            (deadline, session_id))

    def record_observation(self, session_id: str, *, presence: str, observed_at: float) -> None:
        self.connection.execute(
            'UPDATE sessions SET owner_presence=?,observed_at=? WHERE session_id=?',
            (presence, observed_at, session_id))

    def apply_observation(self, session_id: str, *, phase: str, presence: str,
                          observed_at: float, deadline: float | None) -> None:
        self.connection.execute(
            'UPDATE sessions SET phase=?,owner_presence=?,observed_at=?,'
            'drain_deadline_at=CASE WHEN ? IS NULL THEN drain_deadline_at ELSE ? END '
            'WHERE session_id=?',
            (phase, presence, observed_at, deadline, deadline, session_id))

    def other_active_same_meeting(self, meeting_no: str, session_id: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM sessions WHERE meeting_no=? AND session_id!=? "
            "AND phase IN ('running','paused') LIMIT 1",
            (meeting_no, session_id)).fetchone()
        return row is not None

    def bind_vc(self, session_id: str, meeting_id: str) -> None:
        self.connection.execute(
            'UPDATE sessions SET vc_meeting_id=? WHERE session_id=? '
            'AND vc_meeting_id IS NULL', (meeting_id, session_id))

    def acquire_lease(self, session_id: str, owner: str, *, expires_at: float,
                      now: float) -> bool:
        changed = self.connection.execute(
            '''UPDATE sessions SET lease_owner=?,lease_expires_at=?
               WHERE session_id=? AND (lease_owner IS NULL OR lease_expires_at<? OR lease_owner=?)''',
            (owner, expires_at, session_id, now, owner)).rowcount
        return changed == 1

    def lease_owner(self, session_id: str) -> str | None:
        row = self.connection.execute(
            'SELECT lease_owner FROM sessions WHERE session_id=?', (session_id,)).fetchone()
        return row['lease_owner'] if row else None

    def clear_leases(self) -> None:
        self.connection.execute(
            'UPDATE sessions SET lease_owner=NULL, lease_expires_at=NULL '
            'WHERE lease_owner IS NOT NULL')

    def release_lease(self, session_id: str, owner: str) -> None:
        self.connection.execute(
            'UPDATE sessions SET lease_owner=NULL,lease_expires_at=NULL '
            'WHERE session_id=? AND lease_owner=?', (session_id, owner))

    def record_audio(self, session_id: str, *, now: float) -> None:
        self.connection.execute(
            'UPDATE sessions SET last_audio_at=MAX(COALESCE(last_audio_at,0),?) '
            'WHERE session_id=?', (now, session_id))

    def settle_decided_generation(self, session_id: str) -> None:
        self.connection.execute(
            'UPDATE sessions SET decided_generation=generation,error=NULL,retry_at=0 '
            'WHERE session_id=?', (session_id,))

    def reject_generation(self, session_id: str, *, reason: str, retry_at: float,
                          generation: int) -> None:
        self.connection.execute(
            'UPDATE sessions SET error=?,retry_at=?,'
            'decided_generation=MAX(decided_generation,?) WHERE session_id=?',
            (reason, retry_at, generation, session_id))

    def end(self, session_id: str, *, ended_ns: int, diagnostics: str) -> None:
        self.connection.execute(
            "UPDATE sessions SET phase='ended',ended_ns=?,drain_diagnostics=? "
            'WHERE session_id=?', (ended_ns, diagnostics, session_id))

    def title_meeting(self, session_id: str) -> dict | None:
        row = self.connection.execute(
            'SELECT title,meeting_no FROM sessions WHERE session_id=?',
            (session_id,)).fetchone()
        return dict(row) if row else None

    def get(self, session_id: str) -> dict | None:
        row = self.connection.execute(
            'SELECT * FROM sessions WHERE session_id=?', (session_id,)).fetchone()
        return dict(row) if row else None

    def token(self, session_id: str) -> dict | None:
        row = self.connection.execute(
            'SELECT stream_token,phase FROM sessions WHERE session_id=?',
            (session_id,)).fetchone()
        return dict(row) if row else None

    def list_active(self, owner_open_id: str | None = None) -> list[dict]:
        query = ("SELECT * FROM sessions WHERE phase IN ('running','paused','draining')"
                 ' ORDER BY started_at DESC')
        params: tuple = ()
        if owner_open_id is not None:
            query = query.replace('WHERE phase', 'WHERE owner_open_id=? AND phase')
            params = (owner_open_id,)
        return [dict(row) for row in self.connection.execute(query, params)]

    def claimed_title(self, open_id: str) -> str | None:
        row = self.connection.execute(
            'SELECT s.title FROM session_claims c JOIN sessions s ON s.session_id=c.session_id '
            'WHERE c.user_open_id=? AND c.active=1 LIMIT 1', (open_id,)).fetchone()
        return row['title'] if row else None

    def list_all(self, limit: int) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            'SELECT * FROM sessions ORDER BY started_at DESC LIMIT ?', (limit,))]

    def find_active(self, owner_open_id: str, meeting_no: str,
                    phases: tuple[str, ...]) -> dict | None:
        placeholders = ','.join('?' * len(phases))
        row = self.connection.execute(
            f'SELECT * FROM sessions WHERE owner_open_id=? AND meeting_no=? '
            f'AND phase IN ({placeholders}) ORDER BY started_at DESC LIMIT 1',
            (owner_open_id, meeting_no, *phases)).fetchone()
        return dict(row) if row else None

    def recoverable(self) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            'SELECT session_id,phase FROM sessions '
            "WHERE phase IN ('running','paused','draining')")]

    def by_meeting_no(self, meeting_no: str) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            "SELECT * FROM sessions WHERE meeting_no=? AND phase IN ('running','paused') "
            'ORDER BY started_at DESC', (meeting_no,))]


class ReplyOutboxRepository:
    def __init__(self, connection: sqlite3.Connection, checkpoint: FaultHook):
        self.connection = connection
        self.checkpoint = checkpoint

    def cancel_pending(self, session_id: str) -> None:
        self.connection.execute(
            "UPDATE outbox SET state=? WHERE session_id=? AND kind='reply' AND state=?",
            (ReplyState.CANCELLED, session_id, ReplyState.PENDING))
        self.checkpoint('after_old_replies_cancelled')

    def save_reply(self, *, message_uuid: str, session_id: str, content: str,
                    evidence: str, generation: int, created_ns: int,
                    context_version: str | None, recipients: tuple[str, ...],
                    now: float, reply_validity_s: float = 3600) -> None:
        """One local fact row (sent) + one pending IM row per recipient."""
        targets = [('local', None, message_uuid, ReplyState.SENT, now)] + [
            ('im', recipient, str(uuid5(NAMESPACE_URL, f'{message_uuid}:im:{recipient}')),
             ReplyState.PENDING, None)
            for recipient in recipients]
        for channel, recipient, delivery_uuid, state, sent_at in targets:
            self.connection.execute(
                '''INSERT OR IGNORE INTO outbox(
                       uuid,session_id,kind,content,evidence,generation,created_ns,
                       context_version,answer_uuid,channel,recipient_id,state,sent_at,
                       delivery_deadline_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                 (delivery_uuid, session_id, 'reply', content, evidence, generation,
                  created_ns, context_version, message_uuid, channel, recipient,
                  state, sent_at, now + reply_validity_s if channel == 'im' else None))
        self.checkpoint('after_reply_saved')

    def recover_sending(self) -> None:
        self.connection.execute(
            "UPDATE outbox SET state=?,error='sender_interrupted' WHERE state=?",
            (ReplyState.UNCERTAIN, ReplyState.SENDING))

    def resolve(self, session_id: str, message_uuid: str, outcome: str, *, now: float) -> dict:
        row = self.connection.execute(
            'SELECT * FROM outbox WHERE session_id=? AND uuid=?',
            (session_id, message_uuid)).fetchone()
        allowed = {ReplyState.UNCERTAIN, ReplyState.SENDING, ReplyState.REJECTED}
        try:
            state = ReplyState(row['state']) if row else None
        except ValueError:
            raise StorageError('invalid reply state') from None
        if state not in allowed:
            raise StorageError('reply is not an unresolved send; check replies first')
        target = {'sent': ReplyState.SENT, 'retry': ReplyState.PENDING,
                  'cancel': ReplyState.CANCELLED}[outcome]
        changed = self.connection.execute(
            'UPDATE outbox SET state=?,error=NULL,sent_at=? WHERE uuid=? AND state IN (?,?,?)',
            (target, now if outcome == 'sent' else None, message_uuid,
             ReplyState.UNCERTAIN, ReplyState.SENDING, ReplyState.REJECTED)).rowcount
        if changed != 1:
            raise StorageError('illegal reply transition')
        return dict(row)

    def claim_sending(self, message_uuid: str) -> None:
        changed = self.connection.execute(
            'UPDATE outbox SET state=? WHERE uuid=? AND state=?',
            (ReplyState.SENDING, message_uuid, ReplyState.PENDING)).rowcount
        if changed != 1:
            raise StorageError('reply is no longer pending')

    def confirm_sent(self, message_uuid: str, *, now: float) -> dict:
        row = self.connection.execute(
            'SELECT * FROM outbox WHERE uuid=?', (message_uuid,)).fetchone()
        if row is None:
            raise StorageError('reply send state mismatch')
        try:
            state = ReplyState(row['state'])
        except ValueError:
            raise StorageError('invalid reply state') from None
        if state != ReplyState.SENDING:
            raise StorageError('reply send state mismatch')
        changed = self.connection.execute(
            'UPDATE outbox SET state=?,sent_at=?,error=NULL WHERE uuid=? AND state=?',
            (ReplyState.SENT, now, message_uuid, ReplyState.SENDING)).rowcount
        if changed != 1:
            raise StorageError('illegal reply transition')
        return dict(row)

    def mark_error(self, message_uuid: str, reason: str, *, uncertain: bool) -> None:
        target = ReplyState.UNCERTAIN if uncertain else ReplyState.REJECTED
        changed = self.connection.execute(
            'UPDATE outbox SET state=?,error=? WHERE uuid=? AND state=?',
            (target, reason, message_uuid, ReplyState.SENDING)).rowcount
        if changed != 1:
            raise StorageError('reply send state mismatch')

    def cancel_pending_recipients(self, session_id: str, keep: set[str]) -> None:
        """Revoked destinations must never receive an old pending answer."""
        rows = self.connection.execute(
            "SELECT uuid,recipient_id FROM outbox WHERE session_id=? AND kind='reply' "
            "AND channel='im' AND state='pending'", (session_id,)).fetchall()
        for row in rows:
            if row['recipient_id'] not in keep:
                self.connection.execute(
                    "UPDATE outbox SET state='cancelled',error='destination_disabled' "
                    "WHERE uuid=?", (row['uuid'],))

    def row(self, message_uuid: str) -> dict | None:
        row = self.connection.execute(
            'SELECT uuid,state,session_id FROM outbox WHERE uuid=?',
            (message_uuid,)).fetchone()
        return dict(row) if row else None

    def count(self, session_id: str, *, state: str, channel: str,
              kind: str = 'reply') -> int:
        return self.connection.execute(
            'SELECT count(*) FROM outbox WHERE session_id=? AND kind=? '
            'AND channel=? AND state=?',
            (session_id, kind, channel, state)).fetchone()[0]

    def pending_replies_with_evidence(self, session_id: str) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            "SELECT uuid,evidence FROM outbox WHERE session_id=? AND kind='reply' "
            "AND state='pending' AND channel='im'", (session_id,))]

    def cancel(self, message_uuid: str, *, error: str) -> None:
        self.connection.execute(
            "UPDATE outbox SET state='cancelled',error=? WHERE uuid=?",
            (error, message_uuid))

    def cancel_pending_replies(self, session_id: str, *, error: str) -> None:
        self.connection.execute(
            "UPDATE outbox SET state='cancelled',error=? "
            "WHERE session_id=? AND kind='reply' AND state='pending'",
            (error, session_id))

    def mark_sending_uncertain(self, session_id: str, *, error: str) -> None:
        self.connection.execute(
            "UPDATE outbox SET state='uncertain',error=? "
            "WHERE session_id=? AND kind='reply' AND state='sending'",
            (error, session_id))

    def expire_by_deadline(self, session_id: str, *, now: float) -> int:
        return self.connection.execute(
            "UPDATE outbox SET state='cancelled',error='reply_validity_expired' "
            "WHERE session_id=? AND kind='reply' AND channel='im' AND state='pending' "
            'AND delivery_deadline_at IS NOT NULL AND delivery_deadline_at<=?',
            (session_id, now)).rowcount

    def expire_stuck_sending(self, session_id: str, *, now: float) -> int:
        return self.connection.execute(
            "UPDATE outbox SET state='uncertain',error='delivery_budget_exhausted' "
            "WHERE session_id=? AND channel='im' AND state='sending' "
            'AND delivery_deadline_at IS NOT NULL AND delivery_deadline_at<=?',
            (session_id, now)).rowcount

    def pending_reply_row(self, session_id: str) -> dict | None:
        row = self.connection.execute(
            "SELECT * FROM outbox WHERE session_id=? AND kind='reply' AND state='pending' "
            "AND channel='im' ORDER BY created_ns DESC LIMIT 1", (session_id,)).fetchone()
        return dict(row) if row else None

    def recent_reply_rows(self, session_id: str, *, limit: int) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            "SELECT content,state FROM outbox WHERE session_id=? "
            "AND state IN ('sent','uncertain') GROUP BY answer_uuid "
            'ORDER BY created_ns DESC LIMIT ?', (session_id, limit))]

    def next_reply(self, session_id: str, *, now: float,
                   cooldown_until: float) -> dict | None:
        row = self.connection.execute(
            '''SELECT * FROM outbox AS candidate
               WHERE session_id=? AND kind='reply' AND channel='im' AND state='pending'
                 AND (? >= ? OR EXISTS(
                     SELECT 1 FROM outbox AS prior WHERE prior.answer_uuid=candidate.answer_uuid
                     AND prior.channel='im'
                     AND prior.state IN ('sent','uncertain','rejected')))
               ORDER BY created_ns LIMIT 1''',
            (session_id, now, cooldown_until)).fetchone()
        return dict(row) if row else None

    def pending_im_rows(self, *, limit: int) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            'SELECT o.uuid,o.session_id,o.kind,o.content,o.channel,o.recipient_id,'
            'o.created_ns,0 AS attempts,s.title,s.meeting_no FROM outbox o '
            'JOIN sessions s ON s.session_id=o.session_id '
            "WHERE o.kind IN ('reply','subscription_notice') AND o.channel='im' "
            "AND o.state='pending' ORDER BY o.created_ns LIMIT ?", (limit,))]

    def statistics(self, session_id: str) -> dict:
        return {row['state']: row['n'] for row in self.connection.execute(
            'SELECT state,count(*) n FROM outbox WHERE session_id=? GROUP BY state',
            (session_id,))}

    def has_unresolved(self, session_id: str) -> bool:
        row = self.connection.execute(
            'SELECT 1 FROM outbox WHERE session_id=? AND kind=? '
            "AND state IN ('pending','sending') LIMIT 1",
            (session_id, 'reply')).fetchone()
        return row is not None


class SubscriptionRepository:
    def __init__(self, connection: sqlite3.Connection, checkpoint: FaultHook):
        self.connection = connection
        self.checkpoint = checkpoint

    def row(self, request_no: int) -> dict | None:
        row = self.connection.execute(
            'SELECT * FROM subscriptions WHERE request_no=?', (request_no,)).fetchone()
        return dict(row) if row else None

    def require(self, request_no: int) -> dict:
        row = self.row(request_no)
        if row is None:
            raise StorageError('unknown subscription request')
        return row

    def insert(self, session_id: str, subscriber_open_id: str, *, now: float,
               approval_deadline_at: float) -> dict:
        cursor = self.connection.execute(
            'INSERT INTO subscriptions(session_id,subscriber_open_id,state,created_ns,'
            "approval_deadline_at) VALUES (?,?,'requested',?,?)",
            (session_id, subscriber_open_id, int(now * 1_000_000_000),
             approval_deadline_at))
        lastrowid = cursor.lastrowid
        if lastrowid is None:
            raise StorageError('subscription insert failed')
        return self.require(lastrowid)

    def settle(self, request_no: int, state: str, *, now: float,
               expected: str = 'requested', closed_by: str | None = None) -> dict:
        changed = self.connection.execute(
            'UPDATE subscriptions SET state=?,decided_ns=?,closed_by=? '
            'WHERE request_no=? AND state=?',
            (state, int(now * 1_000_000_000), closed_by,
             request_no, expected)).rowcount
        if changed != 1:
            raise StateError('invalid_state')
        self.checkpoint('after_subscription_decided')
        return self.require(request_no)

    def latest_for(self, session_id: str, subscriber_open_id: str) -> dict | None:
        row = self.connection.execute(
            'SELECT * FROM subscriptions WHERE session_id=? AND subscriber_open_id=? '
            'ORDER BY request_no DESC LIMIT 1', (session_id, subscriber_open_id)).fetchone()
        return dict(row) if row else None

    def approved_recipients(self, session_id: str, owner_open_id: str) -> tuple[str, ...]:
        rows = self.connection.execute(
            "SELECT subscriber_open_id FROM subscriptions WHERE session_id=? AND state='approved'",
            (session_id,)).fetchall()
        recipients = {row['subscriber_open_id'] for row in rows}
        recipients.add(owner_open_id)  # 组织者行：建会即写入的等价物
        return tuple(sorted(recipients))

    def due(self, moment: float, session_id: str | None = None) -> list[dict]:
        query = ("SELECT * FROM subscriptions WHERE state='requested' "
                 'AND approval_deadline_at IS NOT NULL AND approval_deadline_at<=?')
        params: tuple = (moment,)
        if session_id is not None:
            query += ' AND session_id=?'
            params = (moment, session_id)
        return [dict(row) for row in self.connection.execute(query, params)]

    def pending(self, session_id: str) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            "SELECT * FROM subscriptions WHERE session_id=? AND state='requested'",
            (session_id,))]

    def has_live(self, session_id: str, subscriber_open_id: str) -> bool:
        row = self.connection.execute(
            'SELECT 1 FROM subscriptions WHERE session_id=? '
            "AND subscriber_open_id=? AND state IN ('requested','approved') LIMIT 1",
            (session_id, subscriber_open_id)).fetchone()
        return row is not None

    def expire_pending(self, session_id: str, *, now_ns: int) -> int:
        return self.connection.execute(
            "UPDATE subscriptions SET state='expired',closed_by='system',decided_ns=? "
            "WHERE session_id=? AND state='requested'", (now_ns, session_id)).rowcount

    def all(self, limit: int) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            'SELECT request_no,session_id,subscriber_open_id,state FROM subscriptions '
            'ORDER BY request_no DESC LIMIT ?', (limit,))]

    def state(self, request_no: int) -> str | None:
        row = self.connection.execute(
            'SELECT state FROM subscriptions WHERE request_no=?', (request_no,)).fetchone()
        return row['state'] if row else None

    def for_subscriber(self, subscriber_open_id: str) -> list[dict]:
        return [{'request_no': row['request_no'], 'session_id': row['session_id'],
                 'meeting_no': row['meeting_no'], 'title': row['title'],
                 'state': row['state']}
                for row in self.connection.execute(
                    'SELECT s.request_no, s.session_id, s.state, e.meeting_no, e.title '
                    'FROM subscriptions s JOIN sessions e ON e.session_id = s.session_id '
                    'WHERE s.subscriber_open_id=? ORDER BY s.request_no DESC',
                    (subscriber_open_id,))]

    def for_session(self, session_id: str) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            'SELECT request_no,subscriber_open_id,state FROM subscriptions '
            'WHERE session_id=? ORDER BY request_no', (session_id,))]


class IdempotencyRepository:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def response(self, key: str) -> tuple[str | None, str] | None:
        row = self.connection.execute(
            'SELECT fingerprint,response FROM idempotency WHERE key=?', (key,)).fetchone()
        return (row['fingerprint'], row['response']) if row else None

    def save(self, key: str, fingerprint: str, response: str, *, now_ns: int) -> None:
        self.connection.execute(
            'INSERT OR IGNORE INTO idempotency(key,fingerprint,response,created_ns) '
            'VALUES (?,?,?,?)', (key, fingerprint, response, now_ns))


class ControlRepository:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def operation(self, operation_id: str) -> dict | None:
        row = self.connection.execute(
            'SELECT * FROM bot_operations WHERE operation_id=?', (operation_id,)).fetchone()
        return dict(row) if row is not None else None

    def pending_operations(self, limit: int) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            "SELECT * FROM bot_operations b WHERE state='pending' AND NOT EXISTS ("
            "SELECT 1 FROM bot_operations p WHERE p.actor=b.actor AND p.state='pending' "
            "AND p.rowid<b.rowid) ORDER BY created_at,rowid LIMIT ?", (limit,))]

    def cancel_notification(self, event_id: str) -> None:
        self.connection.execute(
            "UPDATE bot_notifications SET state='cancelled' "
            "WHERE event_id=? AND state='pending'", (event_id,))


class IngestRepository:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def ensure_source(self, session_id: str, source: str, *, now_ns: int) -> None:
        self.connection.execute(
            'INSERT OR IGNORE INTO sources(session_id,source,last_seen_ns) VALUES (?,?,?)',
            (session_id, source, now_ns))

    def live_sources(self, session_id: str) -> list[str]:
        return [row['source'] for row in self.connection.execute(
            "SELECT source FROM sources WHERE session_id=? AND state='live'", (session_id,))]

    def source_row(self, session_id: str, source: str) -> dict | None:
        row = self.connection.execute(
            'SELECT * FROM sources WHERE session_id=? AND source=?',
            (session_id, source)).fetchone()
        return dict(row) if row else None

    def advance_source(self, session_id: str, source: str, sequence: int, *,
                       now_ns: int) -> bool:
        row = self.connection.execute(
            'SELECT acked_sequence FROM sources WHERE session_id=? AND source=?',
            (session_id, source)).fetchone()
        if row is None:
            raise StorageError('unknown source')
        if sequence <= row['acked_sequence']:
            return False
        self.connection.execute(
            'UPDATE sources SET acked_sequence=?,last_seen_ns=? '
            'WHERE session_id=? AND source=?', (sequence, now_ns, session_id, source))
        return True

    def mark_drained(self, session_id: str, source: str, last_sequence: int) -> None:
        self.connection.execute(
            "UPDATE sources SET state='drained',last_sequence=? "
            'WHERE session_id=? AND source=?', (last_sequence, session_id, source))

    def mark_lost(self, session_id: str, source: str, *, lost_from=None,
                  lost_to=None) -> None:
        self.connection.execute(
            "UPDATE sources SET state='lost',lost_from=?,lost_to=? "
            'WHERE session_id=? AND source=?', (lost_from, lost_to, session_id, source))

    def reset_source(self, session_id: str, source: str, acked_sequence: int) -> None:
        self.connection.execute(
            "UPDATE sources SET state='live',acked_sequence=?,last_sequence=NULL,"
            'lost_from=NULL,lost_to=NULL WHERE session_id=? AND source=?',
            (acked_sequence, session_id, source))

    def record_gap(self, session_id: str, source: str, lost_from, lost_to) -> None:
        self.connection.execute(
            'UPDATE sources SET lost_from=?,lost_to=? WHERE session_id=? AND source=?',
            (lost_from, lost_to, session_id, source))

    def mark_all_lost(self, session_id: str) -> None:
        self.connection.execute(
            "UPDATE sources SET state='lost' WHERE session_id=? AND state='live'",
            (session_id,))

    def status_rows(self, session_id: str) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            'SELECT source,state,acked_sequence FROM sources WHERE session_id=?',
            (session_id,))]

    def source_states(self, session_id: str) -> list[str]:
        return [row['state'] for row in self.connection.execute(
            'SELECT state FROM sources WHERE session_id=?', (session_id,))]

    def insert_input(self, delivery_id: str, session_id: str, sequence: int, body: str, *,
                     now_ns: int) -> bool:
        return bool(self.connection.execute(
            'INSERT OR IGNORE INTO inputs(delivery_id,session_id,sequence,body,created_ns) '
            'VALUES (?,?,?,?,?)',
            (delivery_id, session_id, sequence, body, now_ns)).rowcount)

    def upsert_context(self, session_id: str, sentence_key: str, body: str,
                       generation: int) -> None:
        self.connection.execute(
            'INSERT INTO context(session_id,sentence_key,body,suppressed,generation) '
            'VALUES (?,?,?,0,?) ON CONFLICT(session_id,sentence_key) DO UPDATE SET '
            'body=excluded.body,suppressed=0,generation=excluded.generation',
            (session_id, sentence_key, body, generation))

    def context_rows(self, session_id: str, *, limit: int) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            'SELECT * FROM context WHERE session_id=? ORDER BY generation DESC LIMIT ?',
            (session_id, limit))]

    def context_count(self, session_id: str) -> int:
        return self.connection.execute(
            'SELECT count(*) FROM context WHERE session_id=?', (session_id,)).fetchone()[0]

    def context_row(self, session_id: str, sentence_key: str) -> dict | None:
        row = self.connection.execute(
            'SELECT body,suppressed FROM context WHERE session_id=? AND sentence_key=?',
            (session_id, sentence_key)).fetchone()
        return dict(row) if row else None

    def transcript_context(self, session_id: str) -> list[str]:
        return [row['body'] for row in self.connection.execute(
            'SELECT body FROM context WHERE session_id=? ORDER BY generation',
            (session_id,))]

    def transcript_replies(self, session_id: str) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            "SELECT content,created_ns FROM outbox WHERE session_id=? "
            "AND kind='reply' AND channel='local' ORDER BY created_ns", (session_id,))]

    def insert_material(self, session_id: str, body: str, *, now_ns: int) -> None:
        self.connection.execute(
            'INSERT INTO session_materials(session_id,body,loaded_ns) VALUES (?,?,?)',
            (session_id, body, now_ns))

    def material(self, session_id: str) -> str | None:
        row = self.connection.execute(
            'SELECT body FROM session_materials WHERE session_id=?', (session_id,)).fetchone()
        return row['body'] if row else None
class ClaimsRepository:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def active_for(self, user_open_id: str) -> dict | None:
        row = self.connection.execute(
            'SELECT * FROM session_claims WHERE user_open_id=? AND active=1',
            (user_open_id,)).fetchone()
        return dict(row) if row else None

    def activate(self, user_open_id: str, session_id: str, kind: str, *,
                 now_ns: int) -> None:
        self.connection.execute(
            '''INSERT INTO session_claims(user_open_id,session_id,kind,active,created_ns)
               VALUES (?,?,?,1,?)
               ON CONFLICT(user_open_id,session_id) DO UPDATE SET
                 active=1, released_ns=NULL''',
            (user_open_id, session_id, kind, now_ns))

    def release(self, user_open_id: str, session_id: str, *, now_ns: int) -> None:
        self.connection.execute(
            'UPDATE session_claims SET active=0,released_ns=? '
            'WHERE user_open_id=? AND session_id=? AND active=1',
            (now_ns, user_open_id, session_id))

    def release_session(self, session_id: str, *, now_ns: int) -> None:
        self.connection.execute(
            'UPDATE session_claims SET active=0,released_ns=? '
            'WHERE session_id=? AND active=1', (now_ns, session_id))

    def for_session(self, session_id: str) -> list[dict]:
        return [dict(row) for row in self.connection.execute(
            'SELECT * FROM session_claims WHERE session_id=? ORDER BY created_ns',
            (session_id,))]


class IdentityRepository:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def profile(self, open_id: str) -> dict | None:
        row = self.connection.execute(
            'SELECT user_id,name FROM users WHERE open_id=?', (open_id,)).fetchone()
        return dict(row) if row else None




class UnitOfWork:
    """One transaction shared by repositories; repositories never commit."""

    def __init__(self, connection: sqlite3.Connection, *, capacity_check: Callable[[], None],
                 fault: FaultHook | None = None, lock=None):
        self.connection = connection
        self.capacity_check = capacity_check
        self._lock = lock
        self._fault = fault or (lambda _stage: None)
        self.jobs = JobRepository(connection, self._fault)
        self.sessions = SessionRepository(connection, self._fault)
        self.outbox = ReplyOutboxRepository(connection, self._fault)
        self.subscriptions = SubscriptionRepository(connection, self._fault)
        self.idempotency = IdempotencyRepository(connection)
        self.control = ControlRepository(connection)
        self.ingest = IngestRepository(connection)
        self.claims = ClaimsRepository(connection)
        self.identity = IdentityRepository(connection)

    def __enter__(self):
        if self._lock is not None:
            self._lock.acquire()
        try:
            self.connection.execute('BEGIN IMMEDIATE')
        except BaseException:
            if self._lock is not None:
                self._lock.release()
            raise
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            if exc_type is not None:
                if self.connection.in_transaction:
                    self.connection.execute('ROLLBACK')
                return False
            try:
                self.capacity_check()
                self.connection.execute('COMMIT')
            except (Exception, KeyboardInterrupt):
                if self.connection.in_transaction:
                    self.connection.execute('ROLLBACK')
                raise
            return False
        finally:
            if self._lock is not None:
                self._lock.release()
