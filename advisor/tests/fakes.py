"""Test doubles shared across advisor unit tests."""
import io
import json
import logging

from meeting_shared.jsonlog import JsonFormatter


class JsonLogCapture:
    """Collect one logger's records as parsed JSON lines.

    Formatting happens in the emitting thread, so context fields bound there
    (session_id, source...) are visible exactly as production would write them.
    """

    def __init__(self, logger_name, level=logging.INFO):
        self.logger_name = logger_name
        self.level = level
        self.records = []

    def __enter__(self):
        self._stream = io.StringIO()
        self._handler = logging.StreamHandler(self._stream)
        self._handler.setFormatter(JsonFormatter('advisor'))
        logger = logging.getLogger(self.logger_name)
        self._propagate = logger.propagate
        self._level = logger.level
        logger.propagate = False
        logger.setLevel(self.level)
        logger.addHandler(self._handler)
        return self

    def __exit__(self, *exc_info):
        logger = logging.getLogger(self.logger_name)
        logger.removeHandler(self._handler)
        logger.propagate = self._propagate
        logger.setLevel(self._level)
        self.records = [json.loads(line) for line in self._stream.getvalue().splitlines()]


class MockNsdp:
    """No-op NSDP service for tests that do not exercise NSDP behaviour.

    Production always wires a real ``NsdpService``; tests pass this double so
    product code never needs ``nsdp=None`` guards. Methods record calls so a
    test can assert the NSDP path stayed dormant.
    """

    def __init__(self):
        self.owner_notices = []
        self.jira_notices = []

    def submit_url(self, open_id):
        return f'https://auth.internal/nsdp/submit?state={open_id}'

    def notify_owner(self, session_id, owner_open_id, *, dedupe_s=300.0):
        self.owner_notices.append((session_id, owner_open_id, dedupe_s))

    def notify_jira_owner(self, session_id, owner_open_id, *, dedupe_s=300.0):
        self.jira_notices.append((session_id, owner_open_id, dedupe_s))
