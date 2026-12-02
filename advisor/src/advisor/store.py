"""SessionStore: session lifecycle, ingest, jobs, outbox, subscriptions, leases.

Facade over persistence.py repositories; ports the legacy AdviserStore surface
used by the supervisor, with STATE_MACHINES.md semantics (no paused phase,
revoked terminal, draining/ended reject new subscriptions and late results).
"""
import functools
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from uuid import NAMESPACE_URL, uuid4, uuid5

from .errors import StateError, StorageError
from .control import SCHEMA as CONTROL_SCHEMA, emit, record_effect, session_event
from .models import (Caption, MaterialState, SourceState,
                     caption_from_json, caption_to_dict, digest, epoch_ns)
from .persistence import (DEFAULT_DRAIN_DEADLINE_S, SCHEMA, SCHEMA_VERSION,
                          SESSION_PHASES, SESSION_TRANSITIONS,
                          UnitOfWork, decode_mapping, encode, meeting_instance_key)
from .snapshot import SnapshotBuilder, is_reply_evidence_caption
from .decision import DecisionApplier
from .sqlite import SQLiteDatabase

SESSION_TABLES = {
    'sessions', 'inputs', 'context', 'jobs', 'outbox', 'session_materials',
    'sources', 'subscriptions', 'idempotency', 'gui_devices', 'users',
    'session_claims', 'supervisor_grants', 'app_config',
    'bot_operations', 'bot_notifications'}


def _tables(db) -> set[str]:
    return {row['name'] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def require_schema(connection) -> None:
    version = connection.execute('PRAGMA user_version').fetchone()[0]
    tables = _tables(connection) - {'sqlite_sequence'}  # appears lazily with AUTOINCREMENT
    if version != SCHEMA_VERSION or tables != SESSION_TABLES:
        raise StorageError('adviser database schema is unsupported; reinitialize')


def upgrade_schema(database: SQLiteDatabase) -> None:
    """In-place upgrades between SCHEMA_VERSIONs (idempotent per version).

    v3→v4: identity directory table ``users`` (CONTRACT_ADVISOR_API §9.1).
    v4→v5: state machine v2 (STATE_MACHINES §6) — phase rename + paused,
    meeting-instance uniqueness, session claims, supervisor grants,
    subscription approval deadline/closed_by.
    v8→v9: identity directory ``users.user_id`` (CONTRACT_AUTH v1.7 login
    names, supervisor grant §9.4 resolution).
    v9→v10: runtime config table ``app_config`` (CONTRACT_ADVISOR_API §9.5;
    key/value with audit columns; no row backfill — absent keys fall back to
    process defaults).
    v10→v11: ``jobs.timings`` (performance observation; NULL until a task
    reaches a terminal state on the model backend).
    v11→v12: instance/VC uniqueness becomes partial (non-ended only) so a
    meeting instance can be re-opened after its session ended.
    """
    version = database.connection.execute('PRAGMA user_version').fetchone()[0]
    if version == SCHEMA_VERSION:
        return
    if version == 3:
        with database.transaction():
            database.connection.execute(
                '''CREATE TABLE IF NOT EXISTS users (
                    open_id TEXT PRIMARY KEY, name TEXT, en_name TEXT, email TEXT,
                    checked_ns INTEGER NOT NULL DEFAULT 0)''')
            # seed from gui_devices so existing GUI users keep their display names
            database.connection.execute(
                '''INSERT OR IGNORE INTO users(open_id,name,email,checked_ns)
                   SELECT open_id, MAX(user_name), MAX(user_email), 0
                   FROM gui_devices GROUP BY open_id''')
            database.connection.execute('PRAGMA user_version=4')
        version = 4
    if version == 4:
        with database.transaction():
            db = database.connection
            db.execute('''CREATE TABLE IF NOT EXISTS session_claims (
                user_open_id TEXT NOT NULL, session_id TEXT NOT NULL,
                kind TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
                created_ns INTEGER NOT NULL, released_ns INTEGER,
                PRIMARY KEY (user_open_id, session_id))''')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS session_claims_active '
                       'ON session_claims(user_open_id) WHERE active=1')
            db.execute('''CREATE TABLE IF NOT EXISTS supervisor_grants (
                login_name TEXT PRIMARY KEY, open_id TEXT, enabled INTEGER NOT NULL DEFAULT 0,
                updated_ns INTEGER NOT NULL, updated_by TEXT NOT NULL DEFAULT 'admin')''')
            db.execute('ALTER TABLE subscriptions ADD COLUMN approval_deadline_at REAL')
            db.execute('ALTER TABLE subscriptions ADD COLUMN closed_by TEXT')
            db.execute('ALTER TABLE sessions ADD COLUMN meeting_instance_key TEXT')
            db.execute("ALTER TABLE sessions ADD COLUMN organizer_open_id "
                       "TEXT NOT NULL DEFAULT ''")
            db.execute('ALTER TABLE sessions ADD COLUMN last_audio_at REAL')
            db.execute('ALTER TABLE sessions ADD COLUMN drain_deadline_at REAL')
            db.execute('ALTER TABLE sessions ADD COLUMN owner_presence TEXT')
            db.execute('ALTER TABLE sessions ADD COLUMN observed_at REAL')
            db.execute("UPDATE sessions SET phase='running' WHERE phase='recording'")
            db.execute("UPDATE sessions SET organizer_open_id=owner_open_id "
                       "WHERE organizer_open_id=''")
            db.execute('UPDATE sessions SET last_audio_at=started_at '
                       'WHERE last_audio_at IS NULL')
            db.execute("UPDATE sessions SET meeting_instance_key="
                       "'legacy|'||meeting_no||'|'||event_calendar_id||'|'||event_id")
            # guarantee uniqueness of backfilled keys (duplicate historical
            # bindings get a rowid suffix; documented in STATE_MACHINES §6.2)
            duplicates = db.execute(
                'SELECT rowid, meeting_instance_key FROM sessions WHERE '
                'meeting_instance_key IN (SELECT meeting_instance_key FROM sessions '
                'GROUP BY meeting_instance_key HAVING count(*)>1)').fetchall()
            for row in duplicates:
                db.execute('UPDATE sessions SET meeting_instance_key=? '
                           "WHERE meeting_instance_key=? AND rowid!=?",
                           (f"{row['meeting_instance_key']}#{row['rowid']}",
                            row['meeting_instance_key'], row['rowid']))
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS sessions_instance '
                       'ON sessions(meeting_instance_key)')
            # controller claims: active only for non-ended legacy sessions
            db.execute('''INSERT OR IGNORE INTO session_claims(
                    user_open_id,session_id,kind,active,created_ns)
                SELECT owner_open_id, session_id, 'controller',
                       CASE WHEN phase='ended' THEN 0 ELSE 1 END, created_ns
                FROM sessions''')
            # subscriber claims: approved subscriptions on non-ended sessions
            db.execute('''INSERT OR IGNORE INTO session_claims(
                    user_open_id,session_id,kind,active,created_ns)
                SELECT s.subscriber_open_id, s.session_id, 'subscriber', 1, s.created_ns
                FROM subscriptions s JOIN sessions e ON e.session_id=s.session_id
                WHERE s.state='approved' AND e.phase!='ended' ''')
            db.execute('PRAGMA user_version=5')
        version = 5
    if version == 5:
        with database.transaction():
            db = database.connection
            # Early v5 databases may predate SM-06's observation columns.
            columns = {row['name'] for row in db.execute('PRAGMA table_info(sessions)')}
            for name, kind in (('owner_presence', 'TEXT'), ('observed_at', 'REAL'),
                               ('vc_meeting_id', 'TEXT')):
                if name not in columns:
                    db.execute(f'ALTER TABLE sessions ADD COLUMN {name} {kind}')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS sessions_vc_meeting '
                       'ON sessions(vc_meeting_id) WHERE vc_meeting_id IS NOT NULL')
            db.execute('PRAGMA user_version=6')
        version = 6
    if version == 6:
        with database.transaction():
            db = database.connection
            db.execute('CREATE INDEX IF NOT EXISTS subscriptions_deadline '
                       'ON subscriptions(state,approval_deadline_at)')
            db.execute("UPDATE subscriptions SET approval_deadline_at="
                       "created_ns/1000000000.0+1800 WHERE state='requested' "
                       'AND approval_deadline_at IS NULL')
            # Old versions allowed duplicate requested rows and didn't claim
            # the subscriber's slot. Retain only the latest viable request;
            # close older/conflicting rows rather than silently double-owning.
            pending = db.execute(
                "SELECT s.request_no,s.session_id,s.subscriber_open_id,s.created_ns,"
                "e.phase FROM subscriptions s JOIN sessions e ON e.session_id=s.session_id "
                "WHERE s.state='requested' ORDER BY s.request_no DESC").fetchall()
            claimed = set()
            for row in pending:
                user = row['subscriber_open_id']
                existing = db.execute(
                    'SELECT session_id,kind FROM session_claims '
                    'WHERE user_open_id=? AND active=1', (user,)).fetchone()
                if (row['phase'] == 'ended' or user in claimed or
                        (existing and (existing['session_id'] != row['session_id']
                                       or existing['kind'] != 'subscriber'))):
                    db.execute("UPDATE subscriptions SET state='expired',closed_by='system',"
                               "decided_ns=created_ns WHERE request_no=?", (row['request_no'],))
                    continue
                claimed.add(user)
                db.execute(
                    "INSERT INTO session_claims(user_open_id,session_id,kind,active,created_ns) "
                    "VALUES (?,?,'subscriber',1,?) ON CONFLICT(user_open_id,session_id) "
                    "DO UPDATE SET active=1,released_ns=NULL",
                    (user, row['session_id'], row['created_ns']))
            db.execute('PRAGMA user_version=7')
        version = 7
    if version == 7:
        with database.transaction():
            db = database.connection
            columns = {row['name'] for row in db.execute('PRAGMA table_info(sessions)')}
            outbox_columns = {row['name'] for row in db.execute('PRAGMA table_info(outbox)')}
            if 'drain_diagnostics' not in columns:
                db.execute('ALTER TABLE sessions ADD COLUMN drain_diagnostics TEXT')
            if 'delivery_deadline_at' not in outbox_columns:
                db.execute('ALTER TABLE outbox ADD COLUMN delivery_deadline_at REAL')
            db.execute('UPDATE outbox SET delivery_deadline_at=created_ns/1000000000.0+3600 '
                       "WHERE channel='im' AND state IN ('pending','sending') "
                       'AND delivery_deadline_at IS NULL')
            db.execute('PRAGMA user_version=8')
        version = 8
    if version == 8:
        with database.transaction():
            db = database.connection
            columns = {row['name'] for row in db.execute('PRAGMA table_info(users)')}
            if 'user_id' not in columns:
                db.execute('ALTER TABLE users ADD COLUMN user_id TEXT')
            db.execute('PRAGMA user_version=9')
        version = 9
    if version == 9:
        with database.transaction():
            database.connection.execute(
                '''CREATE TABLE IF NOT EXISTS app_config (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL,
                    updated_ns INTEGER NOT NULL, updated_by TEXT NOT NULL DEFAULT 'admin')''')
            database.connection.execute('PRAGMA user_version=10')
        version = 10
    if version == 10:
        with database.transaction():
            columns = {row['name']
                       for row in database.connection.execute('PRAGMA table_info(jobs)')}
            if 'timings' not in columns:
                database.connection.execute('ALTER TABLE jobs ADD COLUMN timings TEXT')
            database.connection.execute('PRAGMA user_version=11')
        version = 11
    if version == 11:
        with database.transaction():
            db = database.connection
            db.execute('DROP INDEX IF EXISTS sessions_instance')
            db.execute(
                "CREATE UNIQUE INDEX sessions_instance ON sessions(meeting_instance_key) "
                "WHERE phase IN ('running','paused','draining')")
            db.execute('DROP INDEX IF EXISTS sessions_vc_meeting')
            db.execute(
                'CREATE UNIQUE INDEX sessions_vc_meeting ON sessions(vc_meeting_id) '
                "WHERE vc_meeting_id IS NOT NULL AND phase IN ('running','paused','draining')")
            db.execute('PRAGMA user_version=12')
        version = 12
    if version == 12:
        with database.transaction():
            for statement in CONTROL_SCHEMA:
                database.connection.execute(statement.replace('CREATE TABLE ', 'CREATE TABLE IF NOT EXISTS ').replace('CREATE INDEX ', 'CREATE INDEX IF NOT EXISTS '))
            database.connection.execute('PRAGMA user_version=13')
        version = 13
    if version == 13:
        with database.transaction():
            db = database.connection
            for row in db.execute("SELECT o.*,s.title,s.meeting_no FROM outbox o JOIN sessions s "
                                  "ON s.session_id=o.session_id WHERE o.kind='subscription_notice'").fetchall():
                state = 'uncertain' if row['state']=='sending' else row['state']
                db.execute("INSERT OR IGNORE INTO bot_notifications"
                    "(uuid,event_id,recipient,session_id,kind,payload,state,created_at) VALUES (?,?,?,?,?,?,?,?)",
                    (row['uuid'],row['uuid'],row['recipient_id'],row['session_id'],
                     'subscription.legacy',encode({'text':row['content'],'title':row['title'],
                                                  'meeting_no':row['meeting_no']}),state,row['created_ns']/1e9))
                db.execute("UPDATE outbox SET state='cancelled' WHERE uuid=? AND state IN ('pending','sending')",
                           (row['uuid'],))
            db.execute('PRAGMA user_version=14')
    # fresh (0/empty) and unknown versions are judged by require_schema


def initialize_schema(database: SQLiteDatabase) -> None:
    with database.transaction():
        db = database.connection
        if db.execute('PRAGMA user_version').fetchone()[0] or _tables(db) - {'sqlite_sequence'}:
            require_schema(db)
            return
        for statement in SCHEMA:
            db.execute(statement)
        db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
        require_schema(db)


def _locked(method):
    """Serialize store access across threads (ingest loop, supervisor, API)."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class SessionStore:
    def __init__(self, path: Path, *, max_database_bytes=150_000_000,
                 max_payload_bytes=100_000_000):
        self.path = Path(path)
        self.max_payload_bytes = max_payload_bytes
        self._lock = threading.RLock()
        database = SQLiteDatabase.open_current(self.path, max_database_bytes=max_database_bytes)
        self._db = database.connection
        try:
            upgrade_schema(database)
            require_schema(self._db)
        except BaseException:
            self._db.close()
            raise

    @classmethod
    def initialize(cls, path: Path, *, max_database_bytes=150_000_000) -> None:
        database = SQLiteDatabase.initialize(path, max_database_bytes=max_database_bytes)
        try:
            initialize_schema(database)
        finally:
            database.close()

    def close(self):
        self._db.close()

    def _check_capacity(self):
        if self.payload_bytes() > self.max_payload_bytes:
            raise StorageError('adviser content capacity exceeded')

    @_locked
    def payload_bytes(self):
        return sum(self._db.execute(
            f'SELECT COALESCE(SUM(length(CAST({column} AS BLOB))),0) FROM {table}').fetchone()[0]
            for table, column in (('inputs', 'body'), ('context', 'body'),
                                  ('jobs', 'snapshot'), ('jobs', 'result'),
                                  ('outbox', 'content'), ('outbox', 'evidence'),
                                  ('session_materials', 'body')))

    def unit_of_work(self, *, fault=None) -> UnitOfWork:
        return UnitOfWork(self._db, capacity_check=self._check_capacity, fault=fault,
                          lock=self._lock)

    # -- idempotency ------------------------------------------------------

    @_locked
    def idempotent_response(self, key):
        """Previously stored response for an idempotency key, or None."""
        row = self._db.execute(
            'SELECT response FROM idempotency WHERE key=?', (key,)).fetchone()
        return json.loads(row['response']) if row is not None else None

    def save_idempotent_response(self, key, response, *, now):
        with self.unit_of_work() as tx:
            tx.connection.execute(
                'INSERT OR IGNORE INTO idempotency(key,response,created_ns) VALUES (?,?,?)',
                (key, json.dumps(response, ensure_ascii=False), int(now * 1e9)))

    # -- bot operations (Bot control plane durability) ---------------------

    @_locked
    def bot_operation(self, operation_id):
        row = self._db.execute(
            'SELECT * FROM bot_operations WHERE operation_id=?', (operation_id,)).fetchone()
        return dict(row) if row is not None else None

    @_locked
    def pending_bot_operations(self, limit=10):
        return [dict(r) for r in self._db.execute(
            "SELECT * FROM bot_operations b WHERE state='pending' AND NOT EXISTS ("
            "SELECT 1 FROM bot_operations p WHERE p.actor=b.actor AND p.state='pending' "
            "AND p.rowid<b.rowid) ORDER BY created_at,rowid LIMIT ?", (limit,))]

    # -- sessions ---------------------------------------------------------

    def create_session(self, *, owner_open_id, meeting_no, title, event_calendar_id,
                       event_id, description='', documents=None, material_state=None,
                       idle_timeout_s=900, now=None, instance_key=None,
                       organizer_open_id=None, vc_meeting_id=None, operation_id=None):
        """STATE_MACHINES v2 S1: non-ended-instance creation with claim checks.

        Returns ``(session, existing)``. Raises StateError('session_claimed' |
        'instance_draining' | 'claim_conflict') per the frozen precedence:
        event-binding match among running/paused sessions first (reschedules
        keep one instance), then the active instance key, then the single-claim
        rule. Ended sessions history never blocks a fresh session (v12).
        """
        moment = time.time() if now is None else now
        organizer = organizer_open_id or owner_open_id
        key = instance_key or meeting_instance_key(
            meeting_no, event_calendar_id, event_id, 0)
        session_id = 's-' + uuid4().hex
        stream_token = 'st-' + secrets.token_urlsafe(32)
        description = description or ''
        documents = list(documents or [])
        has_content = bool(description) or bool(documents)
        state = (material_state if has_content and material_state
                 else MaterialState.READY.value if has_content
                 else MaterialState.DISABLED.value)
        material = {'state': state,
                    'context_version': self._material_version(description, documents)
                    if has_content else None,
                    'description': description, 'documents': documents}
        with self.unit_of_work() as tx:
            binding_match = tx.connection.execute(
                "SELECT * FROM sessions WHERE meeting_no=? AND event_calendar_id=? "
                "AND event_id=? AND phase IN ('running','paused') "
                'ORDER BY started_at DESC LIMIT 1',
                (meeting_no, event_calendar_id, event_id)).fetchone()
            if binding_match is not None:
                if binding_match['owner_open_id'] != owner_open_id:
                    raise StateError('session_claimed')
                value = dict(binding_match)
                value.pop('stream_token', None)
                record_effect(tx, operation_id, {'session_id':value['session_id']})
                return value, True
            instance_match = tx.connection.execute(
                "SELECT * FROM sessions WHERE meeting_instance_key=? "
                "AND phase IN ('running','paused','draining') "
                'ORDER BY started_at DESC LIMIT 1',
                (key,)).fetchone()
            if instance_match is not None:
                if instance_match['phase'] == 'draining':
                    raise StateError('instance_draining')
                if instance_match['owner_open_id'] != owner_open_id:
                    raise StateError('session_claimed')
                value = dict(instance_match)
                value.pop('stream_token', None)
                record_effect(tx, operation_id, {'session_id':value['session_id']})
                return value, True
            if vc_meeting_id is not None:
                vc_match = tx.connection.execute(
                    "SELECT * FROM sessions WHERE vc_meeting_id=? "
                    "AND phase IN ('running','paused','draining') "
                    'ORDER BY started_at DESC LIMIT 1',
                    (vc_meeting_id,)).fetchone()
                if vc_match is not None:
                    if vc_match['phase'] == 'draining':
                        raise StateError('instance_draining')
                    if vc_match['owner_open_id'] != owner_open_id:
                        raise StateError('session_claimed')
                    value = dict(vc_match)
                    value.pop('stream_token', None)
                    record_effect(tx, operation_id, {'session_id':value['session_id']})
                    return value, True
            active_claim = tx.connection.execute(
                'SELECT session_id FROM session_claims WHERE user_open_id=? AND active=1',
                (owner_open_id,)).fetchone()
            if active_claim is not None:
                raise StateError('claim_conflict')
            try:
                tx.connection.execute(
                    '''INSERT INTO sessions(
                           session_id,owner_open_id,meeting_no,title,
                           event_calendar_id,event_id,meeting_instance_key,phase,
                           stream_token,organizer_open_id,material_version,
                           material_state,created_ns,started_at,last_audio_at,
                           idle_timeout_s,vc_meeting_id)
                       VALUES (?,?,?,?,?,?,?,'running',?,?,?,?,?,?,?,?,?)''',
                    (session_id, owner_open_id, meeting_no, title[:200],
                     event_calendar_id, event_id, key, stream_token, organizer,
                     material['context_version'], material['state'],
                     int(moment * 1_000_000_000), moment, moment, idle_timeout_s,
                     vc_meeting_id))
            except sqlite3.IntegrityError:
                raise StateError('session_claimed') from None
            tx.connection.execute(
                "INSERT INTO session_claims(user_open_id,session_id,kind,active,created_ns) "
                "VALUES (?,?,'controller',1,?)",
                (owner_open_id, session_id, int(moment * 1_000_000_000)))
            tx.connection.execute(
                'INSERT INTO session_materials(session_id,body,loaded_ns) VALUES (?,?,?)',
                (session_id, encode(material), int(moment * 1_000_000_000)))
            record_effect(tx, operation_id, {'session_id': session_id})
        return self.session(session_id), False

    @_locked
    def session(self, session_id):
        row = self._db.execute('SELECT * FROM sessions WHERE session_id=?', (session_id,)).fetchone()
        if row is None:
            return None
        value = dict(row)
        value.pop('stream_token', None)  # token never leaves the store by accident
        return value

    def require_session(self, session_id):
        value = self.session(session_id)
        if value is None:
            raise StorageError('unknown adviser session')
        return value

    @_locked
    def session_token(self, session_id):
        row = self._db.execute(
            'SELECT stream_token,phase FROM sessions WHERE session_id=?', (session_id,)).fetchone()
        return dict(row) if row else None

    @_locked
    def list_sessions(self, owner_open_id=None):
        query = ("SELECT * FROM sessions WHERE phase IN ('running','paused','draining')"
                 " ORDER BY started_at DESC")
        params = ()
        if owner_open_id is not None:
            query = query.replace('WHERE phase', 'WHERE owner_open_id=? AND phase')
            params = (owner_open_id,)
        return [dict(row) for row in self._db.execute(query, params)]

    @_locked
    def claimed_session_title(self, open_id):
        row = self._db.execute(
            'SELECT s.title FROM session_claims c JOIN sessions s ON s.session_id=c.session_id '
            'WHERE c.user_open_id=? AND c.active=1 LIMIT 1', (open_id,)).fetchone()
        return row['title'] if row else None

    @_locked
    def list_sessions_all(self, limit=500):
        """Admin face (CONTRACT_ADVISOR_API §9): every owner, every phase."""
        rows = self._db.execute(
            'SELECT * FROM sessions ORDER BY started_at DESC LIMIT ?', (limit,))
        return [dict(row) for row in rows]

    @_locked
    def find_active_session(self, owner_open_id, meeting_no, *,
                            phases=('running', 'paused')):
        """Reuse shortcut: the owner's newest non-ended session for a meeting."""
        placeholders = ','.join('?' * len(phases))
        row = self._db.execute(
            f'SELECT * FROM sessions WHERE owner_open_id=? AND meeting_no=? '
            f"AND phase IN ({placeholders}) ORDER BY started_at DESC LIMIT 1",
            (owner_open_id, meeting_no, *phases)).fetchone()
        if row is None:
            return None
        value = dict(row)
        value.pop('stream_token', None)
        return value

    @_locked
    def recoverable_sessions(self):
        """Restart recovery: sessions whose supervisor loop must be resumed."""
        return [dict(row) for row in self._db.execute(
            "SELECT session_id,phase FROM sessions "
            "WHERE phase IN ('running','paused','draining')")]

    # -- identity directory (CONTRACT_ADVISOR_API §9.1) ----------------------

    @_locked
    def upsert_user(self, open_id, *, name=None, en_name=None, email=None,
                    user_id=None, now=None):
        """Latest-wins profile upsert; NULL fields keep their existing values."""
        moment = time.time() if now is None else now
        self._db.execute(
            '''INSERT INTO users(open_id,name,en_name,email,user_id,checked_ns)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(open_id) DO UPDATE SET
                 name=COALESCE(excluded.name,users.name),
                 en_name=COALESCE(excluded.en_name,users.en_name),
                 email=COALESCE(excluded.email,users.email),
                 user_id=COALESCE(excluded.user_id,users.user_id),
                 checked_ns=excluded.checked_ns''',
            (open_id, name, en_name, email, user_id, int(moment * 1_000_000_000)))

    @_locked
    def users_missing_user_id(self, limit=50):
        """Directory rows captured before CONTRACT_AUTH v1.7 (login names)."""
        rows = self._db.execute(
            'SELECT open_id FROM users WHERE user_id IS NULL LIMIT ?', (limit,))
        return [row['open_id'] for row in rows]

    @_locked
    def users_map(self, open_ids):
        ids = tuple(open_ids)
        if not ids:
            return {}
        rows = self._db.execute(
            f"SELECT * FROM users WHERE open_id IN ({','.join('?' * len(ids))})", ids)
        return {row['open_id']: dict(row) for row in rows}

    @_locked
    def find_user_by_login(self, login_name, email_domain):
        """Resolve a login to a unique open_id (Feishu user_id, then email).

        Returns None when the directory cannot resolve it uniquely.
        """
        rows = self._db.execute(
            'SELECT open_id FROM users WHERE user_id IS NOT NULL '
            'AND lower(user_id)=lower(?)', (login_name,)).fetchall()
        if len(rows) == 1:
            return rows[0]['open_id']
        if len(rows) > 1:  # ambiguous login names never resolve
            return None
        email = login_name if '@' in login_name else f'{login_name}@{email_domain}'
        rows = self._db.execute(
            'SELECT open_id FROM users WHERE lower(email)=lower(?)', (email,)).fetchall()
        if len(rows) == 1:
            return rows[0]['open_id']
        return None

    @_locked
    def all_subscriptions(self, limit=2000):
        """Admin face: every subscription row, newest request_no first."""
        rows = self._db.execute(
            'SELECT request_no,session_id,subscriber_open_id,state FROM subscriptions '
            'ORDER BY request_no DESC LIMIT ?', (limit,))
        return [dict(row) for row in rows]

    def set_phase(self, session_id, phase, *, now=None, drain_deadline_at=...,
                  reason='manual'):
        if phase not in SESSION_PHASES:
            raise StorageError('invalid session phase')
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            row = tx.connection.execute(
                'SELECT phase FROM sessions WHERE session_id=?', (session_id,)).fetchone()
            if row is None:
                raise StorageError('unknown adviser session')
            if (row['phase'], phase) not in SESSION_TRANSITIONS:
                raise StateError(f'illegal session phase transition {row["phase"]} -> {phase}')
            deadline = None
            if phase == 'draining':
                if drain_deadline_at is ...:
                    deadline = moment + DEFAULT_DRAIN_DEADLINE_S
                else:
                    deadline = drain_deadline_at
            tx.connection.execute(
                'UPDATE sessions SET phase=?,ended_ns=?,drain_deadline_at='
                'COALESCE(?,drain_deadline_at) WHERE session_id=?',
                (phase, int(moment * 1_000_000_000) if phase == 'ended' else None,
                 deadline, session_id))
            session_event(tx, session_id, phase, reason=reason, now=moment)
            if phase == 'ended':
                for request in tx.connection.execute(
                    "SELECT * FROM subscriptions WHERE session_id=? AND state='requested'",
                    (session_id,)).fetchall():
                    self._subscription_notice(tx, request, tx.sessions.require(session_id), 'expired', moment)
                tx.connection.execute(
                    "UPDATE subscriptions SET state='expired',closed_by='system',decided_ns=? "
                    "WHERE session_id=? AND state='requested'",
                    (int(moment * 1_000_000_000), session_id))
                tx.connection.execute(
                    'UPDATE session_claims SET active=0,released_ns=? '
                    'WHERE session_id=? AND active=1',
                    (int(moment * 1_000_000_000), session_id))
        return self.session(session_id)

    def ensure_drain_deadline(self, session_id, *, now, duration_s):
        """Assign a deadline only once (also for pre-v8 draining rows)."""
        with self.unit_of_work() as tx:
            tx.connection.execute(
                "UPDATE sessions SET drain_deadline_at=? WHERE session_id=? "
                "AND phase='draining' AND drain_deadline_at IS NULL",
                (now + duration_s, session_id))
            row = tx.sessions.require(session_id)
        return row['drain_deadline_at']

    def force_end(self, session_id, *, now, reason='drain_deadline'):
        """S6: bounded, atomic terminalization with explicit diagnostic counts."""
        with self.unit_of_work() as tx:
            session = tx.sessions.require(session_id)
            if session['phase'] == 'ended':
                return decode_mapping(session['drain_diagnostics']) if session['drain_diagnostics'] else {}
            if session['phase'] != 'draining':
                raise StateError('invalid_state')
            count = lambda table, predicate: tx.connection.execute(
                f'SELECT count(*) FROM {table} WHERE session_id=? AND {predicate}',
                (session_id,)).fetchone()[0]
            diagnostic = {'reason': reason, 'forced_at': now,
                          'lost_sources': count('sources', "state='live'"),
                          'abandoned_jobs': count('jobs', "state IN ('pending','running')"),
                          'cancelled_im': count('outbox', "state='pending' AND channel='im'"),
                          'uncertain_im': count('outbox', "state='sending' AND channel='im'")}
            tx.connection.execute("UPDATE sources SET state='lost' WHERE session_id=? "
                                  "AND state='live'", (session_id,))
            tx.connection.execute("UPDATE jobs SET state='abandoned' WHERE session_id=? "
                                  "AND state IN ('pending','running')", (session_id,))
            tx.connection.execute(
                "UPDATE outbox SET state='cancelled',error='drain_deadline' "
                "WHERE session_id=? AND kind='reply' AND state='pending'", (session_id,))
            tx.connection.execute(
                "UPDATE outbox SET state='uncertain',error='drain_deadline_inflight' "
                "WHERE session_id=? AND kind='reply' AND state='sending'", (session_id,))
            for request in tx.connection.execute(
                "SELECT * FROM subscriptions WHERE session_id=? AND state='requested'",
                (session_id,)).fetchall():
                self._subscription_notice(tx, request, tx.sessions.require(session_id), 'expired', now)
            ns = int(now * 1_000_000_000)
            tx.connection.execute(
                "UPDATE subscriptions SET state='expired',closed_by='system',decided_ns=? "
                "WHERE session_id=? AND state='requested'", (ns, session_id))
            tx.connection.execute(
                'UPDATE session_claims SET active=0,released_ns=? '
                'WHERE session_id=? AND active=1', (ns, session_id))
            tx.connection.execute(
                "UPDATE sessions SET phase='ended',ended_ns=?,drain_diagnostics=? "
                'WHERE session_id=?', (ns, encode(diagnostic), session_id))
            session_event(tx, session_id, 'ended', reason=reason, now=now)
        return diagnostic

    # -- session observation input (STATE_MACHINES v2 §4; stub until SM-08) --

    def apply_observation(self, session_id, *, owner_presence=None, meeting_status=None,
                          observed_at=None, now=None, max_age_s=60.0):
        """Apply one presence/meeting snapshot; the only paused/ended driver.

        Rules (frozen): S2 needs the confirmed present→left turn (creation
        time absence/unknown never pauses); S3 needs present while paused;
        meeting ended drains; unknown/stale snapshots never migrate.
        Pausing discards in-flight work immediately (jobs abandoned, unsent
        pending IM cancelled) in the same transaction.
        """
        moment = time.time() if now is None else now
        snap_at = observed_at if observed_at is not None else moment
        ns = int(moment * 1_000_000_000)
        with self.unit_of_work() as tx:
            session = tx.sessions.require(session_id)
            phase = session['phase']
            if phase == 'ended':
                return {'session_id': session_id, 'phase': 'ended', 'applied': False,
                        'reason': 'ended'}
            if session['observed_at'] is not None and snap_at <= session['observed_at']:
                return {'session_id': session_id, 'phase': phase, 'applied': False,
                        'reason': 'stale'}
            if moment - snap_at > max_age_s:
                return {'session_id': session_id, 'phase': phase, 'applied': False,
                        'reason': 'stale'}
            prev = session['owner_presence']
            confirmed = owner_presence if owner_presence in ('present', 'left') else prev
            target = None
            if meeting_status == 'ended' and phase in ('running', 'paused'):
                target = 'draining'
            elif phase == 'running' and owner_presence == 'left' and prev == 'present':
                target = 'paused'
            elif phase == 'paused' and owner_presence == 'present':
                target = 'running'
            if target is None:
                tx.connection.execute(
                    'UPDATE sessions SET owner_presence=?,observed_at=? WHERE session_id=?',
                    (confirmed, snap_at, session_id))
                return {'session_id': session_id, 'phase': phase, 'applied': True}
            assert (phase, target) in SESSION_TRANSITIONS
            deadline = moment + DEFAULT_DRAIN_DEADLINE_S if target == 'draining' else None
            tx.connection.execute(
                'UPDATE sessions SET phase=?,owner_presence=?,observed_at=?,'
                'drain_deadline_at=CASE WHEN ? IS NULL THEN drain_deadline_at ELSE ? END '
                'WHERE session_id=?',
                (target, confirmed, snap_at, deadline, deadline, session_id))
            session_event(tx, session_id, target,
                          reason='meeting_ended' if target == 'draining' else 'owner_presence',
                          now=moment)
            if target == 'paused':
                # 已定「立即作废」：在途任务作废、未发送回答取消（同事务）
                tx.connection.execute(
                    "UPDATE jobs SET state='abandoned' WHERE session_id=? "
                    "AND state IN ('pending','running')", (session_id,))
                tx.outbox.cancel_pending(session_id)
            if target == 'ended':
                tx.connection.execute(
                    'UPDATE session_claims SET active=0,released_ns=? '
                    'WHERE session_id=? AND active=1', (ns, session_id))
        return {'session_id': session_id, 'phase': target, 'applied': True}

    def bind_vc_meeting(self, session_id, meeting_id):
        """Bind a VC ID only when exactly one active occurrence owns the number."""
        with self.unit_of_work() as tx:
            session = tx.sessions.require(session_id)
            if session['phase'] not in ('running', 'paused'):
                return False
            if session['vc_meeting_id'] is not None:
                return session['vc_meeting_id'] == meeting_id
            others = tx.connection.execute(
                "SELECT 1 FROM sessions WHERE meeting_no=? AND session_id!=? "
                "AND phase IN ('running','paused') LIMIT 1",
                (session['meeting_no'], session_id)).fetchone()
            if others:
                return False
            try:
                tx.connection.execute(
                    'UPDATE sessions SET vc_meeting_id=? WHERE session_id=? '
                    'AND vc_meeting_id IS NULL', (meeting_id, session_id))
            except sqlite3.IntegrityError:
                return False
        return True

    @_locked
    def active_sessions_by_meeting_no(self, meeting_no):
        """S3 目标解析：同号全部 running/paused 会话（>1 个时上层报 meeting_ambiguous）。"""
        rows = self._db.execute(
            "SELECT * FROM sessions WHERE meeting_no=? AND phase IN ('running','paused') "
            'ORDER BY started_at DESC', (meeting_no,)).fetchall()
        return [dict(row) for row in rows]

    # -- session claims (STATE_MACHINES v2 §0) ------------------------------

    @_locked
    def active_claim(self, user_open_id):
        row = self._db.execute(
            'SELECT * FROM session_claims WHERE user_open_id=? AND active=1',
            (user_open_id,)).fetchone()
        return dict(row) if row else None

    @_locked
    def claims_for_session(self, session_id):
        return [dict(row) for row in self._db.execute(
            'SELECT * FROM session_claims WHERE session_id=? ORDER BY created_ns',
            (session_id,))]

    def release_claim(self, user_open_id, session_id, *, now=None):
        """Free one claim row (subscription closure path); idempotent."""
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            tx.connection.execute(
                'UPDATE session_claims SET active=0,released_ns=? '
                'WHERE user_open_id=? AND session_id=? AND active=1',
                (int(moment * 1_000_000_000), user_open_id, session_id))

    # -- supervisor grants (CONTRACT_ADVISOR_API §9.3/§9.4) ------------------

    @_locked
    def supervisor_grants(self):
        return [dict(row) for row in self._db.execute(
            'SELECT * FROM supervisor_grants ORDER BY login_name')]

    @_locked
    def enabled_supervisor_open_ids(self):
        return {row['open_id'] for row in self._db.execute(
            'SELECT open_id FROM supervisor_grants WHERE enabled=1 AND open_id IS NOT NULL')}

    def put_supervisor_grant(self, login_name, *, open_id, enabled, updated_by='admin',
                             now=None):
        if not isinstance(login_name, str) or not login_name:
            raise StorageError('invalid login_name')
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            tx.connection.execute(
                '''INSERT INTO supervisor_grants(login_name,open_id,enabled,updated_ns,updated_by)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(login_name) DO UPDATE SET
                     open_id=excluded.open_id, enabled=excluded.enabled,
                     updated_ns=excluded.updated_ns, updated_by=excluded.updated_by''',
                (login_name, open_id, 1 if enabled else 0,
                 int(moment * 1_000_000_000), updated_by))
            row = tx.connection.execute(
                'SELECT * FROM supervisor_grants WHERE login_name=?',
                (login_name,)).fetchone()
        return dict(row)

    # -- runtime config (CONTRACT_ADVISOR_API §9.5) ---------------------------

    @_locked
    def app_config_row(self, key):
        row = self._db.execute('SELECT * FROM app_config WHERE key=?', (key,)).fetchone()
        return dict(row) if row else None

    @_locked
    def app_config_value(self, key):
        """JSON-decoded stored value, or None when the key was never set
        (callers fall back to process defaults from AdviserSettings)."""
        row = self.app_config_row(key)
        if row is None:
            return None
        try:
            return json.loads(row['value'])
        except ValueError:
            raise StorageError('invalid stored config') from None

    def put_app_config(self, key, value, *, updated_by='admin', now=None):
        if not isinstance(key, str) or not key:
            raise StorageError('invalid config key')
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            tx.connection.execute(
                '''INSERT INTO app_config(key,value,updated_ns,updated_by)
                   VALUES (?,?,?,?)
                   ON CONFLICT(key) DO UPDATE SET
                     value=excluded.value, updated_ns=excluded.updated_ns,
                     updated_by=excluded.updated_by''',
                (key, encode(value), int(moment * 1_000_000_000), updated_by))
        return self.app_config_row(key)

    # -- gui devices (CONTRACT_ADVISOR_API §8) --------------------------------

    @staticmethod
    def _device_sha256(token):
        return hashlib.sha256(token.encode('utf-8')).hexdigest()

    @_locked
    def register_device(self, token, open_id, *, name=None, email=None, now=None):
        """Store a device credential by hash only (plaintext never persisted)."""
        moment = time.time() if now is None else now
        ns = int(moment * 1_000_000_000)
        with self.unit_of_work() as tx:
            tx.connection.execute(
                'INSERT OR REPLACE INTO gui_devices(token_sha256,open_id,user_name,'
                'user_email,created_ns,last_seen_ns) VALUES (?,?,?,?,?,?)',
                (self._device_sha256(token), open_id, name, email, ns, ns))

    @_locked
    def device(self, token, *, now=None):
        """Resolve a device token to its row (or None); refreshes last_seen."""
        if not isinstance(token, str) or not token:
            return None
        row = self._db.execute('SELECT * FROM gui_devices WHERE token_sha256=?',
                              (self._device_sha256(token),)).fetchone()
        if row is None:
            return None
        moment = time.time() if now is None else now
        self._db.execute('UPDATE gui_devices SET last_seen_ns=? WHERE token_sha256=?',
                        (int(moment * 1_000_000_000), self._device_sha256(token)))
        return dict(row)

    @_locked
    def drop_device(self, token):
        if not isinstance(token, str) or not token:
            return
        with self.unit_of_work() as tx:
            tx.connection.execute('DELETE FROM gui_devices WHERE token_sha256=?',
                                  (self._device_sha256(token),))

    # -- leases (DB 内租约，替代旧 FileLock) --------------------------------

    def acquire_lease(self, session_id, owner, *, ttl_s=30, now=None):
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            changed = tx.connection.execute(
                '''UPDATE sessions SET lease_owner=?,lease_expires_at=?
                   WHERE session_id=? AND (lease_owner IS NULL OR lease_expires_at<? OR lease_owner=?)''',
                (owner, moment + ttl_s, session_id, moment, owner)).rowcount
            if changed != 1:
                row = tx.connection.execute(
                    'SELECT lease_owner FROM sessions WHERE session_id=?', (session_id,)).fetchone()
                if row is None:
                    raise StorageError('unknown adviser session')
                return False  # 同会话第二消费者被拒
        return True

    def clear_leases(self):
        """Startup-only: single-host v1 assumes prior holders are gone."""
        with self.unit_of_work() as tx:
            tx.connection.execute(
                'UPDATE sessions SET lease_owner=NULL, lease_expires_at=NULL '
                'WHERE lease_owner IS NOT NULL')

    def release_lease(self, session_id, owner):
        with self.unit_of_work() as tx:
            tx.connection.execute(
                'UPDATE sessions SET lease_owner=NULL,lease_expires_at=NULL '
                'WHERE session_id=? AND lease_owner=?', (session_id, owner))

    # -- sources (ingest 侧维护) -------------------------------------------

    def ensure_source(self, session_id, source, *, now=None):
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            tx.connection.execute(
                'INSERT OR IGNORE INTO sources(session_id,source,last_seen_ns) VALUES (?,?,?)',
                (session_id, source, int(moment * 1_000_000_000)))

    @_locked
    def live_sources(self, session_id):
        return [row['source'] for row in self._db.execute(
            "SELECT source FROM sources WHERE session_id=? AND state='live'",
            (session_id,))]

    @_locked
    def source_row(self, session_id, source):
        row = self._db.execute(
            'SELECT * FROM sources WHERE session_id=? AND source=?', (session_id, source)).fetchone()
        return dict(row) if row else None

    def source_ack(self, session_id, source, sequence, *, now=None):
        """Advance the durable cursor; control messages do not refresh audio idle."""
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            row = tx.connection.execute(
                'SELECT acked_sequence FROM sources WHERE session_id=? AND source=?',
                (session_id, source)).fetchone()
            if row is None:
                raise StorageError('unknown source')
            if sequence <= row['acked_sequence']:
                return False
            tx.connection.execute(
                'UPDATE sources SET acked_sequence=?,last_seen_ns=? WHERE session_id=? AND source=?',
                (sequence, int(moment * 1_000_000_000), session_id, source))
        return True

    def record_audio_at(self, session_id, *, now=None):
        """Only an accepted binary audio frame may advance session idle time."""
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            session = tx.sessions.require(session_id)
            if session['phase'] != 'running':
                raise StateError('session_not_recording')
            tx.connection.execute(
                'UPDATE sessions SET last_audio_at=MAX(COALESCE(last_audio_at,0),?) '
                'WHERE session_id=?', (moment, session_id))

    def mark_source_drained(self, session_id, source, last_sequence):
        with self.unit_of_work() as tx:
            tx.connection.execute(
                "UPDATE sources SET state='drained',last_sequence=? "
                'WHERE session_id=? AND source=?', (last_sequence, session_id, source))

    def mark_source_lost(self, session_id, source, *, lost_from=None, lost_to=None):
        with self.unit_of_work() as tx:
            tx.connection.execute(
                "UPDATE sources SET state='lost',lost_from=?,lost_to=? "
                'WHERE session_id=? AND source=?', (lost_from, lost_to, session_id, source))

    def source_reset(self, session_id, source, acked_sequence):
        """New capture epoch: reset cursor and prior run's drain marker."""
        with self.unit_of_work() as tx:
            tx.connection.execute(
                "UPDATE sources SET state='live',acked_sequence=?,last_sequence=NULL,lost_from=NULL,"
                'lost_to=NULL WHERE session_id=? AND source=?',
                (acked_sequence, session_id, source))

    def record_source_gap(self, session_id, source, lost_from, lost_to):
        """Explicit missing range (resume with first_sequence > cursor+1)."""
        with self.unit_of_work() as tx:
            tx.connection.execute(
                "UPDATE sources SET lost_from=?,lost_to=? "
                'WHERE session_id=? AND source=?', (lost_from, lost_to, session_id, source))

    @_locked
    def sources_ready_for_drain(self, session_id):
        rows = self._db.execute(
            'SELECT state FROM sources WHERE session_id=?', (session_id,)).fetchall()
        if not rows:
            return True  # 从未连接：由会话空闲超时兜底（视为可排空）
        return all(row['state'] in (SourceState.DRAINED.value, SourceState.LOST.value)
                   for row in rows)

    # -- ingest (STT final captions) ---------------------------------------

    def ingest_caption(self, session_id, caption: Caption, *, delivery_id=None, now=None):
        """Idempotent caption input; returns True when newly inserted."""
        if caption.meeting_id != session_id:
            raise StorageError('adviser input session mismatch')
        delivery_id = delivery_id or f'{session_id}:{caption.sentence_key}'
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            session = tx.sessions.require(session_id)
            if session['phase'] != 'running':
                raise StateError('session_not_recording')
            added = tx.connection.execute(
                'INSERT OR IGNORE INTO inputs(delivery_id,session_id,sequence,body,created_ns) '
                'VALUES (?,?,?,?,?)',
                (delivery_id, session_id, session['generation'] + 1,
                 encode(caption_to_dict(caption)), int(moment * 1_000_000_000))).rowcount
            if not added:
                return False
            generation = session['generation'] + 1
            tx.connection.execute(
                'INSERT INTO context(session_id,sentence_key,body,suppressed,generation) '
                'VALUES (?,?,?,0,?) ON CONFLICT(session_id,sentence_key) DO UPDATE SET '
                'body=excluded.body,suppressed=0,generation=excluded.generation',
                (session_id, caption.sentence_key, encode(caption_to_dict(caption)), generation))
            tx.connection.execute(
                'UPDATE sessions SET generation=? WHERE session_id=?', (generation, session_id))
        return True

    @_locked
    def context_rows(self, session_id, *, limit):
        return [dict(row) for row in self._db.execute(
            'SELECT * FROM context WHERE session_id=? ORDER BY generation DESC LIMIT ?',
            (session_id, limit))]

    @_locked
    def context_count(self, session_id):
        return self._db.execute(
            'SELECT count(*) FROM context WHERE session_id=?', (session_id,)).fetchone()[0]

    @_locked
    def session_transcript(self, session_id):
        """Admin face (CONTRACT_ADVISOR_API §9.6): merged human caption +
        LLM reply timeline, oldest first; time is unix seconds or None."""
        records = []
        for row in self._db.execute(
                'SELECT body FROM context WHERE session_id=? ORDER BY generation',
                (session_id,)):
            caption = caption_from_json(row['body'])
            stamp = (epoch_ns(caption.end_time, numeric_milliseconds=True)
                     or epoch_ns(caption.event_time, numeric_milliseconds=True)
                     or epoch_ns(caption.received_at))
            records.append({'type': 'human',
                            'time': stamp / 1e9 if stamp is not None else None,
                            'speaker': caption.speaker_name or caption.speaker_id,
                            'text': caption.text})
        for row in self._db.execute(
                "SELECT content,created_ns FROM outbox WHERE session_id=? "
                "AND kind='reply' AND channel='local' ORDER BY created_ns", (session_id,)):
            records.append({'type': 'llm', 'time': row['created_ns'] / 1e9,
                            'speaker': 'LLM', 'text': row['content']})
        records.sort(key=lambda record: (record['time'] is None, record['time'] or 0.0))
        return records


    @_locked
    def context_row(self, session_id, sentence_key):
        row = self._db.execute(
            'SELECT body,suppressed FROM context WHERE session_id=? AND sentence_key=?',
            (session_id, sentence_key)).fetchone()
        return dict(row) if row else None

    @_locked
    def materials(self, session_id):
        row = self._db.execute(
            'SELECT body FROM session_materials WHERE session_id=?', (session_id,)).fetchone()
        return decode_mapping(row['body']) if row else None

    # -- owner notices ---------------------------------------------------------

    @staticmethod
    def _material_version(description, documents) -> str:
        return digest(['material-v1', description,
                       *(item.get('text', '') for item in documents)])

    @_locked
    def insert_owner_notice(self, session_id, recipient_open_id, content, *,
                            now=None, dedupe_s=300.0, provider='nsdp'):
        """Queue one IM notice row for the organizer (nsdp re-auth nudges).

        The uuid is bucketed by dedupe window so retries never duplicate a nudge.
        """
        moment = time.time() if now is None else now
        notice_uuid = str(uuid5(NAMESPACE_URL,
                                f'{provider}-notice:{session_id}:{int(moment // max(1.0, dedupe_s))}'))
        with self.unit_of_work() as tx:
            session = tx.sessions.require(session_id)
            emit(tx, 'authorization.notice', [recipient_open_id],
                 {'text':content,'title':session['title'],'meeting_no':session['meeting_no']},
                 event_id=notice_uuid,session_id=session_id,now=moment)
        return notice_uuid

    # -- snapshot / jobs / decisions ----------------------------------------

    def snapshot(self, session_id, settings, *, now):
        session = self.require_session(session_id)
        return SnapshotBuilder(self).build(session_id, settings, now=now,
                                           joined_at=session['started_at'])

    @_locked
    def pending_reply_row(self, session_id):
        row = self._db.execute(
            "SELECT * FROM outbox WHERE session_id=? AND kind='reply' AND state='pending' "
            "AND channel='im' ORDER BY created_ns DESC LIMIT 1", (session_id,)).fetchone()
        return dict(row) if row else None

    @_locked
    def recent_reply_rows(self, session_id, *, limit):
        return [dict(row) for row in self._db.execute(
            "SELECT content,state FROM outbox WHERE session_id=? "
            "AND state IN ('sent','uncertain') GROUP BY answer_uuid "
            'ORDER BY created_ns DESC LIMIT ?', (session_id, limit))]

    @_locked
    def prepare_job(self, session_id, settings, role_version, *, now):
        session = self.require_session(session_id)
        if (session['generation'] <= session['decided_generation']
                or session['retry_at'] > now):
            return None
        snapshot = self.snapshot(session_id, settings, now=now)
        if not snapshot['fresh_input_keys'] and snapshot['pending_reply'] is None:
            with self.unit_of_work() as tx:
                for old in tx.connection.execute(
                        "SELECT job_id,snapshot FROM jobs WHERE session_id=? "
                        "AND state IN ('pending','running')", (session_id,)).fetchall():
                    tx.connection.execute(
                        "UPDATE jobs SET state='abandoned',snapshot=? WHERE job_id=?",
                        (encode({'snapshot_hash': digest(decode_mapping(old['snapshot']))}),
                         old['job_id']))
                tx.connection.execute(
                    'UPDATE sessions SET decided_generation=generation,error=NULL,retry_at=0 '
                    'WHERE session_id=?', (session_id,))
            return None
        job_id = digest([session_id, snapshot['generation'], role_version])
        if session['material_version']:
            job_id = digest([job_id, session['material_version']])
        with self.unit_of_work() as tx:
            current = tx.sessions.require(session_id)
            if current['phase'] not in ('running', 'draining'):
                return None
            for old in tx.connection.execute(
                    "SELECT job_id,snapshot FROM jobs WHERE session_id=? AND state='pending' "
                    'AND generation<?', (session_id, snapshot['generation'])).fetchall():
                tx.connection.execute(
                    "UPDATE jobs SET state='abandoned',snapshot=? WHERE job_id=?",
                    (encode({'snapshot_hash': digest(decode_mapping(old['snapshot']))}),
                     old['job_id']))
            tx.connection.execute(
                'INSERT OR IGNORE INTO jobs(job_id,session_id,generation,snapshot,role_version,'
                'created_ns,context_version) VALUES (?,?,?,?,?,?,?)',
                (job_id, session_id, snapshot['generation'], encode(snapshot), role_version,
                 int(now * 1_000_000_000), current['material_version']))
            tx.connection.execute(
                "UPDATE jobs SET snapshot=? WHERE job_id=? AND state='pending'",
                (encode(snapshot), job_id))
        row = self._db.execute('SELECT * FROM jobs WHERE job_id=?', (job_id,)).fetchone()
        return dict(row) if row else None

    def finish_job(self, job, decision, *, now=None, settings=None):
        return DecisionApplier(self).apply(job, decision, now=now, settings=settings)

    def fail_job(self, job, reason, *, retry_at):
        with self.unit_of_work() as tx:
            tx.jobs.retry(job['job_id'])
            tx.sessions.record_job_failure(job['session_id'], reason=reason, retry_at=retry_at)

    def reject_job(self, job, reason, *, now=None):
        """Terminal reject for a model result the adviser refuses to apply.

        Unlike ``fail_job`` the job is not retried: the snapshot generation it
        carried is consumed, so the same evidence is never re-judged forever.
        Newer captions bump the generation and remain decidable.
        """
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            tx.connection.execute(
                "UPDATE jobs SET state='abandoned' "
                "WHERE job_id=? AND state IN ('pending','running')", (job['job_id'],))
            tx.connection.execute(
                'UPDATE sessions SET error=?,retry_at=?,'
                'decided_generation=MAX(decided_generation,?) WHERE session_id=?',
                (reason, moment, job.get('generation') or 0, job['session_id']))

    def mark_job_running(self, job_id):
        with self.unit_of_work() as tx:
            tx.jobs.claim(job_id)

    @_locked
    def record_job_timings(self, job_id, timings):
        """Persist the merged gateway + advisor observation for one task."""
        if not isinstance(timings, dict) or not timings:
            return
        self._db.execute('UPDATE jobs SET timings=? WHERE job_id=?',
                        (json.dumps(timings, ensure_ascii=False), job_id))

    @_locked
    def session_job_timings(self, session_id):
        rows = self._db.execute(
            'SELECT job_id,generation,state,created_ns,timings FROM jobs '
            'WHERE session_id=? ORDER BY created_ns', (session_id,)).fetchall()
        jobs = []
        for row in rows:
            try:
                timings = json.loads(row['timings']) if row['timings'] else None
            except ValueError:
                timings = None
            jobs.append({'job_id': row['job_id'], 'generation': row['generation'],
                         'state': row['state'], 'created_ns': row['created_ns'],
                         'timings': timings})
        return jobs

    def recover(self):
        with self.unit_of_work() as tx:
            tx.outbox.recover_sending()
            tx.jobs.recover_running()

    @_locked
    def inflight_jobs(self, session_id):
        return self._db.execute(
            "SELECT count(*) FROM jobs WHERE session_id=? AND state IN ('pending','running')",
            (session_id,)).fetchone()[0]

    @_locked
    def job_state(self, job_id):
        row = self._db.execute(
            'SELECT state FROM jobs WHERE job_id=?', (job_id,)).fetchone()
        return row['state'] if row is not None else None

    # -- outbox transport surface -------------------------------------------

    def ack_outbox(self, uuid, status, *, error='uncertain', now):
        """Atomically apply a sender callback (claim + transition) for one row.

        Returns the pre-transition row, or None when unknown. Already-terminal
        rows are acknowledged without change (first writer wins).
        """
        with self.unit_of_work() as tx:
            row = tx.connection.execute(
                'SELECT uuid,state,session_id FROM outbox WHERE uuid=?', (uuid,)).fetchone()
            if row is None:
                return None
            state = row['state']
            if status == 'sending':
                if state == 'pending':
                    tx.outbox.claim_sending(uuid)
                return dict(row)
            if state not in ('pending', 'sending'):
                return dict(row)
            if state == 'pending':
                tx.outbox.claim_sending(uuid)
            if status == 'sent':
                sent = tx.outbox.confirm_sent(uuid, now=now)
                tx.sessions.set_cooldown(sent['session_id'], now)
            else:
                tx.outbox.mark_error(uuid, error, uncertain=True)
            return dict(row)

    @_locked
    def next_reply(self, session_id, *, now):
        session = self.require_session(session_id)
        row = self._db.execute(
            '''SELECT * FROM outbox AS candidate
               WHERE session_id=? AND kind='reply' AND channel='im' AND state='pending'
                 AND (? >= ? OR EXISTS(
                     SELECT 1 FROM outbox AS prior WHERE prior.answer_uuid=candidate.answer_uuid
                     AND prior.channel='im'
                     AND prior.state IN ('sent','uncertain','rejected')))
               ORDER BY created_ns LIMIT 1''',
            (session_id, now, session['cooldown_until'])).fetchone()
        return dict(row) if row else None

    @_locked
    def pending_im_rows(self, *, limit=10):
        return [dict(row) for row in self._db.execute(
            "SELECT o.uuid,o.session_id,o.kind,o.content,o.channel,o.recipient_id,"
            "o.created_ns,0 AS attempts,s.title,s.meeting_no FROM outbox o "
            'JOIN sessions s ON s.session_id=o.session_id '
            "WHERE o.kind IN ('reply','subscription_notice') AND o.channel='im' "
            "AND o.state='pending' ORDER BY o.created_ns LIMIT ?", (limit,))]

    def mark_sending(self, message_uuid):
        with self.unit_of_work() as tx:
            tx.outbox.claim_sending(message_uuid)

    def mark_sent(self, message_uuid, *, now, interval):
        with self.unit_of_work() as tx:
            row = tx.outbox.confirm_sent(message_uuid, now=now)
            tx.sessions.set_cooldown(row['session_id'], now + interval)

    def mark_send_error(self, message_uuid, reason, *, uncertain):
        with self.unit_of_work() as tx:
            tx.outbox.mark_error(message_uuid, reason, uncertain=uncertain)

    def resolve_reply(self, session_id, message_uuid, outcome, *, now):
        if outcome not in ('sent', 'retry', 'cancel'):
            raise StorageError('invalid reply resolution')
        with self.unit_of_work() as tx:
            row = tx.outbox.resolve(session_id, message_uuid, outcome, now=now)
            if outcome == 'retry' and row['kind'] == 'reply':
                tx.sessions.schedule_reply_recheck(session_id)

    def discard_expired_replies(self, session_id, settings, *, now):
        """Evidence expiry + reply validity (delivery_deadline_at) cancellations."""
        session = self.require_session(session_id)
        cancelled = 0
        with self.unit_of_work() as tx:
            expired = tx.connection.execute(
                "UPDATE outbox SET state='cancelled',error='reply_validity_expired' "
                "WHERE session_id=? AND kind='reply' AND channel='im' AND state='pending' "
                'AND delivery_deadline_at IS NOT NULL AND delivery_deadline_at<=?',
                (session_id, now)).rowcount
            cancelled += expired
            for row in tx.connection.execute(
                    "SELECT uuid,evidence FROM outbox WHERE session_id=? AND kind='reply' "
                    "AND state='pending' AND channel='im'", (session_id,)).fetchall():
                valid = True
                for key, fingerprint in decode_mapping(row['evidence']).items():
                    current = tx.connection.execute(
                        'SELECT body,suppressed FROM context WHERE session_id=? AND sentence_key=?',
                        (session_id, key)).fetchone()
                    if not current or current['suppressed']:
                        valid = False
                        break
                    caption = caption_from_json(current['body'])
                    if caption.fingerprint != fingerprint or not is_reply_evidence_caption(
                            caption, now=now, joined_at=session['started_at'], settings=settings):
                        valid = False
                        break
                if not valid:
                    tx.connection.execute(
                        "UPDATE outbox SET state='cancelled',error='reply_expired_or_revised' "
                        'WHERE uuid=?', (row['uuid'],))
                    cancelled += 1
        return cancelled

    @_locked
    def reply_statistics(self, session_id):
        counts = {r['state']: r['n'] for r in self._db.execute(
            'SELECT state,count(*) n FROM outbox WHERE session_id=? GROUP BY state', (session_id,))}
        return {'pending_replies': counts.get('pending', 0),
                'uncertain_replies': counts.get('uncertain', 0) + counts.get('sending', 0),
                'rejected_replies': counts.get('rejected', 0)}

    def expire_stuck_sending(self, session_id, *, now):
        """Sending rows past their delivery budget become uncertain (not sent)."""
        with self.unit_of_work() as tx:
            return tx.connection.execute(
                "UPDATE outbox SET state='uncertain',error='delivery_budget_exhausted' "
                "WHERE session_id=? AND channel='im' AND state='sending' "
                'AND delivery_deadline_at IS NOT NULL AND delivery_deadline_at<=?',
                (session_id, now)).rowcount

    @_locked
    def drain_ready(self, session_id):
        """STATE_MACHINES v2 §2 排空条件；sending 视同未落定。"""
        session = self.require_session(session_id)
        if session['phase'] not in ('running', 'draining'):
            return False
        if not self.sources_ready_for_drain(session_id):
            return False
        if self.inflight_jobs(session_id):
            return False
        pending = self._db.execute(
            "SELECT 1 FROM outbox WHERE session_id=? AND kind='reply' AND state IN ('pending','sending') "
            'LIMIT 1', (session_id,)).fetchone()
        return pending is None

    # -- subscriptions ------------------------------------------------------

    @_locked
    def subscription_state(self, request_no):
        row = self._db.execute(
            'SELECT state FROM subscriptions WHERE request_no=?', (request_no,)).fetchone()
        return row['state'] if row is not None else None

    @staticmethod
    def _subscription_notice(tx, row, meeting, state, moment):
        number = row['request_no']
        title = meeting['title'] or f"会议 {meeting['meeting_no']}"
        label = (f'「{title}」（会议号 {meeting["meeting_no"]}）'
                 if meeting['title'] else f'「{title}」')
        if state == 'approved':
            content = f'你订阅的{label}已获同意，之后会收到会参谋的回答。'
        elif state == 'denied':
            content = f'你订阅{label}的申请未获同意。'
        elif state == 'owner_revoked':
            content = f'{label}的订阅已被会议负责人取消，之后不会再收到回答。'
        else:
            content = f'你订阅{label}的申请已过期。如仍需要，请重新申请。'
        tx.connection.execute(
            "UPDATE bot_notifications SET state='cancelled' WHERE event_id=? AND state='pending'",
            (f'subscription:{number}:requested',))
        emit(tx, 'subscription.' + state, [row['subscriber_open_id']],
             {'text':content,'request_no':number,'session_id':row['session_id'],
              'title':meeting['title'],'meeting_no':meeting['meeting_no']},
             session_id=row['session_id'], event_id=f'subscription:{number}:{state}', now=moment)

    @staticmethod
    def _expire_due_requests(tx, moment, session_id=None):
        """Atomic TTL transition + claim release; also used before new claims."""
        query = ("SELECT * FROM subscriptions WHERE state='requested' "
                 'AND approval_deadline_at IS NOT NULL AND approval_deadline_at<=?')
        params = (moment,)
        if session_id is not None:
            query += ' AND session_id=?'
            params = (moment, session_id)
        rows = tx.connection.execute(query, params).fetchall()
        for row in rows:
            tx.subscriptions.settle(row['request_no'], 'expired', now=moment,
                                    closed_by='system')
            meeting = tx.connection.execute(
                'SELECT title,meeting_no FROM sessions WHERE session_id=?',
                (row['session_id'],)).fetchone()
            SessionStore._subscription_notice(tx, row, meeting, 'expired', moment)
            still_active = tx.connection.execute(
                'SELECT 1 FROM subscriptions WHERE session_id=? '
                "AND subscriber_open_id=? AND state IN ('requested','approved') LIMIT 1",
                (row['session_id'], row['subscriber_open_id'])).fetchone()
            if still_active is None:
                tx.connection.execute(
                    'UPDATE session_claims SET active=0,released_ns=? '
                    'WHERE user_open_id=? AND session_id=? AND active=1',
                    (int(moment * 1_000_000_000), row['subscriber_open_id'],
                     row['session_id']))
        return len(rows)

    def expire_subscription_requests(self, session_id=None, *, now=None):
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            return self._expire_due_requests(tx, moment, session_id=session_id)

    def create_subscription_request(self, session_id, subscriber_open_id, *, now=None,
                                    approval_ttl_s: float = 1800, operation_id=None):
        """STATE_MACHINES v2 T1: requesting occupies the caller's single claim."""
        moment = time.time() if now is None else now
        ns = int(moment * 1_000_000_000)
        with self.unit_of_work() as tx:
            self._expire_due_requests(tx, moment)
            session = tx.sessions.require(session_id)
            if session['phase'] not in ('running', 'paused'):
                raise StateError('not_found')
            if session['owner_open_id'] == subscriber_open_id:
                raise StateError('claim_conflict')  # controller cannot subscribe
            if session['organizer_open_id'] == subscriber_open_id:
                raise StateError('not_owner')  # organizer cannot subscribe C-owned session
            claim = tx.connection.execute(
                'SELECT session_id,kind FROM session_claims WHERE user_open_id=? AND active=1',
                (subscriber_open_id,)).fetchone()
            if claim is not None and claim['session_id'] != session_id:
                raise StateError('claim_conflict')
            latest = tx.subscriptions.latest_for(session_id, subscriber_open_id)
            if latest is not None:
                if latest['state'] in ('requested', 'approved'):
                    return {'request_no': latest['request_no'], 'state': latest['state'],
                            'existing': True, 'session_id': session_id,
                            'owner_open_id': session['owner_open_id'], 'title': session['title'],
                            'meeting_no': session['meeting_no'],
                            'approval_deadline_at': latest['approval_deadline_at']}
            row = tx.subscriptions.insert(session_id, subscriber_open_id, now=moment,
                                          approval_deadline_at=moment + approval_ttl_s)
            tx.connection.execute(
                '''INSERT INTO session_claims(user_open_id,session_id,kind,active,created_ns)
                   VALUES (?,?,'subscriber',1,?)
                   ON CONFLICT(user_open_id,session_id) DO UPDATE SET
                     active=1, released_ns=NULL''',
                (subscriber_open_id, session_id, ns))
            record_effect(tx, operation_id, {
                'request_no': row['request_no'], 'state': 'requested',
                'session_id': session_id, 'title': session['title'],
                'meeting_no': session['meeting_no'], 'owner_open_id': session['owner_open_id']})
            profile = tx.connection.execute(
                'SELECT user_id,name FROM users WHERE open_id=?',(subscriber_open_id,)).fetchone()
            display = ((profile['user_id'] or profile['name']) if profile else None) or subscriber_open_id
            emit(tx, 'subscription.requested', [session['owner_open_id']], {
                'request_no': row['request_no'], 'session_id': session_id,
                'meeting_no': session['meeting_no'], 'title': session['title'],
                'subscriber_open_id': subscriber_open_id, 'subscriber_display':display,
                'approval_deadline_at': moment + approval_ttl_s}, session_id=session_id,
                 event_id=f'subscription:{row["request_no"]}:requested', now=moment)
            previous = ({'request_no': latest['request_no'], 'state': latest['state']}
                        if latest is not None else None)
        return {'request_no': row['request_no'], 'state': 'requested', 'existing': False,
                'session_id': session_id, 'owner_open_id': session['owner_open_id'],
                'title': session['title'], 'meeting_no': session['meeting_no'],
                'previous': previous,
                'approval_deadline_at': row['approval_deadline_at']}

    def decide_subscription(self, request_no, owner_open_id, decision, *, now=None, operation_id=None):
        if decision not in ('approve', 'deny'):
            raise StorageError('invalid decision')
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            row = tx.subscriptions.require(request_no)
            session = tx.sessions.require(row['session_id'])
            if session['owner_open_id'] != owner_open_id:
                raise StateError('not_owner')
            if row['state'] == 'expired':
                raise StateError('invalid_state')
            if row['state'] != 'requested':
                return {'request_no': request_no, 'state': row['state']}  # 幂等回显
            if row['approval_deadline_at'] is not None and moment >= row['approval_deadline_at']:
                self._expire_due_requests(tx, moment)
                return {'request_no': request_no, 'state': 'expired', 'expired': True}
            if session['phase'] not in ('running', 'paused'):
                raise StateError('invalid_state')
            settled = tx.subscriptions.settle(
                request_no, 'approved' if decision == 'approve' else 'denied', now=moment,
                closed_by='owner' if decision == 'deny' else None)
            self._subscription_notice(tx, row, session, settled['state'], moment)
            if settled['state'] == 'denied':
                tx.connection.execute(
                    'UPDATE session_claims SET active=0,released_ns=? '
                    'WHERE user_open_id=? AND session_id=? AND active=1',
                    (int(moment * 1_000_000_000), row['subscriber_open_id'],
                     row['session_id']))
            record_effect(tx, operation_id, {'request_no':request_no,'state':settled['state']})
        return {'request_no': request_no, 'state': settled['state']}

    def revoke_subscription(self, request_no, caller_open_id, *, now=None, operation_id=None):
        """Subscriber withdraws requested or cancels approved; owner revokes approved."""
        moment = time.time() if now is None else now
        with self.unit_of_work() as tx:
            self._expire_due_requests(tx, moment)
            row = tx.subscriptions.require(request_no)
            session = tx.sessions.require(row['session_id'])
            caller_is_owner = session['owner_open_id'] == caller_open_id
            caller_is_subscriber = row['subscriber_open_id'] == caller_open_id
            if not (caller_is_owner or caller_is_subscriber):
                raise StateError('not_owner')
            if row['state'] not in ('requested', 'approved'):
                return {'request_no': request_no, 'state': row['state']}
            if caller_is_owner and row['state'] == 'requested':
                raise StateError('invalid_state')
            target = 'owner_revoked' if caller_is_owner else 'subscriber_cancelled'
            settled = tx.subscriptions.settle(request_no, target, now=moment,
                                              expected=row['state'],
                                              closed_by='owner' if caller_is_owner
                                              else 'subscriber')
            tx.connection.execute(
                'UPDATE session_claims SET active=0,released_ns=? '
                'WHERE user_open_id=? AND session_id=? AND active=1',
                (int(moment * 1_000_000_000), row['subscriber_open_id'],
                 row['session_id']))
            if row['state'] == 'approved':
                keep = set(tx.subscriptions.approved_recipients(row['session_id'],
                                                                session['owner_open_id']))
                keep.discard(row['subscriber_open_id'])
                tx.outbox.cancel_pending_recipients(row['session_id'], keep)
                tx.connection.execute(
                    "UPDATE bot_notifications SET state='cancelled' WHERE event_id=? AND state='pending'",
                    (f'subscription:{request_no}:approved',))
                if caller_is_owner:
                    self._subscription_notice(tx, row, session, target, moment)
            record_effect(tx, operation_id, {'request_no':request_no,'state':settled['state']})
        return {'request_no': request_no, 'state': settled['state']}

    @_locked
    def subscriptions_for_subscriber(self, subscriber_open_id):
        rows = self._db.execute(
            'SELECT s.request_no, s.session_id, s.state, e.meeting_no, e.title '
            'FROM subscriptions s JOIN sessions e ON e.session_id = s.session_id '
            'WHERE s.subscriber_open_id=? ORDER BY s.request_no DESC',
            (subscriber_open_id,)).fetchall()
        return [{'request_no': row['request_no'], 'session_id': row['session_id'],
                 'meeting_no': row['meeting_no'], 'title': row['title'],
                 'state': row['state']} for row in rows]

    @_locked
    def subscriptions_for(self, session_id):
        return [dict(row) for row in self._db.execute(
            'SELECT request_no,subscriber_open_id,state FROM subscriptions '
            'WHERE session_id=? ORDER BY request_no', (session_id,))]

    @_locked
    def status(self, session_id, *, now=None):
        session = self.require_session(session_id)
        now = time.time() if now is None else now
        pending = max(0, session['generation'] - session['decided_generation'])
        running = self._db.execute(
            "SELECT 1 FROM jobs WHERE session_id=? AND state='running' LIMIT 1",
            (session_id,)).fetchone()
        state = ('running' if running else 'backoff' if pending and session['retry_at'] > now
                 else 'waiting' if pending else 'idle')
        sources = [dict(row) for row in self._db.execute(
            'SELECT source,state,acked_sequence FROM sources WHERE session_id=?', (session_id,))]
        return {'session_id': session_id, 'phase': session['phase'],
                'owner_open_id': session['owner_open_id'],
                'meeting_no': session['meeting_no'], 'title': session['title'],
                'started_at': session['started_at'],
                'model_state': state, 'model_error': session['error'],
                'pending_model_inputs': pending,
                'material_state': session['material_state'],
                'material_present': session['material_state'] != MaterialState.DISABLED.value,
                'nsdp_hold': bool(session['nsdp_hold']),
                'sources': sources,
                'subscriptions': self.subscriptions_for(session_id),
                } | self.reply_statistics(session_id)
