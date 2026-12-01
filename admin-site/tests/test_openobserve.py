"""OpenObserve search client: request shape, paging inputs and error mapping."""
import base64
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from admin_site.openobserve import OpenObserveClient, OpenObserveError


class StubOpenObserve(BaseHTTPRequestHandler):
    calls = []
    respond = None

    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        type(self).calls.append((self.path, self.headers.get('Authorization'),
                                 json.loads(self.rfile.read(length) or b'{}')))
        status, payload = type(self).respond
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class OpenObserveClientTests(unittest.TestCase):
    def setUp(self):
        handler = type('Handler', (StubOpenObserve,), {'calls': [], 'respond': (200, {'hits': [], 'total': 0})})
        self.calls = handler.calls
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.client = OpenObserveClient(
            f'http://127.0.0.1:{self.server.server_address[1]}', org='ops',
            user='logs@example.com', password='s3cret')

    def test_search_posts_sql_time_range_and_page_bypassing_the_cache(self):
        self.server.RequestHandlerClass.respond = (200, {'hits': [{'message': 'a'}], 'total': 1})
        hits, total = self.client.search('SELECT * FROM app_logs', 1_000, 2_000,
                                         size=500, offset=1500)
        self.assertEqual((hits, total), ([{'message': 'a'}], 1))
        path, authorization, body = self.calls[-1]
        self.assertEqual(path, '/api/ops/_search?use_cache=false')
        expected = base64.b64encode(b'logs@example.com:s3cret').decode()
        self.assertEqual(authorization, 'Basic ' + expected)
        self.assertEqual(body, {'query': {'sql': 'SELECT * FROM app_logs', 'start_time': 1_000,
                                          'end_time': 2_000, 'from': 1500, 'size': 500},
                                'search_type': 'download'})

    def test_openobserve_error_details_are_preserved(self):
        self.server.RequestHandlerClass.respond = (
            400, {'code': 20004, 'message': "unknown field 'session_id'"})
        with self.assertRaises(OpenObserveError) as caught:
            self.client.search('SELECT * FROM app_logs', 0, 1)
        self.assertEqual((caught.exception.status, caught.exception.code,
                          caught.exception.message), (400, 20004, "unknown field 'session_id'"))

    def test_unreachable_platform_is_a_502_error(self):
        client = OpenObserveClient('http://127.0.0.1:9', user='a', password='b', timeout=1)
        with self.assertRaises(OpenObserveError) as caught:
            client.search('SELECT * FROM app_logs', 0, 1)
        self.assertEqual((caught.exception.status, caught.exception.code),
                         (502, 'openobserve_unreachable'))


if __name__ == '__main__':
    unittest.main()
