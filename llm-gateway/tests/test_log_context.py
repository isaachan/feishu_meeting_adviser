"""Correlation fields: execution and HTTP threads carry request_id / session_id."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.request

from llm_gateway.api import GatewayApp, create_server
from llm_gateway.backends.fake import FakeBackend
from meeting_shared.jsonlog import current_log_context
from llm_gateway.scheduler import ExecutionScheduler
from llm_gateway.service import GatewayService
from llm_gateway.store import GatewayStore

from test_service_scheduler import decision_body, payload

SID = 's-' + '2' * 32


class RecordingBackend(FakeBackend):
    def __init__(self):
        self.contexts = []

    def decide(self, system, input_value, *, deadline_seconds, stop_event, metadata):
        self.contexts.append(current_log_context())
        return decision_body()


class RecordingApp(GatewayApp):
    def __init__(self, service):
        super().__init__(service, None)
        self.contexts = []

    def submit(self, body):
        self.contexts.append(('submit', current_log_context()))
        return super().submit(body)

    def task(self, request_id):
        self.contexts.append(('task', current_log_context()))
        return super().task(request_id)


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = GatewayStore(Path(tmp.name) / 'tasks.sqlite3')
        self.addCleanup(self.store.close)


class ExecutionContextTests(StoreCase):
    def test_execute_binds_task_fields_and_resets_afterwards(self):
        service = GatewayService(self.store)
        service.submit(payload(request_id='req-ctx-0001', metadata={'session_id': SID}))
        service.submit(payload(request_id='req-ctx-0002'))
        backend = RecordingBackend()
        scheduler = ExecutionScheduler(self.store, lambda tag: backend, workers=1)
        for _ in range(2):
            task = self.store.next_queued()
            self.assertEqual(current_log_context(), {})
            scheduler._execute(task)
            self.assertEqual(current_log_context(), {})
        self.assertEqual(backend.contexts,
                         [{'session_id': SID, 'request_id': 'req-ctx-0001'},
                          {'request_id': 'req-ctx-0002'}])
        self.assertEqual(self.store.get('req-ctx-0001')['state'], 'succeeded')


class HttpBindingTests(StoreCase):
    def setUp(self):
        super().setUp()
        self.app = RecordingApp(GatewayService(self.store))
        self.server = create_server(self.app, host='127.0.0.1', port=0)
        threading.Thread(target=self.server.serve_forever,
                         kwargs={'poll_interval': 0.05}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None):
        url = f'http://127.0.0.1:{self.server.server_address[1]}{path}'
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, json.load(response)

    def test_handler_binds_request_and_session_from_the_wire(self):
        status, _ = self.request('POST', '/v1/inference-jobs',
                                 payload(request_id='req-http-0001', metadata={'session_id': SID}))
        self.assertEqual(status, 202)
        self.assertEqual(self.app.contexts[-1],
                         ('submit', {'session_id': SID, 'request_id': 'req-http-0001'}))
        status, _ = self.request('GET', '/v1/inference-jobs/req-http-0001')
        self.assertEqual(status, 200)
        self.assertEqual(self.app.contexts[-1], ('task', {'request_id': 'req-http-0001'}))


if __name__ == '__main__':
    unittest.main()
