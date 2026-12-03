"""Local GUI logging: daily rotation, 7-day retention, best-effort setup."""
import logging
import logging.handlers
import os
import tempfile
import time
import unittest
from pathlib import Path

from gui import logging_setup


class LoggingSetupTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.dir = Path(self._temp.name)
        root = logging.getLogger()
        self._root_level = root.level
        self._root_handlers = list(root.handlers)
        self.addCleanup(self._restore_root)

    def _restore_root(self):
        logging_setup.reset_logging()
        root = logging.getLogger()
        root.setLevel(self._root_level)
        for handler in list(root.handlers):
            if handler not in self._root_handlers:
                root.removeHandler(handler)

    def test_prune_old_logs_removes_only_stale_files(self):
        old = self.dir / 'gui.log.2020-01-01'
        recent = self.dir / 'gui.log.2099-01-01'
        other = self.dir / 'events.jsonl'
        for path in (old, recent, other):
            path.write_text('x')
        now = time.time()
        os.utime(old, (now - 8 * 86_400, now - 8 * 86_400))
        os.utime(recent, (now, now))

        removed = logging_setup.prune_old_logs(self.dir, now=now)

        self.assertEqual(removed, [old])
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(other.exists())

    def test_setup_writes_log_and_keeps_seven_days(self):
        log_dir = logging_setup.setup_logging(self.dir)

        self.assertEqual(log_dir, self.dir)
        logging.getLogger('gui.test').info('hello diagnosis')

        rotating = [handler for handler in logging.getLogger().handlers
                    if isinstance(handler,
                                  logging.handlers.TimedRotatingFileHandler)]
        self.assertTrue(rotating)
        self.assertEqual(rotating[0].backupCount, 7)
        log_file = self.dir / logging_setup.LOG_FILENAME
        self.assertTrue(log_file.exists())
        self.assertIn('hello diagnosis', log_file.read_text())
        self.assertTrue((self.dir / logging_setup.FATAL_FILENAME).exists())

    def test_setup_returns_none_when_directory_unusable(self):
        blocker = self.dir / 'blocker'
        blocker.write_text('x')

        self.assertIsNone(logging_setup.setup_logging(blocker))


if __name__ == '__main__':
    unittest.main()
