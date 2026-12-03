"""Web UI state: one replay at a time, driven by a background worker.

State machine: idle -> opening -> running <-> paused -> done; stop() moves
any live run (opening/running/paused) to stopping, and the worker reports
stopped once the advisor is down. done/stopped/error accept a fresh start.
"""
from __future__ import annotations

import threading

from .replay import DEFAULT_PACED_SECONDS, ReplayCancelled, ReplayRun
from .stack import Stack
from .transcript import Transcript

LIVE = ('opening', 'running', 'paused')
ACTIVE = LIVE + ('stopping',)


class WebError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message
        super().__init__(message)


class Runner:
    def __init__(self, stack: Stack, owner: str):
        self.stack = stack
        self.owner = owner
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._run: ReplayRun | None = None
        self._state = 'idle'
        self._paced_seconds = DEFAULT_PACED_SECONDS
        self._run_id: str | None = None
        self._session_id: str | None = None
        self._result: dict | None = None
        self._error: str | None = None
        self._sent_turns = 0
        self._total_turns = 0

    @property
    def active(self) -> bool:
        with self._lock:
            return self._state in ACTIVE

    @property
    def run_id(self) -> str | None:
        with self._lock:
            return self._run_id

    def start(self, transcript: Transcript,
              paced_seconds: float = DEFAULT_PACED_SECONDS) -> dict:
        with self._lock:
            if self._state in ACTIVE:
                raise WebError(409, 'run_active', '已有重放正在运行')
            run = ReplayRun(self.stack, transcript, owner=self.owner)
            run.on_progress = lambda payload: self._publish_progress(run, payload)
            self._run = run
            self._state = 'opening'
            self._paced_seconds = paced_seconds
            self._run_id = run.run_id
            self._session_id = None
            self._result = None
            self._error = None
            self._sent_turns = 0
            self._total_turns = run.total_turns
            self._thread = threading.Thread(
                target=self._worker, args=(run,), name='prompt-studio-run',
                daemon=True)
            snapshot = self._snapshot_locked()
            self._thread.start()
            return snapshot

    def pause(self) -> dict:
        """Hold the feed. Once every line is sent there is nothing to hold."""
        with self._lock:
            run = self._live_run('running', 'run_not_running', '重放未在运行')
            if run.sent_turns < run.total_turns:
                run.pause()
                self._state = 'paused'
            return self._snapshot_locked()

    def resume(self) -> dict:
        with self._lock:
            run = self._live_run('paused', 'run_not_paused', '重放未暂停')
            run.resume()
            self._state = 'running'
            return self._snapshot_locked()

    def stop(self) -> dict:
        with self._lock:
            run = self._run
            if run is None or self._state not in LIVE:
                raise WebError(409, 'run_not_active', '没有正在运行的重放')
            run.stop()
            self._state = 'stopping'
            return self._snapshot_locked()

    def snapshot(self) -> dict:
        with self._lock:
            return self._snapshot_locked()

    def shutdown(self, timeout: float = 5.0):
        """Server exit: cancel a live run and wait for the worker."""
        with self._lock:
            run, thread = self._run, self._thread
            if run is not None and self._state in LIVE:
                run.stop()
                self._state = 'stopping'
        if thread is not None:
            thread.join(timeout=timeout)

    def _live_run(self, state: str, code: str, message: str) -> ReplayRun:
        run = self._run
        if run is None or self._state != state:
            raise WebError(409, code, message)
        return run

    def _publish_progress(self, run: ReplayRun, payload: dict):
        with self._lock:
            if self._run is not run:
                return
            self._result = payload
            session_id = payload.get('session_id')
            if isinstance(session_id, str) and session_id:
                self._session_id = session_id

    def _settle(self, run: ReplayRun, state: str, *, result=None, error=None):
        """Record the outcome; a stop already in progress still wins."""
        with self._lock:
            if self._run is not run:
                return
            if result is not None:
                self._session_id = result.session_id
                self._result = result.to_dict()
            self._error = error
            if self._state in LIVE:
                self._state = state

    def _snapshot_locked(self) -> dict:
        run = self._run
        return {
            'state': self._state,
            'paced_seconds': self._paced_seconds,
            'run_id': self._run_id,
            'session_id': self._session_id,
            'sent_turns': run.sent_turns if run is not None else self._sent_turns,
            'total_turns': self._total_turns,
            'result': self._result,
            'error': self._error,
        }

    def _worker(self, run: ReplayRun):
        try:
            run.open()
            self._transition(run, 'opening', 'running')
            result = run.send_paced(self._paced_seconds)
            self._settle(run, 'done', result=result)
        except ReplayCancelled:
            self._settle(run, 'stopped')
        except BaseException as exc:  # noqa: BLE001 - surface to the UI
            self._settle(run, 'error', error=f'{type(exc).__name__}: {exc}')
        finally:
            try:
                run.close()
            except Exception:
                pass
            with self._lock:
                if self._run is run:
                    self._sent_turns = run.sent_turns
                    self._run = None
                    if self._state == 'stopping':
                        self._state = 'stopped'

    def _transition(self, run: ReplayRun, expected: str, state: str):
        with self._lock:
            if self._run is run and self._state == expected:
                self._state = state
