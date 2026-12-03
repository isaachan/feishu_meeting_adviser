from collections import Counter
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from prompt_studio import replay
from prompt_studio.ingest import IngestError
from prompt_studio.replay import (ReplayCancelled, ReplayError, ReplayRun,
                                  ReplayTimeout)


def make_run(**options):
    stack = SimpleNamespace(config=SimpleNamespace(owner='ou_test'),
                            data_dir=Path('/tmp/prompt-studio-replay-test'))
    return ReplayRun(stack, None, keepalive_s=999, **options)


class PumpWiringTests(unittest.TestCase):
    def test_wait_paced_pumps_ingest(self):
        run = make_run()
        calls = []
        run.ingest = SimpleNamespace(poll=lambda: calls.append(1) or 0)
        run._wait_paced(0.05)
        self.assertTrue(calls)

    def test_wait_captions_pumps_ingest(self):
        run = make_run(caption_timeout_s=0.05, poll_s=0.01)
        calls = []
        run.ingest = SimpleNamespace(poll=lambda: calls.append(1) or 0)
        with mock.patch.object(replay, 'read_records', return_value=[]):
            with self.assertRaises(ReplayTimeout):
                run._wait_captions(Counter({'missing': 1}))
        self.assertTrue(calls)

    def test_pump_surfaces_closed_connection(self):
        run = make_run()

        def closed():
            raise IngestError('ingest connection closed: gone')

        run.ingest = SimpleNamespace(poll=closed)
        with self.assertRaises(ReplayError) as caught:
            run._pump_ingest()
        self.assertIn('ingest connection lost', str(caught.exception))


class ProgressTests(unittest.TestCase):
    def test_progress_is_none_before_session(self):
        run = make_run()
        self.assertIsNone(run.progress())
        run.on_progress = lambda payload: self.fail('callback should not run')
        run._emit_progress()

    def test_emit_progress_publishes_partial_result(self):
        run = make_run()
        run.session_id = 'sess-1'
        seen = []
        run.on_progress = seen.append
        with mock.patch.object(run, '_current_result') as current:
            current.return_value.to_dict.return_value = {'session_id': 'sess-1'}
            run._emit_progress()
        self.assertEqual(seen, [{'session_id': 'sess-1'}])

    def test_progress_callback_errors_are_swallowed(self):
        run = make_run()
        run.session_id = 'sess-1'
        run.on_progress = mock.Mock(side_effect=RuntimeError('boom'))
        with mock.patch.object(run, '_current_result') as current:
            current.return_value.to_dict.return_value = {'session_id': 'sess-1'}
            run._emit_progress()
        run.on_progress.assert_called_once()


def background(target, *args):
    """Run target in a thread; returns (thread, errors) where errors collects
    any exception raised."""
    errors: list[BaseException] = []

    def wrapper():
        try:
            target(*args)
        except BaseException as exc:  # noqa: BLE001 - re-raised by the test
            errors.append(exc)

    thread = threading.Thread(target=wrapper, daemon=True)
    thread.start()
    return thread, errors


class ControlTests(unittest.TestCase):
    """pause() holds every wait loop; stop() cancels it."""

    def test_stop_cancels_wait_paced(self):
        run = make_run()
        run.ingest = SimpleNamespace(poll=lambda: 0)
        run.stop()
        with self.assertRaises(ReplayCancelled):
            run._wait_paced(10)

    def test_pause_freezes_wait_paced_until_resumed(self):
        run = make_run()
        ticks = []
        run.ingest = SimpleNamespace(poll=lambda: ticks.append(1) or 0)
        run.pause()
        thread, errors = background(run._wait_paced, 0.1)
        time.sleep(0.6)
        self.assertTrue(thread.is_alive(), 'paused wait must not finish')
        self.assertGreater(len(ticks), 1, 'paused wait must keep pumping')
        run.resume()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_stop_releases_a_paused_hold(self):
        run = make_run()
        run.ingest = SimpleNamespace(poll=lambda: 0)
        run.pause()
        thread, errors = background(run._wait_paced, 10)
        time.sleep(0.1)
        run.stop()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual([type(error) for error in errors], [ReplayCancelled])

    def test_stop_cancels_caption_and_settle_waits(self):
        run = make_run(caption_timeout_s=10, poll_s=0.01)
        run.ingest = SimpleNamespace(poll=lambda: 0)
        run._opened = True
        run.stop()
        with self.assertRaises(ReplayCancelled):
            run._wait_captions(Counter({'x': 1}))
        with self.assertRaises(ReplayCancelled):
            run.wait_settled()

    def test_send_paced_counts_lines_and_honours_pause(self):
        run = make_run(caption_timeout_s=0.05, poll_s=0.01)
        run._opened = True
        run.transcript = SimpleNamespace(
            human_turns=[SimpleNamespace(text=f'line {index}') for index in range(3)])
        sent = []
        run.ingest = SimpleNamespace(send_turn=lambda: sent.append(1),
                                     poll=lambda: 0, end=lambda: None)
        run.pause()
        thread, errors = background(run.send_paced, 0)
        time.sleep(0.2)
        self.assertEqual((len(sent), run.sent_turns, run.total_turns), (0, 0, 3))
        run.resume()
        thread.join(5)
        self.assertEqual((len(sent), run.sent_turns), (3, 3))
        self.assertEqual([type(error) for error in errors], [ReplayTimeout])

    def test_send_paced_rejects_a_closed_run(self):
        run = make_run()
        with self.assertRaises(ReplayError):
            run.send_paced(0)

    def test_stop_before_send_sends_nothing(self):
        run = make_run()
        run._opened = True
        run.transcript = SimpleNamespace(human_turns=[SimpleNamespace(text='x')])
        run.ingest = SimpleNamespace(send_turn=lambda: self.fail('must not send'))
        run.stop()
        with self.assertRaises(ReplayCancelled):
            run.send_paced(0)


if __name__ == '__main__':
    unittest.main()
