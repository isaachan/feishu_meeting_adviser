from collections import Counter
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from prompt_studio import replay
from prompt_studio.ingest import IngestError
from prompt_studio.replay import ReplayError, ReplayRun, ReplayTimeout


def make_run(**options):
    stack = SimpleNamespace(config=SimpleNamespace(owner='ou_test'),
                            data_dir=Path('/tmp/prompt-studio-replay-test'))
    return ReplayRun(stack, None, mode='paced', keepalive_s=999, **options)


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


if __name__ == '__main__':
    unittest.main()
