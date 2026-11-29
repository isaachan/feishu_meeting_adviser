import json
import unittest

from probe import build_card, masked_payload, sanitize, verdict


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
