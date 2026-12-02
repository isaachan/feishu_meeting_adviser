"""Deliveries run under their row's session, so transport warnings carry session_id."""
import unittest

from meeting_shared.jsonlog import current_log_context
from bot.model import Intent
from bot.runtime import DialogueStore
from bot.service import BotService

from test_service import FakeAdvisor, FakeModel, FakeTransport

SID = 's-' + '3' * 32


class DeliveryContextTests(unittest.TestCase):
    def test_each_delivery_is_bound_to_its_own_row(self):
        advisor = FakeAdvisor()
        advisor.pending_outbox = lambda **kwargs: {'rows': [
            {'uuid': 'u1', 'recipient_open_id': 'ou_A', 'session_id': SID,
             'payload': {'text': 'hi'}},
            {'uuid': 'u2', 'recipient_open_id': 'ou_B', 'payload': {'text': 'ho'}}]}
        advisor.notifications = [{'uuid': 'n1', 'session_id': SID}, {'uuid': 'n2'}]
        store = DialogueStore()
        self.addCleanup(store.close)
        bot = BotService(advisor, FakeTransport(), store=store,
                         model=FakeModel(Intent('meetings')), clock=lambda: 100)
        seen = []
        bot._deliver_outbox = lambda row, payload: seen.append(
            ('outbox', row['uuid'], current_log_context()))
        bot._deliver_notification = lambda row: seen.append(
            ('notification', row['uuid'], current_log_context()))
        bot.poll_once()
        self.assertEqual(seen, [('outbox', 'u1', {'session_id': SID}),
                                ('outbox', 'u2', {}),
                                ('notification', 'n1', {'session_id': SID}),
                                ('notification', 'n2', {})])


if __name__ == '__main__':
    unittest.main()
