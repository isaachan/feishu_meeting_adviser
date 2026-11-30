"""Durable Bot operations and event deliveries, independent of reply draining."""
import json
import time
from uuid import NAMESPACE_URL, uuid4, uuid5

from .errors import StateError
from .models import digest

SCHEMA = (
    """CREATE TABLE bot_operations (
        operation_id TEXT PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
        arguments TEXT NOT NULL, fingerprint TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
        effect TEXT, result TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL)""",
    """CREATE TABLE bot_notifications (
        uuid TEXT PRIMARY KEY, event_id TEXT NOT NULL, recipient TEXT NOT NULL,
        session_id TEXT, kind TEXT NOT NULL, payload TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending', created_at REAL NOT NULL,
        sending_at REAL, error TEXT, message_id TEXT)""",
    'CREATE INDEX bot_notifications_pending ON bot_notifications(state,created_at)',
)
ACTIONS = {'join', 'end', 'subscribe', 'approve', 'deny', 'revoke', 'unsubscribe'}


def emit(tx, kind, recipients, payload, *, session_id=None, event_id=None, now=None):
    """Called inside the business transaction; one delivery per event/recipient."""
    event_id = event_id or str(uuid4())
    moment = time.time() if now is None else now
    for recipient in set(recipients):
        identifier = str(uuid5(NAMESPACE_URL, f'bot:{event_id}:{recipient}'))
        tx.connection.execute(
            'INSERT OR IGNORE INTO bot_notifications'
            '(uuid,event_id,recipient,session_id,kind,payload,created_at) VALUES (?,?,?,?,?,?,?)',
            (identifier, event_id, recipient, session_id, kind,
             json.dumps(payload, ensure_ascii=False), moment))
    return event_id


def record_effect(tx, operation_id, result):
    if operation_id:
        tx.connection.execute('UPDATE bot_operations SET effect=? WHERE operation_id=?',
                              (json.dumps(result, ensure_ascii=False), operation_id))


def session_event(tx, session_id, phase, *, reason='', now=None):
    session = dict(tx.sessions.require(session_id))
    recipients = {session['owner_open_id']}
    if phase != 'created':
        recipients.update(row[0] for row in tx.connection.execute(
            "SELECT subscriber_open_id FROM subscriptions WHERE session_id=? AND state='approved'",
            (session_id,)))
    emit(tx, 'session.' + phase, recipients, {
        'session_id': session_id, 'meeting_no': session['meeting_no'],
        'title': session['title'], 'phase': session['phase'], 'reason': reason,
        'owner_open_id': session['owner_open_id']}, session_id=session_id, now=now)


class ControlPlane:
    def __init__(self, store):
        self.store = store

    def enqueue(self, operation_id, actor, action, arguments, *, now):
        if (not isinstance(operation_id, str) or not 1 <= len(operation_id) <= 128
                or not isinstance(actor, str) or not actor or action not in ACTIONS
                or not isinstance(arguments, dict)):
            raise ValueError('invalid operation')
        fingerprint = digest([actor, action, arguments])
        with self.store.unit_of_work() as tx:
            old = tx.connection.execute('SELECT * FROM bot_operations WHERE operation_id=?',
                                        (operation_id,)).fetchone()
            if old is not None:
                if old['fingerprint'] != fingerprint:
                    raise StateError('operation_conflict')
                return dict(old)
            tx.connection.execute(
                'INSERT INTO bot_operations(operation_id,actor,action,arguments,fingerprint,'
                'created_at,updated_at) VALUES (?,?,?,?,?,?,?)',
                (operation_id, actor, action, json.dumps(arguments), fingerprint, now, now))
        return self.operation(operation_id)

    def operation(self, operation_id):
        with self.store._lock:
            row = self.store.db.execute('SELECT * FROM bot_operations WHERE operation_id=?',
                                        (operation_id,)).fetchone()
            if row is None:
                raise StateError('not_found')
            return dict(row)

    def pending_operations(self, limit=10):
        with self.store._lock:
            return [dict(r) for r in self.store.db.execute(
                "SELECT * FROM bot_operations b WHERE state='pending' AND NOT EXISTS ("
                "SELECT 1 FROM bot_operations p WHERE p.actor=b.actor AND p.state='pending' "
                "AND p.rowid<b.rowid) ORDER BY created_at,rowid LIMIT ?",
                (limit,))]

    def finish(self, operation_id, state, result, *, now):
        with self.store.unit_of_work() as tx:
            row = tx.connection.execute('SELECT * FROM bot_operations WHERE operation_id=?',
                                        (operation_id,)).fetchone()
            if row is None or row['state'] != 'pending':
                return
            tx.connection.execute('UPDATE bot_operations SET state=?,result=?,updated_at=? '
                                  'WHERE operation_id=?',
                                  (state, json.dumps(result, ensure_ascii=False), now, operation_id))
            # Actual transitions already emit success events. Operation failures,
            # existing-resource successes and credential requests also need a durable result.
            emit(tx, 'operation.' + state, [row['actor']],
                 {'operation_id': operation_id, 'action': row['action'],
                  'arguments': json.loads(row['arguments']), **result},
                 event_id='operation:' + operation_id, now=now)

    def notifications(self, *, limit=10, now):
        with self.store.unit_of_work() as tx:
            # A crash during a send has unknown delivery status. Never blindly resend.
            tx.connection.execute("UPDATE bot_notifications SET state='uncertain',"
                                  "error='sender_lost' WHERE state='sending' AND sending_at<?",
                                  (now - 120,))
            return [dict(r) for r in tx.connection.execute(
                "SELECT * FROM bot_notifications WHERE state='pending' AND (sending_at IS NULL OR sending_at<=?) ORDER BY created_at LIMIT ?",
                (now-5,limit,))]

    def delivery(self, identifier, state, *, now, error='', message_id=''):
        if state not in ('sending', 'sent', 'uncertain', 'pending'):
            raise ValueError('invalid delivery state')
        expected = 'pending' if state == 'sending' else 'sending'
        with self.store.unit_of_work() as tx:
            changed = tx.connection.execute(
                'UPDATE bot_notifications SET state=?,sending_at=?,error=?,message_id=? '
                'WHERE uuid=? AND state=?',
                (state, now, error[:200], message_id, identifier, expected)).rowcount
        return bool(changed)
