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

GROUP_SCRIPT = r"""
const fs = require('fs');
const html = fs.readFileSync(process.env.HTML_PATH, 'utf8');
const start = html.indexOf('function groupByGeneration(result) {');
if (start < 0) throw new Error('groupByGeneration not found');
const end = html.indexOf('\n}', start) + 2;
eval(html.slice(start, end) + '; globalThis.groupByGeneration = groupByGeneration;');
process.stdout.write(JSON.stringify(groupByGeneration(JSON.parse(process.env.RESULT))));
"""


def run_node(script: str, **env_vars) -> str:
    env = dict(os.environ, HTML_PATH=str(INDEX), **env_vars)
    result = subprocess.run([NODE, '-e', script], capture_output=True,
                            text=True, env=env, timeout=10)
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return result.stdout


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
        return json.loads(run_node(TRANSPORT_SCRIPT, RUNS=json.dumps([run])))[0]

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


@unittest.skipUnless(shutil.which('node'), 'node is required for front-end test')
class GroupByGenerationTests(unittest.TestCase):
    """groupByGeneration() interleaves captions and decisions per generation."""

    def group(self, records=(), jobs=()) -> list[dict]:
        return json.loads(run_node(GROUP_SCRIPT, RESULT=json.dumps(
            {'records': list(records), 'jobs': list(jobs)})))

    def test_records_and_jobs_merge_on_the_generation_key(self):
        groups = self.group(
            records=[
                {'type': 'human', 'generation': 1, 'text': 'a'},
                {'type': 'llm', 'generation': 1, 'text': 'reply-1'},
                {'type': 'human', 'generation': 2, 'text': 'b'},
                {'type': 'human', 'generation': 3, 'text': 'c'},
                {'type': 'llm', 'generation': 3, 'text': 'reply-3'},
            ],
            jobs=[
                {'generation': 3, 'state': 'running'},
                {'generation': 1, 'state': 'complete'},
            ])
        self.assertEqual([(g['generation'], [r['text'] for r in g['records']],
                          [j['state'] for j in g['jobs']]) for g in groups],
                         [(1, ['a'], ['complete']), (2, ['b'], []),
                          (3, ['c'], ['running'])])

    def test_llm_lines_are_dropped_in_favour_of_the_decision_card(self):
        groups = self.group(
            records=[{'type': 'llm', 'generation': 1, 'text': 'reply-1'}])
        self.assertEqual(groups, [])
        groups = self.group(records=[{'type': 'llm', 'generation': 1, 'text': 'r'}],
                            jobs=[{'generation': 1, 'state': 'complete'}])
        self.assertEqual([(g['records'], [j['state'] for j in g['jobs']])
                          for g in groups], [([], ['complete'])])

    def test_abandoned_job_points_at_the_next_decision(self):
        groups = self.group(
            records=[{'type': 'human', 'generation': n, 'text': str(n)}
                     for n in (1, 2, 3, 4)],
            jobs=[{'generation': 2, 'state': 'abandoned'},
                  {'generation': 4, 'state': 'abandoned'},
                  {'generation': 5, 'state': 'complete'}])
        self.assertEqual([(g['generation'], g['supersededBy']) for g in groups],
                         [(1, None), (2, 4), (3, None), (4, 5), (5, None)])
        self.assertEqual([len(g['records']) for g in groups], [1, 1, 1, 1, 0])

    def test_abandoned_job_without_a_later_decision_has_no_target(self):
        groups = self.group(jobs=[{'generation': 1, 'state': 'abandoned'}])
        self.assertEqual([(g['generation'], g['supersededBy']) for g in groups],
                         [(1, None)])

    def test_missing_generation_sorts_first(self):
        groups = self.group(
            records=[{'type': 'human', 'generation': 2, 'text': 'b'},
                     {'type': 'human', 'text': 'no generation'}])
        self.assertEqual([(g['generation'], [r['text'] for r in g['records']])
                          for g in groups],
                         [(None, ['no generation']), (2, ['b'])])

    def test_empty_result(self):
        self.assertEqual(self.group(), [])


class ResultMarkupTests(unittest.TestCase):
    def test_result_panel_renders_one_timeline(self):
        html = INDEX.read_text(encoding='utf-8')
        self.assertIn("el('h2', { text: '会话与决策' }), timeline", html)
        self.assertNotIn("text: '记录' }), records", html)
        self.assertNotIn("text: '决策' }), jobs", html)
        self.assertIn("class: 'card abandoned'", html)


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
