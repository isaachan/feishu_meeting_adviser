"""Model decision protocol and the gateway RemoteModelBackend (ported).

Decision surface is plan-C trimmed: control is none|cancel only (pause/resume
participation was removed). RemoteModelBackend implements the localhost
inference contract (CONTRACT_REMOTE_INFERENCE) with idempotent submit and
poll-based recovery, exactly as the legacy advisor implementation.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import logging
import threading
import time
from typing import Protocol
from urllib import error, request

from .errors import ModelError
from meeting_shared.jsonlog import bind_log_context
from .settings import AdviserSettings

LOG = logging.getLogger(__name__)


class ModelBackend(Protocol):
    def bind_session(self, owner_open_id: str, session_id: str) -> None: ...
    def prepare_session(self) -> None: ...
    def decide(self, snapshot: dict, role: str) -> Decision: ...
    def cancel(self) -> None: ...
    def reset_cancel(self) -> None: ...
    def diagnostic_metadata(self) -> dict: ...
    def close(self) -> None: ...

DECISION_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'control': {'type': 'string', 'enum': ['none', 'cancel']},
        'control_sentence_keys': {'type': 'array', 'items': {'type': 'string'}},
        'reply': {'type': ['string', 'null']},
        'reply_sentence_keys': {'type': 'array', 'items': {'type': 'string'}},
    },
    'required': ['control', 'control_sentence_keys', 'reply', 'reply_sentence_keys'],
}


@dataclass(frozen=True)
class Decision:
    control: str
    control_sentence_keys: tuple[str, ...]
    reply: str | None
    reply_sentence_keys: tuple[str, ...]

    @classmethod
    def parse(cls, value):
        if not isinstance(value, dict) or set(value) != set(DECISION_SCHEMA['required']):
            raise ModelError('model_invalid_decision')
        control, reply = value['control'], value['reply']
        if not isinstance(control, str) or control not in ('none', 'cancel'):
            raise ModelError('model_invalid_decision')
        for key in ('control_sentence_keys', 'reply_sentence_keys'):
            items = value[key]
            if not isinstance(items, list) or len(items) > 100 or any(
                    not isinstance(x, str) or not x or len(x) > 256 for x in items):
                raise ModelError('model_invalid_decision')
            if len(items) != len(set(items)):
                raise ModelError('model_invalid_decision')
        if reply is not None and (not isinstance(reply, str) or not reply.strip()
                                  or len(reply.encode('utf-8')) > 4000):
            raise ModelError('model_invalid_decision')
        if (control == 'none') != (not value['control_sentence_keys']):
            raise ModelError('model_invalid_decision')
        if (reply is None) != (not value['reply_sentence_keys']):
            raise ModelError('model_invalid_decision')
        if control == 'cancel' and reply is not None:
            raise ModelError('model_invalid_decision')
        return cls(control, tuple(value['control_sentence_keys']), reply,
                   tuple(value['reply_sentence_keys']))

    def to_dict(self):
        return {'control': self.control, 'control_sentence_keys': list(self.control_sentence_keys),
                'reply': self.reply, 'reply_sentence_keys': list(self.reply_sentence_keys)}


def load_role(settings: AdviserSettings) -> tuple[str, str]:
    # Contract marker only; the meeting agent and business skills belong to
    # the gateway, not to the meeting state and scheduling service.
    role = 'meeting-snapshot-v1'
    return role, hashlib.sha256(role.encode('utf-8')).hexdigest()


ERROR_MAP = {
    'invalid_request': 'model_protocol',
    'payload_too_large': 'model_context_budget',
    'content_conflict': 'model_protocol',
    'not_found': 'model_unavailable',
    'quota_exceeded': 'model_unavailable',
    'backend_unavailable': 'model_unavailable',
    'execution_timeout': 'model_timeout',
    'output_invalid': 'model_invalid_decision',
    'server_error': 'model_unavailable',
}


def remote_identity(system: str, input_value: dict, settings: AdviserSettings,
                    owner_open_id: str, session_id: str | None = None) -> tuple[str, str]:
    identity = {'system': system, 'input': input_value,
                'output': settings.decision_output, 'backend': settings.remote_backend,
                'model': None, 'owner_open_id': owner_open_id}
    if session_id is not None:
        identity['session_id'] = session_id
    canonical = json.dumps(identity,
                           sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    content_hash = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
    return 'rm' + content_hash, content_hash


class RemoteModelBackend:
    """Blocking decision call with idempotent submit and poll-based recovery."""

    context_overhead_characters = 0

    def __init__(self, settings: AdviserSettings, *, stop_event=None, opener=None):
        self.settings = settings
        self.stop_event = stop_event or threading.Event()
        self.opener = opener or request.build_opener(request.ProxyHandler({}))
        self.metadata: dict = {}
        self.owner_open_id: str | None = None
        self.session_id: str | None = None

    def bind_session(self, owner_open_id: str, session_id: str) -> None:
        self.owner_open_id = owner_open_id
        self.session_id = session_id

    def cancel(self) -> None:
        self.stop_event.set()

    def reset_cancel(self) -> None:
        self.stop_event.clear()

    def prepare_session(self):
        if not self.session_id:
            return

        def prepare():
            try:
                self._call('POST', '/v1/context-sessions',
                           {'session_id': self.session_id, 'owner_open_id': self.owner_open_id})
            except (error.URLError, OSError, ValueError):
                LOG.info('gateway session preparation unavailable; inference will retry')

        threading.Thread(target=prepare, name='gateway-session-prepare', daemon=True).start()

    def _call(self, method: str, path: str, body: dict | None):
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = request.Request(self.settings.remote_url.rstrip('/') + path, data=data,
                              method=method,
                              headers={'Content-Type': 'application/json'})
        with self.opener.open(req, timeout=min(10.0, max(1.0, self.settings.model_timeout_seconds))) as response:
            raw = response.read()
        value = json.loads(raw) if raw else None
        return value if isinstance(value, dict) else {'state': 'queued', 'transient': True}

    def _submit(self, body: dict) -> dict:
        try:
            return self._call('POST', '/v1/inference-jobs', body)
        except error.HTTPError as exc:
            try:
                payload = json.loads(exc.read() or b'{}')
                code = payload.get('error', {}).get('code', 'server_error')
            except ValueError:
                code = 'server_error'
            raise ModelError(ERROR_MAP.get(code, 'model_unavailable')) from None
        except (error.URLError, OSError, ValueError):
            return {'state': 'queued', 'transient': True}

    def decide(self, snapshot: dict, role: str) -> Decision:
        if not isinstance(self.owner_open_id, str):
            raise ModelError('model_unavailable')
        request_id, content_hash = remote_identity(role, snapshot, self.settings,
                                                    self.owner_open_id, self.session_id)
        bind_log_context(session_id=self.session_id, request_id=request_id)
        metadata = {'client': 'adviser', 'owner_open_id': self.owner_open_id}
        if self.session_id is not None:
            metadata['session_id'] = self.session_id
        body = {'schema_version': 1, 'request_id': request_id, 'content_hash': content_hash,
                'backend': self.settings.remote_backend, 'model': None,
                'system': role, 'input': snapshot, 'output': self.settings.decision_output,
                'deadline_seconds': int(self.settings.model_timeout_seconds),
                'metadata': metadata}
        deadline = time.monotonic() + self.settings.model_timeout_seconds + 2.0
        started = time.monotonic()
        submit_started = time.monotonic()
        task = self._submit(body)
        advisor_submit_ms = int((time.monotonic() - submit_started) * 1000)
        expired_once = False
        LOG.info('gateway submit: request_id=%s backend=%s state=%s',
                 request_id, self.settings.remote_backend, task.get('state'))
        try:
            while True:
                if self.stop_event.is_set():
                    self._cancel_quietly(request_id)
                    raise ModelError('model_stopped')
                state = task.get('state')
                if state == 'succeeded':
                    result = task.get('result') or {}
                    timings = self._advisor_timings(result.get('timings') or {}, started,
                                                    advisor_submit_ms, task, time.time())
                    self.metadata = {'remote_timings': timings} if timings else {}
                    LOG.info('gateway done: request_id=%s end_to_end_ms=%.0f timings=%s',
                             request_id, (time.monotonic() - started) * 1000, timings)
                    return Decision.parse(result.get('decision'))
                if state == 'failed':
                    timings = self._advisor_timings(task.get('timings') or {}, started,
                                                    advisor_submit_ms, task, time.time())
                    self.metadata = {'remote_timings': timings} if timings else {}
                    code = (task.get('error') or {}).get('code', 'server_error')
                    LOG.warning('gateway failed: request_id=%s code=%s', request_id, code)
                    raise ModelError(ERROR_MAP.get(code, 'model_unavailable'))
                if state == 'cancelled':
                    LOG.warning('gateway cancelled: request_id=%s', request_id)
                    raise ModelError('model_failed')
                if state == 'expired' and not expired_once:
                    expired_once = True  # Contract: expired ids rerun as new tasks.
                    LOG.warning('gateway expired, resubmitting: request_id=%s', request_id)
                    task = self._submit(body)
                    continue
                if time.monotonic() >= deadline:
                    LOG.warning('gateway deadline exceeded: request_id=%s', request_id)
                    raise ModelError('model_timeout')
                self.stop_event.wait(0.2)
                task = self._poll(request_id, body)
        finally:
            self.metadata.setdefault('remote_request_id', request_id)

    @staticmethod
    def _advisor_timings(gateway_timings: dict, started: float, advisor_submit_ms: int,
                         task: dict, observed_wall: float) -> dict:
        """Merge gateway stage timings with advisor-side junction points."""
        timings = dict(gateway_timings) if isinstance(gateway_timings, dict) else {}
        timings['end_to_end_ms'] = int((time.monotonic() - started) * 1000)
        timings['advisor_submit_ms'] = advisor_submit_ms
        finished_at = task.get('finished_at') if isinstance(task, dict) else None
        if isinstance(finished_at, str):
            try:
                finished_epoch = datetime.fromisoformat(finished_at).timestamp()
                timings['finish_gap_ms'] = max(0, int((observed_wall - finished_epoch) * 1000))
            except ValueError:
                pass
        return timings

    def _poll(self, request_id: str, body: dict) -> dict:
        try:
            return self._call('GET', f'/v1/inference-jobs/{request_id}', None)
        except error.HTTPError as exc:
            if exc.code == 404:
                exc.read()
                return self._submit(body)  # Lost before the gateway persisted it.
            try:
                payload = json.loads(exc.read() or b'{}')
                code = payload.get('error', {}).get('code', 'server_error')
            except ValueError:
                code = 'server_error'
            raise ModelError(ERROR_MAP.get(code, 'model_unavailable')) from None
        except (error.URLError, OSError, ValueError):
            return {'state': 'queued', 'transient': True}

    def _cancel_quietly(self, request_id: str):
        try:
            self._call('POST', f'/v1/inference-jobs/{request_id}/cancel', {})
        except (error.URLError, error.HTTPError, OSError, ValueError):
            pass  # The gateway retains the task; the client stopped consuming.

    def diagnostic_metadata(self) -> dict:
        return self.metadata

    def close(self):
        return None
