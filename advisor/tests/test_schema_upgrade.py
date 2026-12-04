"""Migration matrix: every historical schema version upgrades in place.

Each fixture in ``schema_versions.json`` is the exact ``SCHEMA`` emitted by the
release that first introduced that version. Opening it with ``SessionStore``
must reach ``SCHEMA_VERSION`` and pass ``require_schema``; the second pass must
be a no-op. Data backfills stay covered by ``test_migration_v8.py``.
"""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from advisor.persistence import SCHEMA_VERSION
from advisor.sqlite import SQLiteDatabase
from advisor.store import SessionStore, upgrade_schema

FIXTURES = json.loads(
    Path(__file__).with_name('schema_versions.json').read_text())
VERSIONS = tuple(sorted(int(version) for version in FIXTURES))

FINAL_COLUMNS = {
    'sessions': {'meeting_instance_key', 'organizer_open_id', 'last_audio_at',
                 'drain_deadline_at', 'owner_presence', 'observed_at',
                 'vc_meeting_id', 'drain_diagnostics'},
    'jobs': {'timings'},
    'outbox': {'delivery_deadline_at'},
    'subscriptions': {'approval_deadline_at', 'closed_by'},
    'users': {'user_id'},
    'idempotency': {'fingerprint'},
}
FINAL_TABLES = {'app_config', 'session_claims', 'supervisor_grants',
                'bot_operations', 'bot_notifications'}
PARTIAL_INDEXES = ('sessions_instance', 'sessions_vc_meeting')


def _build(path: Path, version: int) -> None:
    db = sqlite3.connect(path)
    try:
        for statement in FIXTURES[str(version)]:
            db.execute(statement)
        db.execute(f'PRAGMA user_version={version}')
        db.commit()
    finally:
        db.close()
    path.chmod(0o600)


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f'PRAGMA table_info({table})')}


def _tables(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%'")}


class SchemaUpgradeMatrixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def open_at(self, version: int, name: str | None = None) -> SessionStore:
        path = Path(self.tmp.name) / (name or f'v{version}.sqlite3')
        _build(path, version)
        store = SessionStore(path)
        self.addCleanup(store.close)
        return store

    def assert_current_schema(self, db: sqlite3.Connection) -> None:
        self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],
                         SCHEMA_VERSION)
        tables = _tables(db)
        self.assertTrue(FINAL_TABLES <= tables, FINAL_TABLES - tables)
        for table, expected in FINAL_COLUMNS.items():
            missing = expected - _columns(db, table)
            self.assertFalse(missing, f'{table} missing {missing}')
        for name in PARTIAL_INDEXES:
            sql = db.execute(
                'SELECT sql FROM sqlite_master WHERE type=? AND name=?',
                ('index', name)).fetchone()
            self.assertIsNotNone(sql, name)
            self.assertIn("phase IN ('running','paused','draining')", sql[0])

    def test_every_historical_version_upgrades(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                store = self.open_at(version)
                self.assert_current_schema(store._db)

    def test_upgrade_is_idempotent_after_each_start(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                path = Path(self.tmp.name) / f'idempotent-v{version}.sqlite3'
                _build(path, version)
                first = SessionStore(path)
                self.assertEqual(
                    first._db.execute('PRAGMA user_version').fetchone()[0],
                    SCHEMA_VERSION)
                first.close()

                db = SQLiteDatabase.open_current(path)
                try:
                    upgrade_schema(db)
                    upgrade_schema(db)
                    self.assert_current_schema(db.connection)
                finally:
                    db.close()


if __name__ == '__main__':
    unittest.main()
