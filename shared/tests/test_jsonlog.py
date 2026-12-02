"""jsonlog: one JSON object per line, correlation fields from the current context."""
import datetime
import io
import json
import logging
import os
import threading
import unittest
from contextlib import redirect_stderr

from meeting_shared.jsonlog import (JsonFormatter, bind_log_context, current_log_context,
                                    log_context, reset_log_context, setup_logging)

SID = 's-' + '1' * 32


def capture(logger, level, msg, *args, **kwargs):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter('svc', version='1.2.3', commit='abc1234'))
    propagate = logger.propagate
    logger.propagate = False
    logger.addHandler(handler)
    try:
        logger.log(level, msg, *args, **kwargs)
    finally:
        logger.removeHandler(handler)
        logger.propagate = propagate
    return stream.getvalue()


class JsonLogTests(unittest.TestCase):
    def setUp(self):
        self.logger = logging.getLogger('meeting_shared.test_jsonlog')
        self.logger.setLevel(logging.DEBUG)

    def test_one_json_line_per_record(self):
        text = capture(self.logger, logging.WARNING, 'ingest start: session=%s', 's-1')
        self.assertEqual(text.count('\n'), 1)
        record = json.loads(text)
        self.assertEqual(record['level'], 'warning')
        self.assertEqual(record['service'], 'svc')
        self.assertEqual(record['logger'], 'meeting_shared.test_jsonlog')
        self.assertEqual(record['message'], 'ingest start: session=s-1')
        self.assertEqual((record['version'], record['commit']), ('1.2.3', 'abc1234'))
        self.assertEqual(record['pid'], os.getpid())
        self.assertEqual(record['thread'], threading.current_thread().name)
        parsed = datetime.datetime.fromisoformat(record['@timestamp'].replace('Z', '+00:00'))
        self.assertEqual(parsed.utcoffset(), datetime.timedelta(0))
        self.assertNotIn('exception', record)
        self.assertNotIn('session_id', record)

    def test_context_fields_are_injected_and_scoped(self):
        with log_context(session_id='s-1', request_id=None):
            record = json.loads(capture(self.logger, logging.INFO, 'a'))
            self.assertEqual(record['session_id'], 's-1')
            self.assertNotIn('request_id', record)
            with log_context(session_id='s-2', source='mic'):
                nested = json.loads(capture(self.logger, logging.INFO, 'b'))
        self.assertEqual((nested['session_id'], nested['source']), ('s-2', 'mic'))
        after = json.loads(capture(self.logger, logging.INFO, 'c'))
        self.assertNotIn('session_id', after)
        self.assertNotIn('source', after)

    def test_binding_is_per_thread(self):
        """Threads never leak into the parent; inheritance differs on 3.11/3.14."""
        token = bind_log_context(session_id='main')
        seen = {}

        def worker():
            seen['inherited'] = json.loads(capture(self.logger, logging.INFO, 'x'))
            worker_token = bind_log_context(session_id='worker')
            try:
                seen['bound'] = json.loads(capture(self.logger, logging.INFO, 'y'))
            finally:
                reset_log_context(worker_token)

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()
        try:
            self.assertEqual(seen['bound']['session_id'], 'worker')
            self.assertIn(seen['inherited'].get('session_id'), (None, 'main'))
            own = json.loads(capture(self.logger, logging.INFO, 'z'))
            self.assertEqual(own['session_id'], 'main')
        finally:
            reset_log_context(token)

    def test_session_id_in_message_text_is_the_fallback(self):
        plain = json.loads(capture(self.logger, logging.INFO, 'api POST /sessions/%s/end', SID))
        self.assertEqual(plain['session_id'], SID)
        stt = json.loads(capture(self.logger, logging.INFO, 'stt final: source_id=%s:mic', SID))
        self.assertEqual(stt['session_id'], SID)
        with log_context(session_id='s-other'):
            bound = json.loads(capture(self.logger, logging.INFO, 'mentions %s', SID))
        self.assertEqual(bound['session_id'], 's-other')
        self.assertEqual(current_log_context(), {})
        unrelated = json.loads(capture(self.logger, logging.INFO, 'job rm%s done', 'a' * 64))
        self.assertNotIn('session_id', unrelated)

    def test_traceback_is_a_single_field(self):
        try:
            raise ValueError('boom')
        except ValueError:
            text = capture(self.logger, logging.ERROR, 'failed', exc_info=True)
        record = json.loads(text)
        self.assertEqual(text.count('\n'), 1)
        self.assertIn('Traceback (most recent call last)', record['exception'])
        self.assertIn('ValueError: boom', record['exception'])

    def test_unicode_and_newlines_stay_in_one_line(self):
        text = capture(self.logger, logging.INFO, '会参谋\ncaption "%s"', '你好')
        self.assertEqual(text.count('\n'), 1)
        self.assertEqual(json.loads(text)['message'], '会参谋\ncaption "你好"')

    def test_setup_replaces_root_handlers_and_reads_commit(self):
        root = logging.getLogger()
        previous = (root.handlers[:], root.level, os.environ.get('DEPLOY_COMMIT'))
        stream = io.StringIO()
        try:
            with redirect_stderr(stream):
                logging.basicConfig(level=logging.DEBUG, force=True)
                os.environ['DEPLOY_COMMIT'] = 'deadbee'
                setup_logging('svc', version='9.9.9')
                logging.getLogger('anything.else').error('hello %s', 'world')
        finally:
            os.environ.pop('DEPLOY_COMMIT', None)
            if previous[2] is not None:
                os.environ['DEPLOY_COMMIT'] = previous[2]
            root.handlers[:] = previous[0]
            root.setLevel(previous[1])
        self.assertEqual(stream.getvalue().count('\n'), 1)
        record = json.loads(stream.getvalue())
        self.assertEqual((record['service'], record['version'], record['commit']),
                         ('svc', '9.9.9', 'deadbee'))
        self.assertEqual(record['message'], 'hello world')


if __name__ == '__main__':
    unittest.main()
