"""Unit tests for the official-site public stats puller."""
import json
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import fetch_public_stats as puller

PAYLOAD = {
    'schema': 1,
    'generated_at': '2026-12-04T10:00:00Z',
    'meetings': 128,
    'minutes': 6420,
    'suggestions': 386,
}


class Handler(BaseHTTPRequestHandler):
    status = 200
    body = json.dumps(PAYLOAD).encode()

    def do_GET(self):
        self.send_response(self.status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, format, *args):
        pass


class PullerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / 'stats.json'

    def serve(self, *, status=200, body=None):
        Handler.status = status
        Handler.body = json.dumps(PAYLOAD).encode() if body is None else body
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        return f'http://127.0.0.1:{self.server.server_address[1]}/public-stats'

    def test_fetch_and_main_write_atomically(self):
        url = self.serve()
        self.assertEqual(puller.main(['--url', url, '--output', str(self.output)]), 0)
        self.assertEqual(json.loads(self.output.read_text()), PAYLOAD)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o644)

    def test_failure_keeps_previous_file(self):
        self.output.write_text('{"old":true}\n')
        url = self.serve(status=503, body=b'upstream unavailable')
        self.assertEqual(puller.main(['--url', url, '--output', str(self.output)]), 1)
        self.assertEqual(self.output.read_text(), '{"old":true}\n')

    def test_validation_rejects_extra_fields_and_bad_values(self):
        extra = dict(PAYLOAD, owner='ou_A')
        with self.assertRaisesRegex(ValueError, 'unexpected'):
            puller.validate(json.dumps(extra).encode())
        negative = dict(PAYLOAD, meetings=-1)
        with self.assertRaisesRegex(ValueError, 'meetings'):
            puller.validate(json.dumps(negative).encode())
        boolean = dict(PAYLOAD, suggestions=True)
        with self.assertRaisesRegex(ValueError, 'suggestions'):
            puller.validate(json.dumps(boolean).encode())
        bad_time = dict(PAYLOAD, generated_at='not-a-time')
        with self.assertRaisesRegex(ValueError, 'generated_at'):
            puller.validate(json.dumps(bad_time).encode())

    def test_fetch_rejects_oversize_response(self):
        url = self.serve(body=b'x' * (puller.MAX_PAYLOAD_BYTES + 1))
        with self.assertRaisesRegex(ValueError, 'size limit'):
            puller.fetch(url)

    def test_write_requires_existing_parent(self):
        with self.assertRaisesRegex(ValueError, 'does not exist'):
            puller.write_atomic(self.output.parent / 'missing' / 'stats.json', PAYLOAD)

    def test_write_failure_leaves_no_temporary_file(self):
        self.output.parent.chmod(0o500)
        self.addCleanup(self.output.parent.chmod, 0o700)
        with self.assertRaises(OSError):
            puller.write_atomic(self.output, PAYLOAD)
        self.assertEqual(list(self.output.parent.glob('.stats.*')), [])


if __name__ == '__main__':
    unittest.main()
