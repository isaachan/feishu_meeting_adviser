"""Session log bundle: queries, caps, grouping and the zip layout."""
import datetime
import io
import json
import unittest
import zipfile

from admin_site.advisor_client import AdvisorApiError
from admin_site import logbundle
from admin_site.logbundle import (ORDER, SessionLogBundles, context_query, render_line,
                                  session_query, sql_literal, time_window)
from admin_site.openobserve import OpenObserveError

SID = 's-0123456789abcdef0123456789abcdef'
NOW = 1762807200.0
SESSION = {'session_id': SID, 'meeting_no': '952930521', 'title': 'ONVO DMT',
           'phase': 'ended', 'owner_name': 'Peng WANG', 'started_at': 1762800000.0,
           'ended_at': 1762803600.0}


def local(seconds):
    return datetime.datetime.fromtimestamp(seconds).strftime('%Y-%m-%d %H:%M:%S')


def event(service, message, **fields):
    return {'_timestamp': 1762800100000000, 'service': service, 'level': 'info',
            'message': message, 'session_id': SID, 'version': '0.1.5',
            'commit': '508e1c3', **fields}


class FakeOpenObserve:
    """Answers each distinct SQL from a queue of pages; records every call."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def search(self, sql, start_us, end_us, *, size, offset, search_type='download'):
        self.calls.append((sql, start_us, end_us, size, offset, search_type))
        pages = self.pages.get(sql)
        return pages.pop(0) if pages else ([], 0)


class FakeAdvisor:
    def __init__(self, sessions=(SESSION, )):
        self.sessions = list(sessions)

    def admin_sessions(self):
        return {'sessions': self.sessions}

    def admin_session_transcript(self, session_id):
        return {'session_id': session_id, 'records': [{'type': 'human', 'text': '预算'}]}

    def admin_session_timings(self, session_id):
        raise AdvisorApiError(502, 'advisor_unreachable', 'x')


class QueryTests(unittest.TestCase):
    def test_session_query_matches_field_or_text_and_quotes_input(self):
        self.assertEqual(session_query(SID),
                         f"SELECT * FROM app_logs WHERE session_id = '{SID}' "
                         f"OR str_match(message, '{SID}') {ORDER}")
        self.assertEqual(ORDER, 'ORDER BY _timestamp ASC, service ASC, message ASC')
        self.assertEqual(sql_literal("s-'x"), "'s-''x'")
        self.assertEqual(session_query('abc', with_field=False),
                         f"SELECT * FROM app_logs WHERE str_match(message, 'abc') {ORDER}")

    def test_context_query_defaults_to_warning_error_of_other_sessions(self):
        query = context_query(SID)
        self.assertIn(f"NOT str_match(message, '{SID}')", query)
        self.assertIn(f"(session_id IS NULL OR session_id != '{SID}')", query)
        self.assertIn("AND level IN ('warning', 'error')", query)
        self.assertNotIn("level IN", context_query(SID, window_all=True))
        self.assertNotIn('session_id IS NULL', context_query(SID, with_field=False))

    def test_time_window_pads_lead_and_tail(self):
        self.assertEqual(time_window(SESSION, NOW), (1762799400000000, 1762807200000000))
        self.assertEqual(time_window({'started_at': 10.0, 'ended_at': None}, 100.0),
                         (-590_000_000, 3_700_000_000))

    def test_render_line_keeps_the_legacy_shape(self):
        line = render_line(event('advisor', 'model decision applied: session=%s job=j1' % SID,
                                 request_id='rm1', source='mic'))
        stamp = local(1762800100) + '.000'
        self.assertEqual(line, stamp + ' INFO     model decision applied: '
                         f'session={SID} job=j1 source=mic request_id=rm1\n')
        raw = render_line({'_timestamp': 1762800100000000, 'message': 'Traceback line'})
        self.assertEqual(raw, stamp + ' -        Traceback line\n')
        trace = render_line(event('bot', 'Bot task failed', level='error', exception='T\n  at x'))
        self.assertTrue(trace.endswith('ERROR    Bot task failed session_id=' + SID + '\n    T\n      at x\n'))


class BundleTests(unittest.TestCase):
    def bundle(self, pages, **kwargs):
        openobserve = FakeOpenObserve(pages)
        bundles = SessionLogBundles(openobserve, FakeAdvisor(), clock=lambda: NOW,
                                    page_size=2, **kwargs)
        return bundles, openobserve

    def test_zip_layout_grouping_and_paging(self):
        session_sql, context_sql = session_query(SID), context_query(SID)
        page = [event('advisor', f'ingest start: session={SID}'), event('llm-gateway', 'gateway submit')]
        bundles, openobserve = self.bundle({
            session_sql: [(page, 3), ([event('stt-server', f'stt final: source_id={SID}:loopback',
                                             level='warning')], 3)],
            context_sql: [([event('auth', 'token refresh failed', level='error', session_id=None)], 1)]})
        filename, body = bundles.build(SID)
        self.assertRegex(filename, rf'session-{SID}-logs-\d{{8}}-\d{{6}}\.zip')
        self.assertEqual([(call[3], call[4]) for call in openobserve.calls],
                         [(2, 0), (2, 2), (2, 0)])
        self.assertEqual(openobserve.calls[0][1:3], time_window(SESSION, NOW))
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            names = archive.namelist()
            advisor = archive.read('advisor.log').decode()
            meta = json.loads(archive.read('meta.json'))
            readme = archive.read('README.txt').decode()
            jsonl = archive.read('all.jsonl').decode().splitlines()
            self.assertEqual(json.loads(archive.read('transcript.json'))['records'][0]['text'], '预算')
        self.assertEqual(names, ['README.txt', 'meta.json', 'transcript.json', 'advisor.log',
                                 'stt-server.log', 'llm-gateway.log', 'all.jsonl', 'context-window.log'])
        self.assertIn(f'INFO     ingest start: session={SID}', advisor)
        self.assertEqual(meta['counts'], {'advisor': 1, 'stt-server': 1, 'llm-gateway': 1, 'bot': 0,
                                          'auth': 0, 'admin-site': 0, 'other': 0, 'context': 1})
        self.assertEqual(meta['versions'], {'advisor': ['0.1.5@508e1c3'], 'llm-gateway': ['0.1.5@508e1c3'],
                                            'stt-server': ['0.1.5@508e1c3']})
        self.assertEqual((meta['truncated'], meta['unavailable']), (False, ['timings']))
        self.assertEqual(meta['queries'], {'session': session_sql, 'context': context_sql})
        self.assertEqual(meta['time_window'], {'start': local(1762799400), 'end': local(1762807200)})
        self.assertIn('会议 952930521 · ONVO DMT · 状态 ended', readme)
        self.assertEqual(len(jsonl), 3)
        self.assertEqual(json.loads(jsonl[0])['service'], 'advisor')

    def test_window_all_drops_the_level_filter_and_is_recorded(self):
        bundles, openobserve = self.bundle({})
        _, body = bundles.build(SID, window_all=True)
        self.assertIn("NOT str_match", openobserve.calls[1][0])
        self.assertNotIn("level IN ('warning', 'error')", openobserve.calls[1][0])
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            self.assertEqual(json.loads(archive.read('meta.json'))['context_scope'], 'window_all')

    def test_caps_mark_the_bundle_truncated(self):
        sql = session_query(SID)
        bundles, openobserve = self.bundle({sql: [([event('advisor', 'x')] * 2, 2500)]},
                                           max_events=2)
        _, body = bundles.build(SID)
        self.assertEqual(len(openobserve.calls), 2)
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            meta = json.loads(archive.read('meta.json'))
            self.assertIn('截断：是', archive.read('README.txt').decode())
        self.assertTrue(meta['truncated'])
        self.assertEqual(meta['limits'], {'max_events': 2, 'max_bytes': logbundle.MAX_BYTES})

    def test_missing_session_id_field_falls_back_to_text_search(self):
        bundles, openobserve = self.bundle({})
        openobserve.search = lambda sql, *a, **kw: (_ for _ in ()).throw(OpenObserveError(400, 20004, 'unknown field')) \
            if 'session_id' in sql else ([], 0)
        _, body = bundles.build(SID)
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            self.assertEqual(json.loads(archive.read('meta.json'))['truncated'], False)

    def test_other_errors_propagate_and_unknown_sessions_are_reported(self):
        bundles, _ = self.bundle({})
        with self.assertRaises(LookupError):
            bundles.build("s-' OR 1=1 --")
        with self.assertRaises(LookupError):
            bundles.build('s-unknown')
        openobserve = FakeOpenObserve({})
        openobserve.search = lambda *a, **kw: (_ for _ in ()).throw(OpenObserveError(502, 'openobserve_unreachable'))
        with self.assertRaises(OpenObserveError):
            SessionLogBundles(openobserve, FakeAdvisor(), clock=lambda: NOW).build(SID)


if __name__ == '__main__':
    unittest.main()
