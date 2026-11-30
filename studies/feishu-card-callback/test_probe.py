import json
import os
import unittest
from unittest.mock import patch

from probe import (
    DEMO_MEETINGS,
    build_card,
    build_meetings_card,
    ensure_no_proxy,
    masked_payload,
    resolve_mode,
    sanitize,
    verdict,
)


class CardTests(unittest.TestCase):
    def test_card_has_one_callback_button_with_nonce(self):
        card = build_card('abc123')
        actions = [element for element in card['elements']
                   if element['tag'] == 'action']
        self.assertEqual(len(actions), 1)
        buttons = actions[0]['actions']
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0]['tag'], 'button')
        self.assertEqual(buttons[0]['value'],
                         {'probe': 'card-callback', 'nonce': 'abc123'})

    def test_card_nonce_is_rendered_for_humans(self):
        card = build_card('abc123')
        self.assertIn('abc123', json.dumps(card, ensure_ascii=False))


class MeetingsCardTests(unittest.TestCase):
    def test_schema_2_card_with_one_join_button_per_meeting(self):
        card = build_meetings_card(DEMO_MEETINGS, 'abc123')
        self.assertEqual(card['schema'], '2.0')
        buttons = []
        for element in card['body']['elements']:
            if element['tag'] != 'column_set':
                continue
            button = element['columns'][1]['elements'][0]
            buttons.append(button)
        self.assertEqual(len(buttons), len(DEMO_MEETINGS))
        values = [button['behaviors'][0]['value'] for button in buttons]
        self.assertEqual([value['meeting_no'] for value in values],
                         [meeting['meeting_no'] for meeting in DEMO_MEETINGS])
        self.assertTrue(all(value['action'] == 'join' for value in values))
        self.assertTrue(all(value['nonce'] == 'abc123' for value in values))
        self.assertTrue(all(button['behaviors'][0]['type'] == 'callback'
                            for button in buttons))

    def test_rows_are_separated_by_hr(self):
        card = build_meetings_card(DEMO_MEETINGS, 'abc123')
        tags = [element['tag'] for element in card['body']['elements']]
        self.assertEqual(tags.count('column_set'), len(DEMO_MEETINGS))
        self.assertEqual(tags.count('hr'), len(DEMO_MEETINGS) - 1)


class NoProxyTests(unittest.TestCase):
    def test_appends_feishu_and_keeps_existing_entries(self):
        with patch.dict(os.environ, {'no_proxy': 'localhost',
                                     'NO_PROXY': ''}, clear=False):
            ensure_no_proxy()
            self.assertIn('localhost', os.environ['no_proxy'])
            self.assertIn('feishu.cn', os.environ['no_proxy'])
            self.assertIn('.feishu.cn', os.environ['no_proxy'])
            self.assertEqual(os.environ['NO_PROXY'], os.environ['no_proxy'])


class SanitizeTests(unittest.TestCase):
    def test_token_and_secret_keys_are_masked(self):
        cleaned = sanitize({
            'token': 't',
            'preview_token': 'p',
            'secret': 's',
            'operator': {'open_id': 'ou_A'},
            'items': [{'access_token': 'a', 'name': 'x'}],
        })
        self.assertEqual(cleaned['token'], '***')
        self.assertEqual(cleaned['preview_token'], '***')
        self.assertEqual(cleaned['secret'], '***')
        self.assertEqual(cleaned['operator']['open_id'], 'ou_A')
        self.assertEqual(cleaned['items'][0]['access_token'], '***')
        self.assertEqual(cleaned['items'][0]['name'], 'x')

    def test_non_json_payload_is_summarized(self):
        self.assertEqual(masked_payload(b'not json'), {'raw_bytes': 8})

    def test_binary_payload_does_not_raise(self):
        self.assertEqual(masked_payload(b'\xff\xfe'), {'raw_bytes': 2})


class ModeTests(unittest.TestCase):
    def test_explicit_targets(self):
        self.assertEqual(resolve_mode(open_id='ou_A', chat_id='',
                                      wait_message=False), 'open_id')
        self.assertEqual(resolve_mode(open_id='', chat_id='oc_A',
                                      wait_message=False), 'chat_id')

    def test_defaults_to_wait_message(self):
        self.assertEqual(resolve_mode(open_id='', chat_id='',
                                      wait_message=False), 'wait-message')
        self.assertEqual(resolve_mode(open_id='', chat_id='',
                                      wait_message=True), 'wait-message')

    def test_wait_message_rejects_target(self):
        with self.assertRaises(ValueError):
            resolve_mode(open_id='ou_A', chat_id='', wait_message=True)


class VerdictTests(unittest.TestCase):
    def test_delivered_and_matched(self):
        text = verdict(card_frame=True, callback=True, nonce_match=True)
        self.assertTrue(text.startswith('OK'))

    def test_card_frame_but_dropped(self):
        text = verdict(card_frame=True, callback=False, nonce_match=False)
        self.assertIn('CARD', text)
        self.assertIn('issue #126', text)

    def test_not_delivered(self):
        text = verdict(card_frame=False, callback=False, nonce_match=False)
        self.assertIn('未收到', text)

    def test_nonce_mismatch(self):
        text = verdict(card_frame=True, callback=True, nonce_match=False)
        self.assertIn('nonce', text)


if __name__ == '__main__':
    unittest.main()
