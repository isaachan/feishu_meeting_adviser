"""Front-end URL resolution tests for subpath deployments."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import unittest

INDEX = (Path(__file__).resolve().parents[1]
         / 'src' / 'prompt_studio' / 'static' / 'index.html')

NODE_SCRIPT = r"""
const fs = require('fs');
const html = fs.readFileSync(process.env.HTML_PATH, 'utf8');
const start = html.indexOf('function apiUrl(path) {');
if (start < 0) throw new Error('apiUrl not found');
const end = html.indexOf('\n}', start) + 2;
globalThis.document = {baseURI: process.env.BASE_URI};
eval(html.slice(start, end) + '; globalThis.apiUrl = apiUrl;');
process.stdout.write(apiUrl(process.env.API_PATH).href);
"""


@unittest.skipUnless(shutil.which('node'), 'node is required for front-end test')
class FrontendApiUrlTests(unittest.TestCase):
    def resolve(self, base_uri: str, api_path: str) -> str:
        env = dict(os.environ, HTML_PATH=str(INDEX), BASE_URI=base_uri,
                   API_PATH=api_path)
        result = subprocess.run(
            [shutil.which('node') or 'node', '-e', NODE_SCRIPT],
            capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_root_deployment_keeps_api_at_root(self):
        self.assertEqual(
            self.resolve('http://127.0.0.1:8765/', '/api/config'),
            'http://127.0.0.1:8765/api/config')

    def test_subpath_deployment_prefixes_api(self):
        self.assertEqual(
            self.resolve('http://meeting-advisor.nioint.com/prompt-studio/',
                         '/api/config'),
            'http://meeting-advisor.nioint.com/prompt-studio/api/config')

    def test_api_uses_the_resolved_url(self):
        html = INDEX.read_text(encoding='utf-8')
        self.assertIn('fetch(apiUrl(path), options)', html)


class ThemeToggleTests(unittest.TestCase):
    def setUp(self):
        self.html = INDEX.read_text(encoding='utf-8')

    def test_header_offers_auto_dark_light(self):
        self.assertIn('id="theme"', self.html)
        for choice in ('auto', 'dark', 'light'):
            self.assertIn(f'<option value="{choice}">{choice}</option>', self.html)

    def test_light_theme_overrides_palette(self):
        self.assertIn(':root[data-theme="light"]', self.html)

    def test_theme_persisted_and_applied(self):
        for name in ('resolvedTheme', 'applyTheme', 'saveTheme', 'loadTheme'):
            self.assertIn(f'function {name}(', self.html)
        self.assertIn("localStorage.setItem(THEME_KEY", self.html)
        self.assertIn('document.documentElement.dataset.theme', self.html)

    def test_auto_tracks_system_preference(self):
        self.assertIn('prefers-color-scheme: light', self.html)
        self.assertIn("addEventListener('change'", self.html)


if __name__ == '__main__':
    unittest.main()
