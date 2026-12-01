"""GET /api/sessions/<id>/logs.zip: session log bundle downloads through admin-site."""
import io
import json
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from admin_site.advisor_client import AdvisorAdminClient
from admin_site.logbundle import SessionLogBundles
from admin_site.openobserve import OpenObserveClient

from test_server import AdminSiteBase

SID = 's-1'


class StubOpenObserve(BaseHTTPRequestHandler):
    calls = []
    respond = (200, [{'_timestamp': 1762800100000000, 'service': 'advisor', 'level': 'info',
                      'message': 'ingest start: session=' + SID, 'session_id': SID}])

    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        type(self).calls.append(json.loads(self.rfile.read(length) or b'{}'))
        status, hits = type(self).respond
        body = json.dumps({'hits': hits, 'total': len(hits)} if status == 200
                          else {'code': 500, 'message': 'boom'}).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LogBundleRouteTests(AdminSiteBase):
    def setUp(self):
        super().setUp()
        handler = type('Handler', (StubOpenObserve,), {'calls': []})
        self.oo_calls = handler.calls
        self.oo = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=self.oo.serve_forever, daemon=True).start()
        self.addCleanup(self.oo.shutdown)
        self.addCleanup(self.oo.server_close)
        self.server.log_bundles = SessionLogBundles(
            OpenObserveClient(f'http://127.0.0.1:{self.oo.server_address[1]}',
                              user='logs@example.com', password='pw'),
            AdvisorAdminClient(f'http://127.0.0.1:{self.stub_port}'))

    def download(self, suffix=''):
        with self.open(self.url(f'/api/sessions/{SID}/logs.zip{suffix}')) as response:
            return response.status, dict(response.headers), response.read()

    def test_login_required(self):
        status, _, _, _ = self.raw(f'/api/sessions/{SID}/logs.zip')
        self.assertEqual(status, 401)

    def test_bundle_downloads_as_a_zip_with_all_services(self):
        status, headers, body = self.download()
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'application/zip')
        self.assertRegex(headers['Content-Disposition'], rf'attachment; filename="session-{SID}-logs-\d{{8}}-\d{{6}}.zip"')
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            self.assertIn('advisor.log', archive.namelist())
            self.assertIn('transcript.json', archive.namelist())
            self.assertIn('ingest start: session=' + SID, archive.read('advisor.log').decode())
            meta = json.loads(archive.read('meta.json'))
        self.assertEqual(meta['session']['title'], '周会')
        self.assertEqual(len(self.oo_calls), 2)
        self.assertIn(f"session_id = '{SID}'", self.oo_calls[0]['query']['sql'])
        self.assertEqual(self.oo_calls[0]['search_type'], 'download')
        self.assertIn("level IN ('warning', 'error')", self.oo_calls[1]['query']['sql'])

    def test_window_flag_widens_the_context_query(self):
        status, _, _ = self.download('?window=1')
        self.assertEqual(status, 200)
        self.assertNotIn("level IN ('warning', 'error')", self.oo_calls[1]['query']['sql'])

    def test_unknown_or_malformed_session_is_404(self):
        self.assertEqual(self.get_error('/api/sessions/s-nope/logs.zip')[0], 404)
        self.assertEqual(self.get_error('/api/sessions/s-1%27%20OR%201%3D1/logs.zip')[0], 404)
        self.assertEqual(self.oo_calls, [])

    def test_platform_failure_is_502_with_reason(self):
        self.oo.RequestHandlerClass.respond = (500, [])
        status, body = self.get_error(f'/api/sessions/{SID}/logs.zip')
        self.assertEqual(status, 502)
        self.assertEqual(body['error']['code'], 500)


class LogBundleUnconfiguredTests(AdminSiteBase):
    def test_without_platform_credentials_the_route_explains_503(self):
        status, body = self.get_error(f'/api/sessions/{SID}/logs.zip')
        self.assertEqual(status, 503)
        self.assertEqual(body['error']['code'], 'logs_platform_unconfigured')


if __name__ == '__main__':
    unittest.main()
