"""Runner state machine tests driven by a scripted ReplayRun."""
from __future__ import annotations

import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from prompt_studio.replay import ReplayCancelled, ReplayError
from prompt_studio.transcript import parse_text
from prompt_studio.web import Runner, WebError

SAMPLE = """会参谋 · 文字记录
会话 s-old · 会议 111111111 · 预算会
导出时间 2026/11/26 16:02:00 · 共 3 条

[2026/11/26 16:02:03] 本机: 我们过一下预算
[时间未知] LLM: 历史回复
[2026/11/26 16:02:10] 未识别: 我补充一点
"""


class FakeRun:
    """Blocks inside open()/send_paced until the test releases each gate."""

    instances: list['FakeRun'] = []

    def __init__(self, stack, transcript, *, owner=None, **_):
        self.run_id = 'run-fake'
        self.total_turns = len(transcript.human_turns)
        self.sent_turns = 0
        self.on_progress = None
        self.open_gate = threading.Event()
        self.send_gate = threading.Event()
        self.sending = threading.Event()
        self.finished = threading.Event()
        self.calls: list[str] = []
        self.cancelled = False
        self.failure: Exception | None = None
        self.on_send = None
        FakeRun.instances.append(self)

    def open(self):
        self.calls.append('open')
        self.open_gate.wait(5)
        return self

    def send_paced(self, paced_seconds):
        self.calls.append('send')
        if self.on_send is not None:
            self.on_send()
        self.sending.set()
        self.send_gate.wait(5)
        if self.failure is not None:
            raise self.failure
        if self.cancelled:
            raise ReplayCancelled('replay stopped')
        self.sent_turns = self.total_turns
        return SimpleNamespace(session_id='s-fake',
                               to_dict=lambda: {'session_id': 's-fake'})

    def pause(self):
        self.calls.append('pause')

    def resume(self):
        self.calls.append('resume')

    def stop(self):
        self.calls.append('stop')
        self.cancelled = True
        self.open_gate.set()
        self.send_gate.set()

    def close(self):
        self.calls.append('close')
        self.finished.set()


class RunnerTests(unittest.TestCase):
    def setUp(self):
        FakeRun.instances = []
        patcher = mock.patch('prompt_studio.web.ReplayRun', FakeRun)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.runner = Runner(None, 'ou_test')
        self.addCleanup(self.runner.shutdown)
        self.transcript = parse_text(SAMPLE)

    def start(self, **options) -> FakeRun:
        snapshot = self.runner.start(self.transcript, **options)
        self.assertEqual(snapshot['state'], 'opening')
        self.assertIs(snapshot['total_turns'], 2)
        return FakeRun.instances[-1]

    def reach_running(self, run: FakeRun):
        run.open_gate.set()
        self.assertTrue(run.sending.wait(5), run.calls)
        self.assertEqual(self.runner.snapshot()['state'], 'running')

    def assert_error(self, code: str, call):
        with self.assertRaises(WebError) as caught:
            call()
        self.assertEqual((caught.exception.status, caught.exception.code),
                         (409, code))

    def wait_finished(self, run: FakeRun):
        self.assertTrue(run.finished.wait(5), run.calls)
        self.runner._thread.join(5)
        self.assertFalse(self.runner._thread.is_alive(), run.calls)

    def test_snapshot_before_any_run(self):
        snapshot = self.runner.snapshot()
        self.assertEqual(snapshot['state'], 'idle')
        self.assertEqual((snapshot['sent_turns'], snapshot['total_turns']),
                         (0, 0))
        self.assertFalse(self.runner.active)
        self.runner.shutdown()

    def test_open_then_send_then_done(self):
        run = self.start()
        self.assertTrue(self.runner.active)
        self.assert_error('run_active', lambda: self.runner.start(self.transcript))
        self.assert_error('run_not_running', self.runner.pause)
        self.assert_error('run_not_paused', self.runner.resume)
        self.reach_running(run)
        snapshot = self.runner.snapshot()
        self.assertEqual((snapshot['sent_turns'], snapshot['total_turns']),
                         (0, 2))
        run.send_gate.set()
        self.wait_finished(run)
        snapshot = self.runner.snapshot()
        self.assertEqual(snapshot['state'], 'done')
        self.assertEqual(snapshot['result'], {'session_id': 's-fake'})
        self.assertEqual((snapshot['sent_turns'], snapshot['total_turns']),
                         (2, 2))
        self.assertEqual(run.calls, ['open', 'send', 'close'])
        self.assertFalse(self.runner.active)

    def test_pause_resume_and_stop(self):
        run = self.start()
        self.reach_running(run)
        self.assertEqual(self.runner.pause()['state'], 'paused')
        self.assertTrue(self.runner.active)
        self.assert_error('run_not_running', self.runner.pause)
        self.assertEqual(self.runner.resume()['state'], 'running')
        self.assert_error('run_not_paused', self.runner.resume)
        self.assertEqual(self.runner.stop()['state'], 'stopping')
        self.assert_error('run_active',
                          lambda: self.runner.start(self.transcript))
        self.assert_error('run_not_running', self.runner.pause)
        self.assert_error('run_not_paused', self.runner.resume)
        self.assert_error('run_not_active', self.runner.stop)
        self.wait_finished(run)
        snapshot = self.runner.snapshot()
        self.assertEqual(snapshot['state'], 'stopped')
        self.assertIsNone(snapshot['error'])
        self.assertIsNone(snapshot['result'])
        self.assertEqual(run.calls,
                         ['open', 'send', 'pause', 'resume', 'stop', 'close'])
        self.assertFalse(self.runner.active)

    def test_pause_is_a_no_op_once_every_line_is_sent(self):
        run = self.start()
        self.reach_running(run)
        run.sent_turns = run.total_turns
        self.assertEqual(self.runner.pause()['state'], 'running')
        self.assertNotIn('pause', run.calls)
        run.send_gate.set()
        self.wait_finished(run)
        self.assertEqual(self.runner.snapshot()['state'], 'done')

    def test_stop_during_opening_never_reaches_running(self):
        run = self.start()
        seen = []
        run.on_send = lambda: seen.append(self.runner.snapshot()['state'])
        self.assertEqual(self.runner.stop()['state'], 'stopping')
        self.assert_error('run_not_running', self.runner.pause)
        self.wait_finished(run)
        self.assertEqual(seen, ['stopping'])
        snapshot = self.runner.snapshot()
        self.assertEqual(snapshot['state'], 'stopped')
        self.assertIsNone(snapshot['error'])
        self.assertEqual((snapshot['sent_turns'], snapshot['total_turns']),
                         (0, 2))

    def test_failure_is_reported(self):
        run = self.start()
        self.reach_running(run)
        run.failure = ReplayError('advisor exited')
        run.send_gate.set()
        self.wait_finished(run)
        snapshot = self.runner.snapshot()
        self.assertEqual(snapshot['state'], 'error')
        self.assertEqual(snapshot['error'], 'ReplayError: advisor exited')

    def test_failure_after_stop_still_reports_stopped(self):
        run = self.start()
        self.reach_running(run)
        self.runner.stop()
        run.failure = ReplayError('advisor exited')
        run.send_gate.set()
        self.wait_finished(run)
        snapshot = self.runner.snapshot()
        self.assertEqual(snapshot['state'], 'stopped')
        self.assertEqual(snapshot['error'], 'ReplayError: advisor exited')

    def test_new_run_starts_after_stopped(self):
        first = self.start()
        self.reach_running(first)
        self.runner.stop()
        self.wait_finished(first)
        second = self.start(paced_seconds=0)
        self.reach_running(second)
        second.send_gate.set()
        self.wait_finished(second)
        snapshot = self.runner.snapshot()
        self.assertEqual(snapshot['state'], 'done')
        self.assertEqual(snapshot['paced_seconds'], 0)
        self.assertEqual(snapshot['run_id'], 'run-fake')

    def test_shutdown_cancels_a_live_run(self):
        run = self.start()
        self.reach_running(run)
        self.runner.shutdown()
        snapshot = self.runner.snapshot()
        self.assertEqual(snapshot['state'], 'stopped')
        self.assertFalse(self.runner.active)
        self.runner.shutdown()


if __name__ == '__main__':
    unittest.main()
