"""Live log-platform rehearsal with the real Vector and OpenObserve binaries.

Linux only (Vector's file source is flaky on macOS FSEvents); skipped unless
both binaries are on PATH or VECTOR_BIN / OPENOBSERVE_BIN point at them.
On a Mac use scripts/logs-rehearsal.sh, which runs the same stack in Docker.
Exercised against the real programs: the launcher's rendering, ``vector test``,
the array framing OpenObserve expects, routes under ``ZO_BASE_URI``, the
ingestion age limit, exactly-once delivery across a copytruncate rotation,
the result-cache bypass, and the admin-site bundle against the real search API.
"""
import base64
import datetime
import io
import json
import os
import re
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from urllib import error, request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'admin-site' / 'src'))

OPENOBSERVE = os.environ.get('OPENOBSERVE_BIN') or shutil.which('openobserve')
VECTOR = os.environ.get('VECTOR_BIN') or shutil.which('vector')
SID = 's-' + 'd' * 32
OTHER = 's-' + 'e' * 32
USER, PASSWORD = 'live@example.com', 'Livepw1!'
OPENER = request.build_opener(request.ProxyHandler({})).open


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def wait_for(url, timeout=60, auth=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            req = request.Request(url)
            if auth:
                req.add_header('Authorization', auth)
            with OPENER(req, timeout=3) as response:
                if response.status == 200:
                    return response.read()
        except (error.URLError, OSError, ValueError):
            pass
        time.sleep(0.5)
    raise AssertionError(f'{url} not ready after {timeout}s')


def json_line(**fields):
    body = {'@timestamp': datetime.datetime.now(datetime.UTC).isoformat(timespec='microseconds').replace('+00:00', 'Z'),
            'level': 'info', 'service': 'advisor', 'logger': 'live', 'pid': os.getpid(),
            'thread': 'MainThread', **fields}
    return json.dumps(body, ensure_ascii=False) + '\n'


@unittest.skipUnless(sys.platform == 'linux' and OPENOBSERVE and VECTOR,
                     'linux with vector and openobserve binaries is required')
class LiveLogPlatformTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        for name, source in (('openobserve', OPENOBSERVE), ('vector', VECTOR)):
            shutil.copy2(source, self.bin / name)
        self.port, self.grpc, self.api = free_port(), free_port(), free_port()
        (self.home / 'logs').mkdir()
        (self.home / 'platform.env').write_text(
            f"export OPENOBSERVE_ROOT_EMAIL='{USER}'\n"
            f"export OPENOBSERVE_ROOT_PASSWORD='{PASSWORD}'\n"
            "export PUBLIC_BASE_URL='http://127.0.0.1'\n")
        self.env = dict(os.environ, LOG_PLATFORM_DATA_DIR=str(self.home),
                        LOG_PLATFORM_ENV_FILE=str(self.home / 'platform.env'),
                        LOG_PLATFORM_BIN_DIR=str(self.bin), ZO_HTTP_PORT=str(self.port),
                        ZO_GRPC_PORT=str(self.grpc), OPENOBSERVE_URL=f'http://127.0.0.1:{self.port}/logs',
                        VECTOR_API_ADDR=f'127.0.0.1:{self.api}')
        self.token = 'Basic ' + base64.b64encode(f'{USER}:{PASSWORD}'.encode()).decode()
        self.processes = []
        self.base = f'http://127.0.0.1:{self.port}/logs'

    def tearDown(self):
        for process in self.processes:
            process.terminate()
        for process in self.processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()

    def start(self, component):
        log = open(self.home / f'{component}.out', 'wb')
        self.addCleanup(log.close)
        process = subprocess.Popen(['/bin/bash', str(ROOT / 'scripts' / 'logs-run.sh'), component],
                                   env=self.env, stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT))
        self.processes.append(process)
        return process

    def search(self, sql):
        now = int(time.time() * 1e6)
        body = {'query': {'sql': sql, 'start_time': now - 3600 * 10**6, 'end_time': now + 3600 * 10**6,
                          'from': 0, 'size': 1000}, 'search_type': 'download'}
        req = request.Request(f'{self.base}/api/default/_search?use_cache=false',
                              data=json.dumps(body).encode(), method='POST',
                              headers={'Content-Type': 'application/json', 'Authorization': self.token})
        with OPENER(req, timeout=30) as response:
            return json.load(response)['hits']

    def eventually(self, probe, timeout=40):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = probe()
                if last:
                    return last
            except (error.URLError, OSError, ValueError, KeyError):
                pass
            time.sleep(1)
        logs = ''.join((self.home / f'{name}.out').read_text(errors='replace')[-1500:]
                       for name in ('openobserve', 'vector') if (self.home / f'{name}.out').exists())
        checkpoints = self.home / 'vector' / 'app_logs' / 'checkpoints.json'
        if checkpoints.exists():
            logs += '\n--- checkpoints ---\n' + checkpoints.read_text()
        oo = self.home / 'openobserve.out'
        logs += '\n--- _json requests seen by openobserve: ' + str(
            oo.read_text(errors='replace').count('_json')) if oo.exists() else ''
        logs += '\n--- vector buffer: ' + str([(f.name, f.stat().st_size) for f in (self.home / 'vector' / 'buffer').rglob('*') if f.is_file()])
        logs += '\n--- log files: ' + str([(f.name, f.stat().st_size) for f in (self.home / 'logs').iterdir()])
        self.fail(f'condition not met within {timeout}s; last={last!r}\n--- process logs ---\n{logs}')

    def append(self, name, text):
        with open(self.home / 'logs' / name, 'a', encoding='utf-8') as handle:
            handle.write(text)

    def test_platform_end_to_end(self):
        self.start('openobserve')
        wait_for(f'{self.base}/healthz')

        self.append('advisor.log', json_line(message=f'ingest start: session={SID}', session_id=SID, source='loopback'))
        self.append('advisor.log', json_line(message='gateway submit: request_id=rm_live', session_id=SID, request_id='rm_live'))
        self.append('advisor.log', json_line(message='admin config changed', level='warning'))
        self.append('stt.log', json_line(service='stt-server', message=f'stt final: source_id={SID}:loopback text="预算"'))
        self.append('stt.log', '2026-12-01 11:40:00 WARN sherpa-onnx: native warning line\n')
        old = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=80)
        self.append('advisor.log', json_line(**{'@timestamp': old.isoformat(timespec='microseconds').replace('+00:00', 'Z')},
                                             message='too old for ZO_INGEST_ALLOWED_UPTO', session_id=SID))
        self.start('vector')
        wait_for(f'http://127.0.0.1:{self.api}/health')

        rendered = self.home / 'vector' / 'vector.toml'
        self.assertEqual(rendered.stat().st_mode & 0o777, 0o600)
        code = '\n'.join(line for line in rendered.read_text().splitlines() if not line.startswith('#'))
        self.assertIsNone(re.search(r'@[A-Z_]+@', code))
        unit = subprocess.run([str(self.bin / 'vector'), 'test', str(rendered),
                               str(ROOT / 'scripts' / 'logs' / 'vector.test.toml')],
                              capture_output=True, text=True, timeout=120, env=self.env)
        self.assertEqual(unit.returncode, 0, unit.stdout + unit.stderr)

        rows = self.eventually(lambda: self.search('SELECT service, message, session_id FROM app_logs') or None)
        by_service = {}
        for row in rows:
            by_service.setdefault(row.get('service'), []).append(row['message'])
        self.assertEqual(sorted(by_service), ['advisor', 'stt-server'])
        self.assertEqual(len(by_service['stt-server']), 2)
        self.assertIn('2026-12-01 11:40:00 WARN sherpa-onnx: native warning line', by_service['stt-server'])
        self.assertFalse(any('too old' in message for message in by_service['advisor']))
        stamped = self.search(f"SELECT _timestamp, session_id, request_id, level FROM app_logs "
                              f"WHERE session_id = '{SID}' ORDER BY _timestamp")
        self.assertEqual([row['request_id'] for row in stamped if row.get('request_id')], ['rm_live'])
        self.assertEqual(sorted(row['level'] for row in stamped), ['info', 'info', 'info'])

        rows = self.search('SELECT service, level, message, session_id FROM app_logs '
                           "WHERE level IN ('warning', 'error') AND (session_id IS NULL OR session_id != '" + SID + "')")
        self.assertEqual([row['message'] for row in rows], ['admin config changed'])

    def test_bundle_and_cache_bypass(self):
        from admin_site.logbundle import SessionLogBundles
        from admin_site.openobserve import OpenObserveClient
        self.start('openobserve')
        wait_for(f'{self.base}/healthz')
        self.append('advisor.log', json_line(message=f'ingest start: session={SID}', session_id=SID))
        self.append('gateway.log', json_line(service='llm-gateway', message='execution start: request_id=rm_1',
                                             session_id=SID, request_id='rm_1'))
        self.start('vector')
        wait_for(f'http://127.0.0.1:{self.api}/health')
        self.eventually(lambda: self.search(f"SELECT message FROM app_logs WHERE session_id = '{SID}'") or None)

        class Advisor:
            def admin_sessions(self):
                now = time.time()
                return {'sessions': [{'session_id': SID, 'meeting_no': '952930521', 'title': 'live',
                                      'phase': 'ended', 'started_at': now - 600, 'ended_at': now}]}

            def admin_session_transcript(self, session_id):
                return {'records': [{'type': 'human', 'text': '预算'}]}

            def admin_session_timings(self, session_id):
                return {'jobs': []}

        client = OpenObserveClient(self.base, user=USER, password=PASSWORD)
        bundles = SessionLogBundles(client, Advisor())
        with zipfile.ZipFile(io.BytesIO(bundles.build(SID)[1])) as archive:
            self.assertEqual(archive.namelist(),
                             ['README.txt', 'meta.json', 'transcript.json', 'timings.json',
                              'advisor.log', 'llm-gateway.log', 'all.jsonl'])
            self.assertEqual(archive.read('advisor.log').decode().count('\n'), 1)

        self.append('advisor.log', json_line(message=f'ingest progress: session={SID}', session_id=SID))
        rows = self.eventually(lambda: (lambda found: found if len(found) == 3 else None)(
            self.search(f"SELECT message FROM app_logs WHERE session_id = '{SID}' ORDER BY _timestamp")) or None)
        self.assertEqual(len({row['message'] for row in rows}), 3)
        with zipfile.ZipFile(io.BytesIO(bundles.build(SID)[1])) as archive:
            meta = json.loads(archive.read('meta.json'))
        self.assertEqual((meta['counts']['advisor'], meta['counts']['llm-gateway'], meta['truncated']), (2, 1, False))
        self.check_copytruncate_rotation()

    def check_copytruncate_rotation(self):
        """logrotate copytruncate: every later line exactly once."""
        active = self.home / 'logs' / 'advisor.log'
        shutil.copy2(active, self.home / 'logs' / 'advisor.log.1')
        with open(active, 'w', encoding='utf-8'):
            pass
        time.sleep(1)
        for index in range(3):
            self.append('advisor.log', json_line(message=f'after rotation {index}', session_id=SID))
            time.sleep(2)
        rows = self.eventually(lambda: (lambda found: found if len(found) == 6 else None)(
            self.search(f"SELECT message FROM app_logs WHERE session_id = '{SID}' ORDER BY _timestamp")) or None)
        self.assertEqual(sorted(row['message'] for row in rows[-3:]), ['after rotation 0', 'after rotation 1', 'after rotation 2'])


if __name__ == '__main__':
    unittest.main()
