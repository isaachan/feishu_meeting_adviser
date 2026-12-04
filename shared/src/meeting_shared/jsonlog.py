"""JSON-line logging: one JSON object per record, correlation fields from a ContextVar.

Zero dependencies on purpose: every service imports this module from the
``meeting-shared`` kernel, installed from the same repository commit. The field
contract and the platform wiring are documented in ``docs/plans/LOGGING.md``.

Usage::

    setup_logging('advisor', version=__version__)      # instead of basicConfig
    with log_context(session_id=session_id):           # every record inside carries it
        LOG.info('ingest start: session=%s', session_id)

As a fallback, a ``s-<32 hex>`` token inside the message text is recognised as
``session_id`` when no context is bound (most advisor lines already print it).
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import sys
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any, Iterator

_CONTEXT: ContextVar[dict[str, Any]] = ContextVar('jsonlog_context', default={})
_SESSION_ID = re.compile(r'\bs-[0-9a-f]{32}\b')


def bind_log_context(**fields: Any) -> Token:
    """Attach correlation fields to the current thread/task; ``None`` values are skipped.

    Returns the token for :func:`reset_log_context`. Threads do not inherit the
    binding on Python 3.11, so set it again at every thread entry point.
    """
    clean = {key: value for key, value in fields.items() if value is not None}
    return _CONTEXT.set({**_CONTEXT.get(), **clean})


def reset_log_context(token: Token) -> None:
    _CONTEXT.reset(token)


def current_log_context() -> dict[str, Any]:
    """Snapshot of the correlation fields in effect for the current thread/task."""
    return dict(_CONTEXT.get())


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    token = bind_log_context(**fields)
    try:
        yield
    finally:
        reset_log_context(token)


class JsonFormatter(logging.Formatter):
    """Render a record as one JSON object; the current context fields are merged in."""

    def __init__(self, service: str, *, version: str = '', commit: str = ''):
        super().__init__()
        self.service = service
        self.version = version
        self.commit = commit

    def format(self, record: logging.LogRecord) -> str:
        try:
            message = record.getMessage()
        except Exception:  # logging must never raise into the application
            message = str(record.msg)
        payload: dict[str, Any] = {
            '@timestamp': datetime.datetime.fromtimestamp(
                record.created, datetime.UTC).isoformat(
                    timespec='microseconds').replace('+00:00', 'Z'),
            'level': record.levelname.lower(),
            'service': self.service,
            'logger': record.name,
            'message': message,
            'pid': record.process,
            'thread': record.threadName,
        }
        if self.version:
            payload['version'] = self.version
        if self.commit:
            payload['commit'] = self.commit
        payload.update(_CONTEXT.get())
        if 'session_id' not in payload:
            found = _SESSION_ID.search(str(message))
            if found:
                payload['session_id'] = found.group(0)
        if record.exc_info:
            payload['exception'] = self.formatException(record.exc_info)
        if record.stack_info:
            payload['stack'] = self.formatStack(record.stack_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(service: str, *, version: str = '', level: int = logging.INFO) -> None:
    """Route the root logger to one JSON-lines handler on stderr."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter(service, version=version,
                                       commit=os.environ.get('DEPLOY_COMMIT', '')))
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)
