"""Correlation fields: per-session threads bind session_id before doing any work."""
import unittest
from unittest import mock

from advisor import model_backend, supervisor
from meeting_shared.jsonlog import bind_log_context, reset_log_context
from advisor.model_backend import RemoteModelBackend
from advisor.settings import AdviserSettings

from fakes import JsonLogCapture

SID = 's-' + '1' * 32


class ContextCase(unittest.TestCase):
    def setUp(self):
        reset = bind_log_context()
        self.addCleanup(reset_log_context, reset)


class SupervisorBindingTests(ContextCase):
    def test_loop_binds_session_id_before_any_work(self):
        instance = supervisor.SessionSupervisor.__new__(supervisor.SessionSupervisor)
        instance._lease_owner = 'advisor-test'
        instance.store = mock.Mock()
        instance.store.acquire_lease.return_value = False
        instance.settings = AdviserSettings()
        instance.clock = lambda: 0.0
        with mock.patch.object(supervisor, 'load_role', return_value=('role', 'v1')), \
                mock.patch.object(supervisor, 'bind_log_context',
                                  wraps=supervisor.bind_log_context) as bind, \
                JsonLogCapture('advisor.supervisor') as logs:
            instance._loop(SID)
        bind.assert_called_once_with(session_id=SID)
        self.assertEqual([r['message'].split(' ')[0] for r in logs.records], ['lease'])
        self.assertEqual(logs.records[0]['session_id'], SID)
        self.assertEqual(instance.store.acquire_lease.call_args.args[0], SID)


class BackendBindingTests(ContextCase):
    def test_decide_binds_session_and_request_for_gateway_lines(self):
        backend = RemoteModelBackend(AdviserSettings())
        backend.owner_open_id, backend.session_id = 'ou_A', SID
        backend._submit = lambda body: {'state': 'succeeded', 'result': {'decision': {
            'control': 'none', 'control_sentence_keys': [],
            'reply': None, 'reply_sentence_keys': []}}}
        with JsonLogCapture('advisor.model_backend') as logs:
            backend.decide({'generation': 1}, 'role')
        records = logs.records
        self.assertEqual([record['message'].split(':')[0] for record in records],
                         ['gateway submit', 'gateway done'])
        for record in records:
            self.assertEqual(record['session_id'], SID)
            self.assertEqual(record['request_id'], backend.metadata['remote_request_id'])


class FallbackTests(ContextCase):
    def test_session_id_in_message_text_is_used_when_unbound(self):
        with JsonLogCapture('advisor.model_backend') as logs:
            model_backend.LOG.info('gateway failed: request_id=%s code=%s session %s',
                                   'rm1', 'x', SID)
        self.assertEqual(logs.records[0]['session_id'], SID)
