"""Unit tests for the official-site GitHub download stats puller."""
import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import fetch_download_stats as puller

RELEASES = [
    {
        'tag_name': 'gui-v0.1.0',
        'draft': False,
        'prerelease': False,
        'created_at': '2026-12-05T01:00:00Z',
        'published_at': '2026-12-05T01:20:11Z',
        'html_url': 'https://github.com/isaachan/meetingadvisor-client/releases/tag/gui-v0.1.0',
        'assets': [
            {'name': 'latest.json', 'download_count': 4},
            {
                'name': 'MeetingAdvisor-macos-arm64-v0.1.0.zip',
                'download_count': 2,
                'browser_download_url': (
                    'https://github.com/isaachan/meetingadvisor-client/releases/'
                    'download/gui-v0.1.0/MeetingAdvisor-macos-arm64-v0.1.0.zip'
                ),
            },
            {
                'name': 'MeetingAdvisor-windows-x64-v0.1.0.exe',
                'download_count': 1,
                'browser_download_url': (
                    'https://github.com/isaachan/meetingadvisor-client/releases/'
                    'download/gui-v0.1.0/MeetingAdvisor-windows-x64-v0.1.0.exe'
                ),
            },
            {'name': 'checksums.txt', 'download_count': 99},
        ],
    },
    {
        'tag_name': 'gui-v0.2.0-rc',
        'draft': False,
        'prerelease': True,
        'created_at': '2026-12-06T01:00:00Z',
        'assets': [
            {'name': 'MeetingAdvisor-macos-arm64-v0.2.0.zip', 'download_count': 100},
        ],
    },
    {
        'tag_name': 'gui-v0.2.0',
        'draft': True,
        'prerelease': False,
        'created_at': '2026-12-07T01:00:00Z',
        'assets': [
            {'name': 'MeetingAdvisor-windows-x64-v0.2.0.exe', 'download_count': 100},
        ],
    },
]

STABLE_V2 = {
    'tag_name': 'gui-v0.2.0',
    'draft': False,
    'prerelease': False,
    'created_at': '2026-12-07T01:00:00Z',
    'published_at': '2026-12-07T01:20:11Z',
    'html_url': 'https://github.com/isaachan/meetingadvisor-client/releases/tag/gui-v0.2.0',
    'assets': [
        {
            'name': 'MeetingAdvisor-macos-arm64-v0.2.0.zip',
            'download_count': 10,
            'browser_download_url': (
                'https://github.com/isaachan/meetingadvisor-client/releases/'
                'download/gui-v0.2.0/MeetingAdvisor-macos-arm64-v0.2.0.zip'
            ),
        },
        {
            'name': 'MeetingAdvisor-windows-x64-v0.2.0.exe',
            'download_count': 20,
            'browser_download_url': (
                'https://github.com/isaachan/meetingadvisor-client/releases/'
                'download/gui-v0.2.0/MeetingAdvisor-windows-x64-v0.2.0.exe'
            ),
        },
    ],
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        route = self.server.routes.get(self.path)
        self.server.auth_headers.append(self.headers.get('Authorization'))
        if route is None:
            status, body, link = 404, b'not found', None
        else:
            status, body, link = route
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        if link:
            self.send_header('Link', link)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


class DownloadStatsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / 'downloads.json'
        self.token = Path(self.tmp.name) / 'github-token'
        self.token.write_text('secret\n')

    def serve(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.routes = {}
        server.auth_headers = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        return server, f'http://127.0.0.1:{server.server_address[1]}'

    @staticmethod
    def opener():
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def test_summarize_counts_only_stable_installers(self):
        payload = puller.summarize(RELEASES)
        self.assertEqual(payload['schema'], 1)
        self.assertEqual(payload['downloads'], 3)
        self.assertTrue(payload['generated_at'].endswith('Z'))
        release = payload['release']
        self.assertEqual(release['version'], '0.1.0')
        self.assertEqual(release['tag'], 'gui-v0.1.0')
        self.assertEqual(release['published_at'], '2026-12-05T01:20:11Z')
        self.assertEqual(release['notes_url'], RELEASES[0]['html_url'])
        self.assertEqual(
            release['assets']['macos-arm64']['url'],
            RELEASES[0]['assets'][1]['browser_download_url'],
        )
        self.assertEqual(
            release['assets']['windows-x64']['name'],
            'MeetingAdvisor-windows-x64-v0.1.0.exe',
        )

    def test_latest_stable_release_ignores_prerelease_and_draft(self):
        payload = puller.summarize([STABLE_V2, *RELEASES])
        self.assertEqual(payload['release']['version'], '0.2.0')
        self.assertEqual(payload['downloads'], 33)
        self.assertEqual(
            payload['release']['assets']['macos-arm64']['url'],
            STABLE_V2['assets'][0]['browser_download_url'],
        )

    def test_release_omits_missing_platform(self):
        release = {
            **RELEASES[0],
            'assets': [RELEASES[0]['assets'][1]],
        }
        payload = puller.summarize([release])
        self.assertEqual(set(payload['release']['assets']), {'macos-arm64'})

    def test_no_stable_release_omits_release(self):
        payload = puller.summarize(RELEASES[1:])
        self.assertNotIn('release', payload)
        self.assertEqual(payload['downloads'], 0)

    def test_release_rejects_invalid_download_url(self):
        release = {
            **RELEASES[0],
            'assets': [{
                'name': 'MeetingAdvisor-macos-arm64-v0.1.0.zip',
                'download_count': 0,
                'browser_download_url': 'https://example.com/client.zip',
            }],
        }
        with self.assertRaisesRegex(ValueError, 'download URL'):
            puller.summarize([release])

    def test_fetch_follows_link_and_sends_token(self):
        server, base = self.serve()
        server.routes = {
            '/releases': (200, [RELEASES[0]], f'<{base}/releases?page=2>; rel="next"'),
            '/releases?page=2': (200, [RELEASES[1]], None),
        }
        releases = puller.fetch_releases(
            f'{base}/releases', 'secret', opener=self.opener())
        self.assertEqual([r['tag_name'] for r in releases],
                         ['gui-v0.1.0', 'gui-v0.2.0-rc'])
        self.assertEqual(server.auth_headers, ['Bearer secret', 'Bearer secret'])

    def test_main_writes_payload(self):
        server, base = self.serve()
        server.routes['/releases'] = (200, RELEASES, None)
        env = {'no_proxy': '127.0.0.1', 'NO_PROXY': '127.0.0.1'}
        with patch.dict(os.environ, env, clear=False):
            code = puller.main([
                '--api-url', f'{base}/releases',
                '--token-file', str(self.token),
                '--output', str(self.output),
            ])
        self.assertEqual(code, 0)
        payload = json.loads(self.output.read_text())
        self.assertEqual(payload['downloads'], 3)
        self.assertEqual(payload['release']['version'], '0.1.0')
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o644)

    def test_failure_keeps_previous_file(self):
        self.output.write_text('{"old":true}\n')
        server, base = self.serve()
        server.routes['/releases'] = (403, b'rate limited', None)
        code = puller.main([
            '--api-url', f'{base}/releases',
            '--token-file', str(self.token),
            '--output', str(self.output),
        ])
        self.assertEqual(code, 1)
        self.assertEqual(self.output.read_text(), '{"old":true}\n')

    def test_rejects_invalid_download_count(self):
        broken = [{
            'draft': False,
            'prerelease': False,
            'assets': [{'name': 'MeetingAdvisor-macos-arm64-v1.zip'}],
        }]
        with self.assertRaisesRegex(ValueError, 'download_count'):
            puller.summarize(broken)

    def test_missing_token_fails_without_touching_output(self):
        self.output.write_text('{"old":true}\n')
        with patch.dict(os.environ, {}, clear=True):
            code = puller.main([
                '--api-url', 'http://127.0.0.1:1/releases',
                '--output', str(self.output),
            ])
        self.assertEqual(code, 1)
        self.assertEqual(self.output.read_text(), '{"old":true}\n')


if __name__ == '__main__':
    unittest.main()
