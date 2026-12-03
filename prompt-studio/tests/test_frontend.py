"""Front-end URL resolution and transport-bar tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

INDEX = (Path(__file__).resolve().parents[1]
         / 'src' / 'prompt_studio' / 'static' / 'index.html')

NODE = shutil.which('node') or 'node'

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

TRANSPORT_SCRIPT = r"""
const fs = require('fs');
const html = fs.readFileSync(process.env.HTML_PATH, 'utf8');
const start = html.indexOf('function transportState(run) {');
if (start < 0) throw new Error('transportState not found');
const end = html.indexOf('\n}', start) + 2;
eval(html.slice(start, end) + '; globalThis.transportState = transportState;');
const runs = JSON.parse(process.env.RUNS);
process.stdout.write(JSON.stringify(runs.map((run) => transportState(run))));
"""


@unittest.skipUnless(shutil.which('node'), 'node is required for front-end test')
class FrontendApiUrlTests(unittest.TestCase):
    def resolve(self, base_uri: str, api_path: str) -> str:
        env = dict(os.environ, HTML_PATH=str(INDEX), BASE_URI=base_uri,
                   API_PATH=api_path)
        result = subprocess.run(
            [NODE, '-e', NODE_SCRIPT],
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


@unittest.skipUnless(shutil.which('node'), 'node is required for front-end test')
class TransportStateTests(unittest.TestCase):
    """transportState() maps a /api/run snapshot onto the transport bar."""

    def view(self, **run) -> dict:
        env = dict(os.environ, HTML_PATH=str(INDEX), RUNS=json.dumps([run]))
        result = subprocess.run(
            [NODE, '-e', TRANSPORT_SCRIPT],
            capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)[0]

    def buttons(self, **run):
        view = self.view(**run)
        return view['play'], view['pause'], view['stop']

    def test_idle_offers_start_only(self):
        view = self.view(state='idle', sent_turns=0, total_turns=0)
        self.assertEqual(self.buttons(state='idle'), (True, False, False))
        self.assertEqual((view['playLabel'], view['progress'], view['pill']),
                         ('开始重放', '0/0 条', ''))
        self.assertFalse(view['active'])

    def test_running_offers_pause_and_stop(self):
        view = self.view(state='running', sent_turns=3, total_turns=12)
        self.assertEqual(self.buttons(state='running', sent_turns=3,
                                      total_turns=12), (False, True, True))
        self.assertEqual((view['percent'], view['progress'], view['pill']),
                         (25, '3/12 条', 'running'))
        self.assertTrue(view['active'])

    def test_running_after_the_last_line_waits_for_the_decision(self):
        view = self.view(state='running', sent_turns=12, total_turns=12)
        self.assertEqual(self.buttons(state='running', sent_turns=12,
                                      total_turns=12), (False, False, True))
        self.assertEqual((view['percent'], view['progress']),
                         (100, '12/12 条 · 等待决策中…'))

    def test_paused_offers_resume_and_stop(self):
        view = self.view(state='paused', sent_turns=5, total_turns=12)
        self.assertEqual(self.buttons(state='paused', sent_turns=5,
                                      total_turns=12), (True, False, True))
        self.assertEqual((view['playLabel'], view['pill']), ('继续', 'paused'))
        self.assertTrue(view['active'])

    def test_opening_offers_stop_and_stopping_offers_nothing(self):
        self.assertEqual(self.buttons(state='opening', sent_turns=0,
                                      total_turns=12), (False, False, True))
        view = self.view(state='stopping', sent_turns=5, total_turns=12)
        self.assertEqual(self.buttons(state='stopping', sent_turns=5,
                                      total_turns=12), (False, False, False))
        self.assertTrue(view['active'])

    def test_finished_states_offer_restart(self):
        for phase, pill in (('done', 'done'), ('stopped', ''), ('error', 'error')):
            with self.subTest(state=phase):
                view = self.view(state=phase, sent_turns=12, total_turns=12)
                self.assertEqual(self.buttons(state=phase, sent_turns=12,
                                              total_turns=12), (True, False, False))
                self.assertEqual((view['playLabel'], view['pill']),
                                 ('重新开始', pill))
                self.assertFalse(view['active'])


class TransportMarkupTests(unittest.TestCase):
    def setUp(self):
        self.html = INDEX.read_text(encoding='utf-8')

    def test_transport_buttons_replace_the_start_button(self):
        for name in ('play', 'pause', 'stop'):
            self.assertRegex(self.html, rf'<button id="{name}"[^>]*>\s*<svg')
        self.assertEqual(self.html.count('<svg'), 3)
        self.assertNotIn('id="start"', self.html)
        self.assertNotIn('>开始重放<', self.html)
        self.assertIn('id="progress-bar"', self.html)

    def test_transport_talks_to_the_run_api(self):
        self.assertIn('api(`/api/run/${action}`', self.html)
        for action in ('pause', 'stop', 'resume'):
            self.assertIn(f"controlRun('{action}')", self.html)
        self.assertIn("'/api/run/start'", self.html)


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
