"""Plan-1.4 acceptance (API surface): CONTRACT_ADVISOR_API over HTTP with
injected auth/calendar stubs."""
import json
import logging
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib import error, parse, request

from advisor.api import AdvisorApi, CalendarError, StubCalendarValidator, build_api_server
from advisor.auth_client import AuthorizationRequired, AuthUnavailable
from advisor.feishu_docs import DocsFetch
from advisor.models import Caption
from advisor.store import SessionStore

OPENER = request.build_opener(request.ProxyHandler({}))


class FakeAuth:
    def __init__(self, mode='ok'):
        self.mode = mode
        self.profiles = {'ou_A': {'open_id': 'ou_A', 'name': 'Kai Han',
                                  'en_name': 'Kai Han', 'email': 'kai.han@nio.com'}}

    def get_token(self, open_id, *, rejected_token=None):
        if self.mode == 'missing':
            raise AuthorizationRequired('https://auth.internal/oauth/start?state=x')
        return {'access_token': 'u-x', 'expires_at': time.time() + 3600, 'scopes': []}

    def authorize_url(self, open_id, intent=''):
        return f'https://auth.internal/oauth/start?intent={intent}'

    def get_nsdp_token(self, open_id):
        return {'token': 'nsdp-token'}

    def get_jira_token(self, open_id):
        return {'token': 'jira-token'}

    def user_profile(self, open_id):
        if self.mode == 'auth_down':
            raise AuthUnavailable('test')
        profile = self.profiles.get(open_id)
        return dict(profile) if profile else None


class FakeCalendar(StubCalendarValidator):
    def __init__(self, code=None, description='日历描述', live_code=None):
        super().__init__(description)
        self.code = code
        self.live_code = live_code

    def validate(self, owner_open_id, meeting_ref):
        if self.code:
            raise CalendarError(self.code)
        return super().validate(owner_open_id, meeting_ref)

    def validate_live(self, owner_open_id, meeting_no):
        if self.live_code:
            raise CalendarError(self.live_code)
        return super().validate_live(owner_open_id, meeting_no)


class SupervisorSpy:
    def __init__(self):
        self.started = []

    def start_session(self, session_id):
        self.started.append(session_id)


class FakeDocsFetcher:
    def __init__(self):
        self.documents = []
        self.partial = False
        self.reauthorize = False
        self.calls = []

    def fetch(self, owner, description):
        self.calls.append((owner, description))
        return DocsFetch(documents=list(self.documents), partial=self.partial,
                         reauthorize=self.reauthorize)


class ApiBase(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'adviser.sqlite3'
        SessionStore.initialize(self.path)
        self.store = SessionStore(self.path)
        self.addCleanup(self.store.close)
        self.auth = FakeAuth()
        self.calendar = FakeCalendar()
        self.spy = SupervisorSpy()
        self.docs = FakeDocsFetcher()
        self.api = AdvisorApi(self.store, self.spy, auth_client=self.auth,
                              calendar_validator=self.calendar,
                              ingest_url='ws://127.0.0.1:8400/ingest',
                              docs_fetcher=self.docs)
        self.server = build_api_server(self.api, host='127.0.0.1', port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.counter = 0

    def url(self, path):
        return f'http://127.0.0.1:{self.port}{path}'

    def get(self, path):
        with OPENER.open(request.Request(self.url(path), method='GET'), timeout=5) as response:
            return response.status, json.loads(response.read())

    def get_error(self, path):
        try:
            self.get(path)
            self.fail('expected HTTPError')
        except error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def post(self, path, body, key=None):
        self.counter += 1
        headers = {'Content-Type': 'application/json'}
        if key is not None:
            headers['X-Idempotency-Key'] = key
        req = request.Request(self.url(path), data=json.dumps(body).encode(),
                              method='POST', headers=headers)
        with OPENER.open(req, timeout=5) as response:
            return response.status, json.loads(response.read())

    def post_error(self, path, body, key=None):
        try:
            self.post(path, body, key)
            self.fail('expected HTTPError')
        except error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def join(self, *, key=None, owner='ou_A', no='123456789', mic=False):
        return self.post('/sessions', {'owner_open_id': owner,
                                       'meeting_ref': {'no': no}, 'mic_enabled': mic},
                         key=key or f'join-{self.counter}-{no}')


class ClaimConflictMessageTests(ApiBase):
    def test_join_conflict_carries_existing_meeting_title(self):
        self.join()
        status, body = self.post_error('/sessions',
                                       {'owner_open_id': 'ou_A',
                                        'meeting_ref': {'no': '987654321'}}, key='other-meeting')
        self.assertEqual((status, body['error']['code']), (409, 'claim_conflict'))
        self.assertEqual(body['error']['conflicting_title'], '会议 123456789')

    def test_subscribe_conflict_carries_existing_meeting_title(self):
        self.join(owner='ou_B', no='987654321')
        self.join()
        status, body = self.post_error('/subscription-requests',
                                       {'subscriber_open_id': 'ou_B',
                                        'meeting_no': '123456789'}, key='sub-other')
        self.assertEqual((status, body['error']['code']), (409, 'claim_conflict'))
        self.assertEqual(body['error']['conflicting_title'], '会议 987654321')


class SubscriptionIdentityTests(ApiBase):
    def test_requester_display_priority_and_fallback(self):
        self.join()
        for open_id, profile, expected in (
                ('ou_B', {'name': '韩锴', 'user_id': 'kai.han'}, 'kai.han'),
                ('ou_C', {'name': '韩锴', 'user_id': None}, '韩锴'),
                ('ou_D', None, 'ou_D')):
            if profile is not None:
                self.auth.profiles[open_id] = profile
            status, body = self.post('/subscription-requests',
                                     {'subscriber_open_id': open_id,
                                      'meeting_no': '123456789'}, key=f'identity-{open_id}')
            self.assertEqual(status, 200)
            self.assertEqual(body['subscriber_display'], expected)


class CAdmissionTests(ApiBase):
    """SM-04: supervisor (小C) admission via grant list + occurrence invite."""

    def setUp(self):
        super().setUp()
        self.calendar.occurrences = {'123456789': [
            {'start_ts': 1762800000, 'organizer_open_id': 'ou_O',
             'attendees': ['ou_C', 'ou_B']}]}

    def grant(self, open_id, enabled=True):
        self.store.put_supervisor_grant(f'g-{open_id}', open_id=open_id,
                                        enabled=enabled, now=1.0)

    def test_invited_supervisor_creates_with_own_identity(self):
        self.grant('ou_C')
        status, body = self.join(owner='ou_C')
        self.assertEqual(status, 200)
        self.assertEqual(body['phase'], 'running')
        row = self.store.require_session(body['session_id'])
        self.assertEqual(row['owner_open_id'], 'ou_C')
        self.assertEqual(row['organizer_open_id'], 'ou_O')

    def test_organizer_path_unaffected_by_grants(self):
        status, body = self.join(owner='ou_O')
        self.assertEqual(status, 200)
        self.assertEqual(body['phase'], 'running')

    def test_plain_participant_without_grant_rejected(self):
        status, body = self.post_error('/sessions',
                                       {'owner_open_id': 'ou_B',
                                        'meeting_ref': {'no': '123456789'}},
                                       key='c-nogrant')
        self.assertEqual((status, body['error']['code']), (409, 'not_supervisor'))

    def test_granted_but_not_invited_rejected(self):
        self.calendar.occurrences['123456789'][0]['attendees'] = ['ou_X']
        self.grant('ou_C')
        status, body = self.post_error('/sessions',
                                       {'owner_open_id': 'ou_C',
                                        'meeting_ref': {'no': '123456789'}},
                                       key='c-noinvite')
        self.assertEqual((status, body['error']['code']), (409, 'not_invited'))

    def test_disabled_grant_rejected(self):
        self.grant('ou_C', enabled=False)
        status, body = self.post_error('/sessions',
                                       {'owner_open_id': 'ou_C',
                                        'meeting_ref': {'no': '123456789'}},
                                       key='c-disabled')
        self.assertEqual((status, body['error']['code']), (409, 'not_supervisor'))

    def test_supervisor_organizer_uses_a_path(self):
        # C 在另一场自己是组织者：organizer_ok 命中，无需名单
        self.calendar.occurrences['999888777'] = [
            {'start_ts': 1762800000, 'organizer_open_id': 'ou_C', 'attendees': []}]
        status, body = self.post('/sessions', {'owner_open_id': 'ou_C',
                                               'meeting_ref': {'no': '999888777'}},
                                 key='c-organizer')
        self.assertEqual(status, 200)

    # -- v2.6 (2026-11-19 bug): invite proof via an invited chat group --------

    def group_occurrence(self, *, members=frozenset()):
        self.calendar.occurrences['123456789'] = [
            {'start_ts': 1762800000, 'organizer_open_id': 'ou_O',
             'attendees': ['ou_X'],
             'chat_attendee_ids': ['chat_1'],
             'chat_members': {'chat_1': set(members)}}]

    def test_group_member_supervisor_admitted(self):
        # 小C 不在直接邀请名单，而是受邀群组成员：经群成员展开命中
        self.group_occurrence(members={'ou_C', 'ou_OTHER'})
        self.grant('ou_C')
        status, body = self.join(owner='ou_C', key='c-group')
        self.assertEqual(status, 200)
        self.assertEqual(body['phase'], 'running')
        row = self.store.require_session(body['session_id'])
        self.assertEqual(row['owner_open_id'], 'ou_C')

    def test_group_member_without_grant_rejected(self):
        self.group_occurrence(members={'ou_B'})
        status, body = self.post_error('/sessions',
                                       {'owner_open_id': 'ou_B',
                                        'meeting_ref': {'no': '123456789'}},
                                       key='c-group-nogrant')
        self.assertEqual((status, body['error']['code']), (409, 'not_supervisor'))

    def test_granted_outside_invited_group_rejected(self):
        self.group_occurrence(members={'ou_OTHER'})
        self.grant('ou_C')
        status, body = self.post_error('/sessions',
                                       {'owner_open_id': 'ou_C',
                                        'meeting_ref': {'no': '123456789'}},
                                       key='c-outside-group')
        self.assertEqual((status, body['error']['code']), (409, 'not_invited'))

    def test_chat_expansion_failure_fails_closed(self):
        self.group_occurrence(members={'ou_OTHER'})
        self.grant('ou_C')

        def boom(owner, binding, caller_ids):
            raise CalendarError('auth_unavailable')
        self.calendar.chat_member_hit = boom
        status, body = self.post_error('/sessions',
                                       {'owner_open_id': 'ou_C',
                                        'meeting_ref': {'no': '123456789'}},
                                       key='c-group-down')
        self.assertEqual((status, body['error']['code']), (409, 'auth_unavailable'))


class InstantMeetingTests(ApiBase):
    """REQUIREMENTS S1/S6 extension: live instant meetings with no calendar."""

    def setUp(self):
        super().setUp()
        self.calendar.code = 'meeting_not_found'
        self.calendar.live_meetings = {'123456789': [
            {'vc_meeting_id': 'vc-1', 'host_open_id': 'ou_A',
             'participants': ['ou_A'], 'title': '临时会'}]}

    def grant(self, open_id, enabled=True):
        self.store.put_supervisor_grant(f'g-{open_id}', open_id=open_id,
                                        enabled=enabled, now=1.0)

    def test_host_creates_instant_session_with_adhoc_binding(self):
        status, body = self.join()
        self.assertEqual(status, 200)
        self.assertEqual(body['meeting_kind'], 'instant')
        self.assertEqual(body['recorder_command_args']['event'], 'adhoc/vc-1')
        row = self.store.require_session(body['session_id'])
        self.assertEqual(row['vc_meeting_id'], 'vc-1')
        self.assertEqual(row['event_calendar_id'], 'adhoc')
        self.assertEqual(row['organizer_open_id'], 'ou_A')
        self.assertEqual(self.store.materials(body['session_id'])['state'], 'disabled')
        self.assertEqual(self.spy.started, [body['session_id']])

    def test_outside_window_still_allowed_when_live_host(self):
        self.calendar.code = 'outside_window'
        status, body = self.join(key='instant-late')
        self.assertEqual(status, 200)
        self.assertEqual(body['meeting_kind'], 'instant')

    def test_outside_window_without_live_meeting_keeps_calendar_error(self):
        self.calendar.code = 'outside_window'
        self.calendar.live_meetings = {}
        status, body = self.post_error(
            '/sessions', {'owner_open_id': 'ou_A',
                          'meeting_ref': {'no': '123456789'}},
            key='instant-not-live')
        self.assertEqual((status, body['error']['code']), (409, 'outside_window'))

    def test_in_meeting_supervisor_admitted(self):
        self.grant('ou_C')
        self.calendar.live_meetings['123456789'][0].update(
            {'host_open_id': 'ou_A', 'participants': ['ou_A', 'ou_C']})
        status, body = self.join(owner='ou_C', key='instant-c')
        self.assertEqual(status, 200)
        row = self.store.require_session(body['session_id'])
        self.assertEqual(row['owner_open_id'], 'ou_C')
        self.assertEqual(row['organizer_open_id'], 'ou_A')

    def test_supervisor_not_in_meeting_rejected(self):
        self.grant('ou_C')
        status, body = self.post_error(
            '/sessions', {'owner_open_id': 'ou_C',
                          'meeting_ref': {'no': '123456789'}},
            key='instant-c-out')
        self.assertEqual((status, body['error']['code']), (409, 'not_in_meeting'))

    def test_non_host_non_supervisor_rejected(self):
        status, body = self.post_error(
            '/sessions', {'owner_open_id': 'ou_B',
                          'meeting_ref': {'no': '123456789'}},
            key='instant-b')
        self.assertEqual((status, body['error']['code']), (409, 'not_organizer'))

    def test_missing_vc_scope_returns_reauthorization_link(self):
        self.calendar.live_code = 'vc_scope_required'
        status, body = self.post_error(
            '/sessions', {'owner_open_id': 'ou_A',
                          'meeting_ref': {'no': '123456789'}},
            key='instant-scope')
        self.assertEqual((status, body['error']['code']), (409, 'authorization_required'))
        self.assertIn('instant:123456789', body['error']['authorize_url'])

    def test_second_owner_on_same_vc_meeting_is_claimed(self):
        _, first = self.join()
        self.calendar.live_meetings['123456789'][0]['host_open_id'] = 'ou_B'
        status, body = self.post_error(
            '/sessions', {'owner_open_id': 'ou_B',
                          'meeting_ref': {'no': '123456789'}},
            key='instant-claim')
        self.assertEqual((status, body['error']['code']), (409, 'session_claimed'))
        self.assertEqual(first['session_id'], self.store.active_sessions_by_meeting_no(
            '123456789')[0]['session_id'])


class CreateSessionTests(ApiBase):
    def test_all_missing_credentials_are_reported_before_reusing_or_creating_session(self):
        self.auth.mode = 'missing'
        def missing(provider):
            def check(owner):
                raise AuthorizationRequired(f'https://auth.internal/{provider}/submit?state=x', provider)
            return check
        self.auth.get_nsdp_token = missing('nsdp')
        self.auth.get_jira_token = missing('jira')
        status, body = self.post_error('/sessions', {'owner_open_id': 'ou_A',
                                                     'meeting_ref': {'no': '123456789'}}, key='all-missing')
        self.assertEqual(status, 409)
        missing_items = body['error']['missing_credentials']
        self.assertEqual([item['provider'] for item in missing_items], ['feishu', 'nsdp', 'jira'])
        self.assertEqual(self.spy.started, [])
        self.assertEqual(self.store.list_sessions('ou_A'), [])

    def test_auth_unavailable_blocks_join(self):
        def unavailable(owner):
            raise AuthUnavailable('network')
        self.auth.get_jira_token = unavailable
        status, body = self.post_error('/sessions', {'owner_open_id': 'ou_A',
                                                     'meeting_ref': {'no': '123456789'}}, key='down')
        self.assertEqual((status, body['error']['code']), (409, 'auth_unavailable'))
        self.assertEqual(self.spy.started, [])

    def test_reuse_requires_credentials(self):
        self.join(key='original')
        def missing(owner):
            raise AuthorizationRequired('https://auth.internal/jira/submit?state=x', 'jira')
        self.auth.get_jira_token = missing
        status, body = self.post_error('/sessions', {'owner_open_id': 'ou_A',
                                                     'meeting_ref': {'no': '123456789'}}, key='retry-new')
        self.assertEqual((status, body['error']['provider']), (409, 'jira'))
        self.assertEqual(len(self.spy.started), 1)

    def test_happy_path_returns_command_args_and_starts_supervisor(self):
        status, body = self.join()
        self.assertEqual(status, 200)
        self.assertEqual(body['phase'], 'running')
        self.assertFalse(body['existing'])
        args = body['recorder_command_args']
        self.assertEqual(args['session'], body['session_id'])
        self.assertEqual(args['event'], 'cal_stub/evt_123456789')
        self.assertEqual(args['url'], 'ws://127.0.0.1:8400/ingest')
        self.assertTrue(args['token'].startswith('st-'))
        self.assertEqual(self.spy.started, [body['session_id']])
        record = self.store.materials(body['session_id'])
        self.assertEqual(record['description'], '日历描述')

    def test_document_material_is_stored_on_new_session(self):
        self.docs.documents = [{'kind': 'docx', 'title': '', 'url': 'https://x/docx/a',
                                'text': '文档正文', 'truncated': False}]
        status, body = self.join(key='docs-new')
        self.assertEqual(status, 200)
        record = self.store.materials(body['session_id'])
        self.assertEqual(record['state'], 'ready')
        self.assertEqual(record['description'], '日历描述')
        self.assertEqual(record['documents'], self.docs.documents)
        self.assertEqual(self.docs.calls, [('ou_A', '日历描述')])

    def test_partial_document_material_is_marked_partial(self):
        self.docs.documents = [{'kind': 'docx', 'title': '', 'url': 'https://x/docx/a',
                                'text': '正文', 'truncated': False}]
        self.docs.partial = True
        status, body = self.join(key='docs-partial')
        self.assertEqual(status, 200)
        self.assertEqual(self.store.materials(body['session_id'])['state'], 'partial')

    def test_missing_document_scope_still_joins_and_notifies_owner(self):
        self.docs.reauthorize = True
        self.docs.partial = True
        status, body = self.join(key='docs-scope')
        self.assertEqual(status, 200)
        self.assertEqual(self.store.materials(body['session_id'])['state'], 'partial')
        rows = self.store._db.execute(
            "SELECT payload AS content,recipient AS recipient_id,'im' AS channel FROM bot_notifications WHERE session_id=?",
            (body['session_id'],)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['recipient_id'], 'ou_A')
        self.assertEqual(rows[0]['channel'], 'im')
        self.assertIn('重新授权飞书', rows[0]['content'])
        self.assertIn('intent=docs:material', rows[0]['content'])

    def test_authorization_required_carries_url(self):
        self.auth.mode = 'missing'
        status, body = self.post_error('/sessions', {'owner_open_id': 'ou_A',
                                                     'meeting_ref': {'no': '123456789'}},
                                       key='auth-1')
        self.assertEqual(status, 409)
        self.assertEqual(body['error']['code'], 'authorization_required')
        self.assertIn('authorize_url', body['error'])
        self.assertIn('intent=join:123456789', body['error']['authorize_url'])

    def test_four_rejection_codes_map(self):
        for code in ('meeting_not_found', 'outside_window'):
            self.calendar.code = code
            status, body = self.post_error('/sessions', {'owner_open_id': 'ou_A',
                                                         'meeting_ref': {'no': '123456789'}},
                                           key=f'rej-{code}')
            self.assertEqual((status, body['error']['code']), (409, code))
        status, body = self.post_error('/sessions', {'owner_open_id': 'x', 'meeting_ref': {}},
                                       key='rej-bad')
        self.assertEqual((status, body['error']['code']), (400, 'bad_message'))

    def test_duplicate_join_is_idempotent_on_both_levels(self):
        _, first = self.join(key='join-fixed')
        _, again = self.join(key='join-fixed')  # idempotency replay
        self.assertEqual(first['session_id'], again['session_id'])
        self.assertEqual(self.spy.started, [first['session_id']])
        _, third = self.join(key='join-other')  # new key, same active meeting
        self.assertTrue(third['existing'])
        self.assertEqual(third['session_id'], first['session_id'])
        self.assertEqual(self.spy.started, [first['session_id']])

    def test_idempotency_serializes_same_key(self):
        calls = []
        first_entered = threading.Event()
        release = threading.Event()

        def action():
            calls.append(1)
            first_entered.set()
            release.wait(2)
            return {'ok': True}

        results = []
        first = threading.Thread(target=lambda: results.append(
            self.api.with_idempotency('race-key', 'race', {'n': 1}, action)))
        first.start()
        self.assertTrue(first_entered.wait(2))
        second = threading.Thread(target=lambda: results.append(
            self.api.with_idempotency('race-key', 'race', {'n': 1}, action)))
        second.start()
        time.sleep(0.05)
        release.set()
        first.join(2)
        second.join(2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 2)
        self.assertEqual([replay for _, replay in results].count(True), 1)
        self.assertEqual(results[0][0], results[1][0])

    def test_same_key_different_body_conflicts(self):
        self.join(key='fixed-key', no='123456789')
        status, body = self.post_error(
            '/sessions', {'owner_open_id': 'ou_A',
                          'meeting_ref': {'no': '987654321'}}, key='fixed-key')
        self.assertEqual((status, body['error']['code']), (409, 'operation_conflict'))

    def test_same_key_across_endpoints_conflicts(self):
        self.join(key='shared-key')
        status, body = self.post_error(
            '/subscription-requests',
            {'subscriber_open_id': 'ou_B', 'meeting_no': '123456789'},
            key='shared-key')
        self.assertEqual((status, body['error']['code']), (409, 'operation_conflict'))

    def test_join_during_draining_is_rejected(self):
        _, first = self.join(key='drain-1')
        self.post(f"/sessions/{first['session_id']}/end",
                  {'owner_open_id': 'ou_A'}, key='drain-end')
        status, body = self.post_error(
            '/sessions', {'owner_open_id': 'ou_A',
                          'meeting_ref': {'no': '123456789'}}, key='drain-rejoin')
        self.assertEqual((status, body['error']['code']), (409, 'instance_draining'))

    def test_join_after_ended_starts_a_new_session(self):
        _, first = self.join(key='reopen-1')
        self.post(f"/sessions/{first['session_id']}/end",
                  {'owner_open_id': 'ou_A'}, key='reopen-end')
        self.store.set_phase(first['session_id'], 'ended')
        status, second = self.join(key='reopen-2')
        self.assertEqual(status, 200)
        self.assertFalse(second['existing'])
        self.assertNotEqual(second['session_id'], first['session_id'])
        self.assertEqual(second['phase'], 'running')
        self.assertEqual(self.spy.started, [first['session_id'], second['session_id']])


class SessionOpsTests(ApiBase):
    def created(self):
        _, body = self.join()
        return body

    def test_list_and_status(self):
        body = self.created()
        status, listing = self.get(f"/sessions?owner_open_id=ou_A")
        self.assertEqual([s['session_id'] for s in listing['sessions']], [body['session_id']])
        self.assertEqual(listing['sessions'][0]['instance_key'],
                         body['meeting_instance_key'])
        status, state = self.get(f"/sessions/{body['session_id']}/status")
        self.assertEqual(state['phase'], 'running')
        self.assertEqual(state['material_present'], True)

    def test_end_owner_only_and_idempotent(self):
        body = self.created()
        status, result = self.post_error(f"/sessions/{body['session_id']}/end",
                                         {'owner_open_id': 'ou_B'}, key='end-b')
        self.assertEqual((status, result['error']['code']), (409, 'not_owner'))
        status, result = self.post(f"/sessions/{body['session_id']}/end",
                                   {'owner_open_id': 'ou_A'}, key='end-a')
        self.assertEqual(result['phase'], 'draining')
        self.store.set_phase(body['session_id'], 'ended')
        status, result = self.post(f"/sessions/{body['session_id']}/end",
                                   {'owner_open_id': 'ou_A'}, key='end-a2')
        self.assertEqual(result['phase'], 'ended')

    def test_unknown_session_404(self):
        status, body = self.post_error('/sessions/s-nope/end', {'owner_open_id': 'ou_A'}, key='x')
        self.assertEqual((status, body['error']['code']), (404, 'not_found'))


class AdminFaceTests(ApiBase):
    def created(self, owner='ou_A', no='123456789'):
        _, body = self.join(owner=owner, no=no)
        return body

    def subscribe(self, session, subscriber='ou_B'):
        return self.post('/subscription-requests',
                         {'subscriber_open_id': subscriber,
                          'meeting_no': session['meeting_no']},
                         key=f'admin-sub-{self.counter}')

    def test_admin_sessions_list_all_owners_and_ended(self):
        first = self.created(owner='ou_A', no='111111111')
        second = self.created(owner='ou_B', no='222222222')
        self.store.set_phase(first['session_id'], 'draining')
        self.store.set_phase(first['session_id'], 'ended')
        status, listing = self.get('/admin/sessions')
        self.assertEqual(status, 200)
        rows = {s['session_id']: s for s in listing['sessions']}
        self.assertEqual(set(rows), {first['session_id'], second['session_id']})
        self.assertEqual(rows[first['session_id']]['phase'], 'ended')
        self.assertEqual(rows[first['session_id']]['owner_open_id'], 'ou_A')
        self.assertIsNotNone(rows[first['session_id']]['ended_at'])
        self.assertIsNone(rows[second['session_id']]['ended_at'])
        self.assertEqual(rows[second['session_id']]['owner_open_id'], 'ou_B')
        self.assertFalse(rows[second['session_id']]['nsdp_hold'])
        # identity directory: ou_A has an auth profile, ou_B never authorized
        self.assertEqual(rows[first['session_id']]['owner_name'], 'Kai Han')
        self.assertEqual(rows[first['session_id']]['owner_email'], 'kai.han@nio.com')
        self.assertIsNone(rows[second['session_id']]['owner_name'])
        self.assertEqual(rows[first['session_id']]['subscriptions'], [])
        # ordering: newest started_at first
        self.assertEqual(listing['sessions'][0]['session_id'], second['session_id'])

    def test_admin_sessions_include_subscribers_with_directory(self):
        session = self.created(owner='ou_A', no='333333333')
        _, sub = self.subscribe(session)
        self.post(f"/subscription-requests/{sub['request_no']}/decide",
                  {'owner_open_id': 'ou_A', 'decision': 'approve'}, key='decide-1')
        status, listing = self.get('/admin/sessions')
        row = listing['sessions'][0]
        self.assertEqual(len(row['subscriptions']), 1)
        entry = row['subscriptions'][0]
        self.assertEqual(entry['request_no'], sub['request_no'])
        self.assertEqual(entry['subscriber_open_id'], 'ou_B')
        self.assertEqual(entry['state'], 'approved')
        self.assertIsNone(entry['subscriber_name'])  # ou_B never authorized: open_id fallback
        # once ou_B shows up in the directory, later listings carry the name
        # (tombstone throttle: force the 5min re-check window to have passed)
        self.store._db.execute("UPDATE users SET checked_ns=0 WHERE open_id='ou_B'")
        self.auth.profiles['ou_B'] = {'open_id': 'ou_B', 'name': 'Bob Li',
                                      'en_name': 'Bob Li', 'email': 'bob@nio.com'}
        _, listing = self.get('/admin/sessions')
        entry = listing['sessions'][0]['subscriptions'][0]
        self.assertEqual(entry['subscriber_name'], 'Bob Li')
        self.assertEqual(entry['subscriber_email'], 'bob@nio.com')

    def test_admin_sessions_degrade_when_auth_down(self):
        self.created(owner='ou_C', no='444444444')
        self.auth.mode = 'auth_down'
        status, listing = self.get('/admin/sessions')
        self.assertEqual(status, 200)  # listing still works, open_id-only display
        self.assertIsNone(listing['sessions'][0]['owner_name'])

    def test_admin_end_without_body_or_owner(self):
        body = self.created()
        req = request.Request(self.url(f"/admin/sessions/{body['session_id']}/end"),
                              data=b'', method='POST')
        with OPENER.open(req, timeout=5) as response:
            self.assertEqual(response.status, 200)
            result = json.loads(response.read())
        self.assertEqual(result['phase'], 'draining')
        # idempotent: draining again stays draining, no body/key needed
        status, again = self.post(f"/admin/sessions/{body['session_id']}/end", {}, key=None)
        self.assertEqual(again['phase'], 'draining')
        self.store.set_phase(body['session_id'], 'ended')
        status, ended = self.post(f"/admin/sessions/{body['session_id']}/end", {}, key=None)
        self.assertEqual(ended['phase'], 'ended')

    def test_admin_end_unknown_404(self):
        status, body = self.post_error('/admin/sessions/s-nope/end', {}, key=None)
        self.assertEqual((status, body['error']['code']), (404, 'not_found'))

    def test_admin_transcript_merges_captions_and_replies(self):
        session = self.created()
        sid = session['session_id']
        self.store.ingest_caption(sid, Caption(
            meeting_id=sid, sentence_key='loopback:t1:0-100', text='我们过一下预算',
            received_at='2033-05-14T22:42:10+00:00',
            event_time=2000000010000, start_time=2000000007000,
            end_time=2000000010000), now=2_000_000_010.0)
        self.store.ingest_caption(sid, Caption(
            meeting_id=sid, sentence_key='mic:t2:0-100', text='好的，我补充',
            received_at='2033-05-14T22:42:20+00:00',
            event_time=2000000020000, start_time=2000000017000,
            end_time=2000000020000, speaker_name='本机'), now=2_000_000_020.0)
        with self.store.unit_of_work() as tx:
            tx.outbox.save_reply(message_uuid='uuid-1', session_id=sid,
                                 content='建议补充预算数据', evidence='{}', generation=3,
                                 created_ns=2_000_000_015_000_000_000,
                                 context_version=None, recipients=('ou_A',),
                                 now=2_000_000_015.0)
        status, transcript = self.get(f'/admin/sessions/{sid}/transcript')
        self.assertEqual(status, 200)
        self.assertEqual(transcript['session_id'], sid)
        self.assertEqual(transcript['meeting_no'], '123456789')
        self.assertEqual(transcript['title'], '会议 123456789')
        self.assertEqual([r['type'] for r in transcript['records']],
                         ['human', 'llm', 'human'])  # by ascending time
        first, reply, second = transcript['records']
        self.assertEqual((first['time'], first['speaker'], first['text']),
                         (2000000010.0, None, '我们过一下预算'))
        self.assertEqual((reply['time'], reply['speaker'], reply['text']),
                         (2000000015.0, 'LLM', '建议补充预算数据'))
        self.assertEqual((second['time'], second['speaker'], second['text']),
                         (2000000020.0, '本机', '好的，我补充'))

    def test_admin_transcript_dedupes_im_fanout_rows(self):
        session = self.created()
        sid = session['session_id']
        with self.store.unit_of_work() as tx:
            tx.outbox.save_reply(message_uuid='uuid-2', session_id=sid,
                                 content='回答', evidence='{}', generation=1,
                                 created_ns=2_000_000_010_000_000_000,
                                 context_version=None,
                                 recipients=('ou_A', 'ou_B', 'ou_C'),
                                 now=2_000_000_010.0)
        _, transcript = self.get(f'/admin/sessions/{sid}/transcript')
        self.assertEqual(len(transcript['records']), 1)  # local fact row only
        # owner notices ride channel=im and never enter the transcript
        self.store.insert_owner_notice(sid, 'ou_A', '请重新提交 NSDP token',
                                       now=2_000_000_011.0)
        _, transcript = self.get(f'/admin/sessions/{sid}/transcript')
        self.assertEqual(len(transcript['records']), 1)

    def test_admin_timings_export_lists_job_rows(self):
        session = self.created()
        sid = session['session_id']
        with self.store.unit_of_work() as tx:
            tx.connection.execute(
                "INSERT INTO jobs(job_id,session_id,generation,snapshot,role_version,"
                "state,created_ns,timings) VALUES ('job-1',?,1,'{}','v1','succeeded',1,?)",
                (sid, '{"execution_ms":5,"process_start_ms":1,"request_id":"req-0001"}'))
            tx.connection.execute(
                "INSERT INTO jobs(job_id,session_id,generation,snapshot,role_version,"
                "state,created_ns) VALUES ('job-2',?,2,'{}','v1','pending',2)", (sid,))
        status, body = self.get(f'/admin/sessions/{sid}/timings')
        self.assertEqual(status, 200)
        self.assertEqual(body['session_id'], sid)
        self.assertEqual([job['job_id'] for job in body['jobs']], ['job-1', 'job-2'])
        self.assertEqual(body['jobs'][0]['timings']['process_start_ms'], 1)
        self.assertEqual(body['jobs'][0]['timings']['request_id'], 'req-0001')
        self.assertIsNone(body['jobs'][1]['timings'])

    def test_admin_timings_unknown_session_404(self):
        status, body = self.get_error('/admin/sessions/s-nope/timings')
        self.assertEqual((status, body['error']['code']), (404, 'not_found'))

    def test_admin_transcript_unknown_404(self):
        status, body = self.get_error('/admin/sessions/s-nope/transcript')
        self.assertEqual((status, body['error']['code']), (404, 'not_found'))


class PublicStatsTests(ApiBase):
    START = 1_700_000_000.0

    def create(self, *, owner='ou_A', meeting_no='111111111', event_id='evt_stats',
               start=None):
        session, _ = self.store.create_session(
            owner_open_id=owner, meeting_no=meeting_no, title='统计测试',
            event_calendar_id='cal_stats', event_id=event_id,
            now=self.START if start is None else start)
        return session['session_id']

    def finish(self, session_id, *, start=None, duration=3600, audio=True):
        begin = self.START if start is None else start
        if audio:
            self.store.record_audio_at(session_id, now=begin + 1)
        self.store.set_phase(session_id, 'draining', now=begin + duration)
        self.store.set_phase(session_id, 'ended', now=begin + duration)

    def reply(self, session_id, answer_uuid, *, start=None):
        with self.store.unit_of_work() as tx:
            tx.outbox.save_reply(
                message_uuid=answer_uuid, session_id=session_id,
                content='建议', evidence='{}', generation=1,
                created_ns=int((self.START if start is None else start) * 1e9),
                context_version=None, recipients=('ou_A', 'ou_B'),
                now=self.START if start is None else start)

    def test_aggregates_dedupe_instances_and_exclude_silent(self):
        first = self.create()
        self.finish(first, duration=3600)
        reopened = self.create()  # same meeting instance, new session
        self.finish(reopened, duration=900)
        silent = self.create(meeting_no='222222222', event_id='evt_silent')
        self.store.ensure_source(silent, 'loopback', now=self.START)
        self.finish(silent, duration=600, audio=False)
        self.store.put_supervisor_grant('ou_C', open_id='ou_C', enabled=True,
                                        now=self.START)
        supervised = self.create(owner='ou_C', meeting_no='333333333',
                                 event_id='evt_supervisor')
        self.finish(supervised, duration=1200)
        self.reply(first, 'answer-1')
        self.reply(first, 'answer-2')
        self.reply(reopened, 'answer-3')
        self.reply(silent, 'answer-4')
        self.reply(supervised, 'answer-5')

        status, body = self.get('/public-stats')
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {'schema', 'generated_at', 'meetings',
                                     'minutes', 'suggestions'})
        self.assertEqual(body['schema'], 1)
        self.assertTrue(body['generated_at'].endswith('Z'))
        self.assertEqual(body['meetings'], 2)
        self.assertEqual(body['minutes'], 95)  # (3600 + 900 + 1200) / 60
        self.assertEqual(body['suggestions'], 4)

    def test_historical_audio_is_counted_from_source_ack(self):
        session = self.create(meeting_no='555555555', event_id='evt_legacy')
        self.store.ensure_source(session, 'loopback', now=self.START)
        self.store.source_ack(session, 'loopback', 7, now=self.START + 1,
                              audio=False)
        with self.store.unit_of_work() as tx:
            tx.connection.execute(
                'UPDATE sessions SET last_audio_at=started_at WHERE session_id=?',
                (session,))
        self.finish(session, duration=600, audio=False)

        _, body = self.get('/public-stats')
        self.assertEqual(body['meetings'], 1)
        self.assertEqual(body['minutes'], 10)

    def test_duration_caps_at_twelve_hours(self):
        session = self.create(meeting_no='444444444', event_id='evt_long')
        self.finish(session, duration=13 * 3600)
        _, body = self.get('/public-stats')
        self.assertEqual(body['meetings'], 1)
        self.assertEqual(body['minutes'], 12 * 60)

    def test_empty_database_returns_zeroes(self):
        _, body = self.get('/public-stats')
        self.assertEqual((body['meetings'], body['minutes'], body['suggestions']),
                         (0, 0, 0))


class SubscriptionApiTests(ApiBase):
    def created(self):
        _, body = self.join()
        return body

    def subscribe(self, session, subscriber='ou_B', key=None):
        return self.post('/subscription-requests',
                         {'subscriber_open_id': subscriber,
                          'meeting_no': session['meeting_no']}, key=key or f'sub-{self.counter}')

    def test_full_subscription_lifecycle(self):
        session = self.created()
        status, request_row = self.subscribe(session)
        self.assertEqual((status, request_row['state']), (200, 'requested'))
        self.assertEqual(request_row['owner_open_id'], 'ou_A')
        status, decided = self.post(
            f"/subscription-requests/{request_row['request_no']}/decide",
            {'owner_open_id': 'ou_A', 'decision': 'approve'}, key='decide-1')
        self.assertEqual(decided['state'], 'approved')
        _, pending_notices = self.get('/bot/notifications/pending')
        notices = [r for r in pending_notices['notifications'] if r['kind']=='subscription.approved']
        self.assertEqual(len(notices),1)
        self.assertEqual(notices[0]['recipient'],'ou_B')
        payload=json.loads(notices[0]['payload'])
        self.assertEqual(payload['title'],'会议 123456789')
        self.assertEqual(payload['meeting_no'],'123456789')
        self.assertIn('已获同意',payload['text'])
        status, revoked = self.post(
            f"/subscriptions/{request_row['request_no']}/revoke",
            {'owner_open_id':'ou_A'},key='revoke-1')
        self.assertEqual(revoked['state'],'owner_revoked')
        _, pending_notices = self.get('/bot/notifications/pending')
        notices=[r for r in pending_notices['notifications'] if r['kind']=='subscription.owner_revoked']
        self.assertEqual(len(notices),1)
        self.assertIn('已被会议负责人取消',json.loads(notices[0]['payload'])['text'])
        status, again = self.subscribe(session, key='sub-2')
        self.assertEqual((status, again['state']), (200, 'requested'))
        self.assertGreater(again['request_no'], request_row['request_no'])
        self.assertEqual(again['previous']['state'], 'owner_revoked')

    def test_late_approval_is_rejected_and_frees_claim(self):
        session = self.created()
        now = self.api.clock()
        self.api.approval_ttl_s = 1
        self.api.clock = lambda: now
        _, pending = self.subscribe(session)
        self.assertEqual(pending['approval_deadline_at'], now + 1)
        self.api.clock = lambda: now + 1
        status, body = self.post_error(
            f"/subscription-requests/{pending['request_no']}/decide",
            {'owner_open_id': 'ou_A', 'decision': 'approve'}, key='late-approval')
        self.assertEqual((status, body['error']['code']), (409, 'invalid_state'))
        self.assertIsNone(self.store.active_claim('ou_B'))

    def test_unknown_meeting_404(self):
        status, body = self.post_error('/subscription-requests',
                                       {'subscriber_open_id': 'ou_B',
                                        'meeting_no': '999999999'}, key='sub-x')
        self.assertEqual((status, body['error']['code']), (404, 'not_found'))


class MeetingsApiTests(ApiBase):
    def test_lists_meetings(self):
        status, body = self.get('/meetings?owner_open_id=ou_A')
        self.assertEqual(status, 200)
        self.assertEqual(body['meetings'][0]['meeting_no'], '123456789')

    def test_meetings_require_owner(self):
        try:
            self.get('/meetings')
            self.fail('expected HTTPError')
        except error.HTTPError as exc:
            self.assertEqual(exc.code, 400)

    def test_meetings_authorization_required(self):
        self.auth.mode = 'missing'
        try:
            self.get('/meetings?owner_open_id=ou_A')
            self.fail('expected HTTPError')
        except error.HTTPError as exc:
            self.assertEqual(exc.code, 409)
            payload = json.loads(exc.read())
            self.assertEqual(payload['error']['code'], 'authorization_required')


class ApiAccessLogTests(ApiBase):
    def _capture_api_access(self):
        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler = Capture()
        logger = logging.getLogger('advisor.api')
        old_level = logger.level
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.addCleanup(logger.setLevel, old_level)
        return records

    def test_bot_polling_endpoints_do_not_log_access(self):
        records = self._capture_api_access()
        self.get('/bot/operations/pending')
        self.get('/bot/notifications/pending')
        self.assertEqual([r.getMessage() for r in records], [])

    def test_non_quiet_endpoint_still_logs_access(self):
        records = self._capture_api_access()
        self.get('/meetings?owner_open_id=ou_A')
        self.assertIn('api GET /meetings -> 200',
                      [r.getMessage() for r in records])


class OutboxApiTests(ApiBase):
    def test_pending_and_result_roundtrip(self):
        _, session = self.join()
        with self.store.unit_of_work() as tx:
            tx.outbox.save_reply(message_uuid='uuid-1', session_id=session['session_id'],
                                 content='回答文本', evidence='{}', generation=1,
                                 created_ns=int(time.time() * 1e9), context_version=None,
                                 recipients=('ou_A',), now=time.time())
        status, pending = self.get('/outbox/pending?limit=5')
        self.assertEqual(len(pending['rows']), 1)
        row = pending['rows'][0]
        self.assertEqual(row['recipient_open_id'], 'ou_A')
        self.assertEqual(row['title'], '会议 123456789')
        self.assertEqual(row['meeting_no'], '123456789')
        self.assertEqual(row['payload'], {'text': '回答文本', 'format': 'markdown'})
        status, result = self.post(f"/outbox/{row['uuid']}/result",
                                   {'status': 'sent'}, key='send-1')
        self.assertEqual(result['state'], 'acknowledged')
        state = self.store._db.execute('SELECT state FROM outbox WHERE uuid=?',
                                      (row['uuid'],)).fetchone()['state']
        self.assertEqual(state, 'sent')
        status, empty = self.get('/outbox/pending?limit=5')
        self.assertEqual(empty['rows'], [])


if __name__ == '__main__':
    unittest.main()
