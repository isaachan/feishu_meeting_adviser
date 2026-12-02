import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from recorder.audio.macos_mute import MacFeishuMuteDetector, ensure_helper_binary


class MacMuteDetectorTests(unittest.TestCase):
    def setUp(self):
        self.now = [10.0]
        self.detector = MacFeishuMuteDetector(clock=lambda: self.now[0], stale_after=2.0)

    def test_requires_two_readings_and_closes_immediately_on_change(self):
        detector = self.detector
        detector.apply(False, 'meeting_button', '关闭麦克风', True)
        self.assertFalse(detector.get_state()['known'])
        detector.apply(False, 'meeting_button', '关闭麦克风', True)
        self.assertEqual((detector.get_state()['known'], detector.get_state()['muted']),
                         (True, False))
        detector.apply(True, 'meeting_button', '打开麦克风', True)
        self.assertFalse(detector.get_state()['known'])
        detector.apply(True, 'meeting_button', '打开麦克风', True)
        self.assertEqual((detector.get_state()['known'], detector.get_state()['muted']),
                         (True, True))

    def test_source_change_keeps_confirmed_mute_value(self):
        detector = self.detector
        detector.apply(False, 'meeting_button', '关闭麦克风', True)
        detector.apply(False, 'meeting_button', '关闭麦克风', True)
        self.assertEqual((detector.get_state()['known'], detector.get_state()['muted']),
                         (True, False))
        detector.apply(False, 'toolbar', '关闭麦克风', True)
        self.assertEqual((detector.get_state()['known'], detector.get_state()['muted']),
                         (True, False))
        detector.apply(True, 'toolbar', '打开麦克风', True)
        self.assertFalse(detector.get_state()['known'])

    def test_unknown_resets_confirmation_and_stale_closes_gate(self):
        detector = self.detector
        detector.apply(False, 'meeting_button', '关闭麦克风', True)
        detector.apply(None, 'permission', '需要辅助功能权限', False)
        detector.apply(False, 'meeting_button', '关闭麦克风', True)
        self.assertFalse(detector.get_state()['known'])
        detector.apply(False, 'meeting_button', '关闭麦克风', True)
        self.now[0] += 2.1
        self.assertEqual(detector.get_state()['source'], 'stale')
        self.assertFalse(detector.get_state()['known'])

    def test_helper_stream_is_read_and_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            helper = Path(directory) / 'helper'
            helper.write_text(f'#!{sys.executable}\n'
                              'import json, time\n'
                              'while True:\n'
                              ' print(json.dumps({"muted": False, "source": "meeting_button", '
                              '"detail": "关闭麦克风", "in_meeting": True}), flush=True)\n'
                              ' time.sleep(0.05)\n')
            os.chmod(helper, 0o700)
            detector = MacFeishuMuteDetector(binary=helper)
            detector.start()
            try:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline and not detector.get_state()['known']:
                    time.sleep(0.01)
                self.assertFalse(detector.get_state()['muted'])
                proc = detector._proc
            finally:
                detector.stop()
            self.assertIsNotNone(proc)
            self.assertIsNotNone(proc.poll())

    @unittest.skipUnless(sys.platform == 'darwin', 'Swift helper requires macOS')
    def test_helper_prefers_mute_when_observations_conflict(self):
        binary = ensure_helper_binary()
        cases = [(('false', 'true'), 'true'),
                 (('true', 'false'), 'true'),
                 (('false', 'false'), 'false'),
                 (('false', 'unknown'), 'unknown'),
                 (('unknown', 'false'), 'false'),
                 (('unknown', 'unknown'), 'unknown')]
        for inputs, expected in cases:
            with self.subTest(inputs=inputs):
                output = subprocess.check_output(
                    [str(binary), '--check-decision', *inputs], text=True)
                self.assertEqual(output.strip(), expected)

    @unittest.skipUnless(sys.platform == 'darwin', 'Swift helper requires macOS')
    def test_helper_locates_shifted_toolbar_and_rejects_missing_anchor(self):
        binary = ensure_helper_binary()
        for kind, expected in [('muted', 'true'), ('open', 'false'),
                               ('no-camera', 'unknown')]:
            with self.subTest(kind=kind):
                output = subprocess.check_output(
                    [str(binary), '--check-toolbar', kind], text=True)
                self.assertEqual(output.strip(), expected)


if __name__ == '__main__':
    unittest.main()
