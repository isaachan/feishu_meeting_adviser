"""D4: /gui version gate against a real advisor process (integration bed)."""
import json
import tempfile
import unittest
from pathlib import Path
from urllib import error, request

from test_bed import TestBed

OPENER = request.build_opener(request.ProxyHandler({}))

MIN = '0.9.0'


class GuiVersionGateE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        policy = Path(cls.tmp.name) / 'pyproject.toml'
        policy.write_text('[tool.gui.release]\n'
                          f'min_supported = "{MIN}"\n', encoding='utf-8')
        cls.bed = TestBed(
            extra_advisor_args=('--gui-policy', str(policy))).start()
        cls.base = f'http://127.0.0.1:{cls.bed.ports["api"]}'

    @classmethod
    def tearDownClass(cls):
        cls.bed.stop()
        cls.tmp.cleanup()

    def call(self, path, *, method='GET', version=None, token=None):
        headers = {}
        if version is not None:
            headers['X-Client-Version'] = version
        if token is not None:
            headers['Authorization'] = 'Bearer ' + token
        req = request.Request(self.base + path, method=method, headers=headers,
                              data=b'{}' if method == 'POST' else None)
        try:
            with OPENER.open(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_old_and_missing_versions_are_rejected(self):
        for version in ('0.8.9', None, 'dev'):
            code, body = self.call('/gui/login/start', method='POST',
                                   version=version)
            self.assertEqual(code, 426, version)
            self.assertEqual(body['error']['code'], 'upgrade_required')
            self.assertEqual(body['error']['min_supported'], MIN)

    def test_gate_runs_before_bearer_auth(self):
        code, body = self.call('/gui/sessions', version='0.8.9', token='dt-x')
        self.assertEqual(code, 426)
        self.assertEqual(body['error']['code'], 'upgrade_required')

    def test_minimum_and_newer_are_allowed(self):
        for version in (MIN, '0.10.0'):
            code, body = self.call('/gui/login/start', method='POST',
                                   version=version)
            self.assertEqual(code, 200, version)
            self.assertTrue(body['login_url'].startswith('https://'))

    def test_non_gui_paths_are_not_gated(self):
        code, body = self.call('/healthz', version='0.1.0')
        self.assertEqual((code, body), (200, {'status': 'ok'}))


if __name__ == '__main__':
    unittest.main()
