"""Identity directory, supervisor grants, runtime config and GUI devices.

Extracted from ``SessionStore``; the facade delegates so callers stay stable.
Shares the store connection, lock and unit-of-work factory so writes keep the
same transaction/capacity semantics.
"""
import functools
import hashlib
import json
import time

from .errors import StorageError
from .persistence import encode


def _locked(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class IdentityStore:
    def __init__(self, connection, *, lock, unit_of_work):
        self._db = connection
        self._lock = lock
        self._uow = unit_of_work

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
        with self._uow() as tx:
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
        with self._uow() as tx:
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
        with self._uow() as tx:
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
        with self._uow() as tx:
            tx.connection.execute('DELETE FROM gui_devices WHERE token_sha256=?',
                                  (self._device_sha256(token),))
