import sys
import unittest
from unittest import mock

from gui import config


class _BrokenKeyring:
    """Simulates keyring failures (e.g. packaged app rejected by Keychain ACL)."""

    def get_password(self, service, key):
        raise RuntimeError('keychain refused')

    def set_password(self, service, key, value):
        raise RuntimeError('keychain refused')

    def delete_password(self, service, key):
        raise RuntimeError('keychain refused')


class MemoryStoreTests(unittest.TestCase):
    def test_roundtrip_and_clear(self):
        store = config.MemoryConfigStore()
        self.assertEqual(config.load_state(store),
                         {'server_url': None, 'device_token': None,
                          'auto_connect': False})
        config.save_auto_connect(store, True)
        self.assertTrue(config.load_state(store)['auto_connect'])
        config.save_auto_connect(store, False)
        self.assertFalse(config.load_state(store)['auto_connect'])
        config.save_server_url(store, 'https://advisor.internal/')
        self.assertEqual(config.load_state(store)['server_url'],
                         'https://advisor.internal')
        config.save_device_token(store, 'dt-abc')
        self.assertEqual(config.load_state(store)['device_token'], 'dt-abc')
        config.clear_device_token(store)
        self.assertIsNone(config.load_state(store)['device_token'])

    def test_tray_hint_flag_persists(self):
        store = config.MemoryConfigStore()
        self.assertFalse(config.tray_hint_shown(store))
        config.mark_tray_hint_shown(store)
        self.assertTrue(config.tray_hint_shown(store))

    def test_server_url_validation(self):
        store = config.MemoryConfigStore()
        for bad in ('', 'advisor.internal', 'ftp://x', None, 7, 'x' * 600):
            with self.assertRaises(ValueError, msg=repr(bad)):
                config.save_server_url(store, bad)

    def test_default_server_url_is_valid(self):
        self.assertEqual(config.normalize_server_url(config.DEFAULT_SERVER_URL),
                         config.DEFAULT_SERVER_URL)

    def test_device_token_validation(self):
        store = config.MemoryConfigStore()
        for bad in ('', None, 5):
            with self.assertRaises(ValueError, msg=repr(bad)):
                config.save_device_token(store, bad)

    def test_keyring_store_falls_back_to_memory(self):
        store = config.KeyringConfigStore()
        with mock.patch.dict(sys.modules, {'keyring': _BrokenKeyring()}):
            store.set('server_url', 'https://x')
            self.assertEqual(store.get('server_url'), 'https://x')
            store.delete('server_url')
            self.assertIsNone(store.get('server_url'))


class _FakeKeyring:
    """Dict-backed keyring stand-in (patched into sys.modules)."""

    def __init__(self):
        self.items = {}

    def get_password(self, service, key):
        return self.items.get((service, key))

    def set_password(self, service, key, value):
        self.items[(service, key)] = value

    def delete_password(self, service, key):
        self.items.pop((service, key), None)


class LegacyServiceMigrationTests(unittest.TestCase):
    def setUp(self):
        self.fake = _FakeKeyring()
        self._saved = sys.modules.get('keyring')
        sys.modules['keyring'] = self.fake

    def tearDown(self):
        if self._saved is None:
            sys.modules.pop('keyring', None)
        else:
            sys.modules['keyring'] = self._saved

    def test_migrates_legacy_entries(self):
        self.fake.items[(config.LEGACY_SERVICE, config.KEY_SERVER_URL)] = \
            'https://advisor.internal'
        self.fake.items[(config.LEGACY_SERVICE, config.KEY_DEVICE_TOKEN)] = 'dt-old'
        store = config.KeyringConfigStore()
        config.migrate_legacy_service(store)
        state = config.load_state(store)
        self.assertEqual(state['server_url'], 'https://advisor.internal')
        self.assertEqual(state['device_token'], 'dt-old')

    def test_existing_new_service_wins(self):
        self.fake.items[(config.LEGACY_SERVICE, config.KEY_SERVER_URL)] = 'https://old'
        self.fake.items[(config.SERVICE, config.KEY_SERVER_URL)] = 'https://new'
        config.migrate_legacy_service(config.KeyringConfigStore())
        self.assertEqual(self.fake.items[(config.SERVICE, config.KEY_SERVER_URL)],
                         'https://new')

    def test_no_legacy_entries_is_noop(self):
        store = config.KeyringConfigStore()
        config.migrate_legacy_service(store)
        self.assertEqual(config.load_state(store),
                         {'server_url': None, 'device_token': None,
                          'auto_connect': False})

    def test_migration_runs_once_so_cleared_credentials_stay_cleared(self):
        self.fake.items[(config.LEGACY_SERVICE, config.KEY_SERVER_URL)] = \
            'http://meeting-advisor.nioint.com'
        self.fake.items[(config.LEGACY_SERVICE, config.KEY_DEVICE_TOKEN)] = 'dt-old'
        store = config.KeyringConfigStore()
        config.migrate_legacy_service(store)
        config.clear_device_token(store)
        config.migrate_legacy_service(store)  # next startup must not re-import
        self.assertIsNone(store.get(config.KEY_DEVICE_TOKEN))
        self.assertEqual(store.get(config.KEY_LEGACY_MIGRATED), 'true')

    def test_upgrades_obsolete_default_url_and_drops_token(self):
        old = config.OBSOLETE_DEFAULT_SERVER_URLS[0]
        self.fake.items[(config.SERVICE, config.KEY_SERVER_URL)] = old
        self.fake.items[(config.SERVICE, config.KEY_DEVICE_TOKEN)] = 'dt-old'
        store = config.KeyringConfigStore()
        config.upgrade_obsolete_default_url(store)
        self.assertEqual(store.get(config.KEY_SERVER_URL), config.DEFAULT_SERVER_URL)
        self.assertIsNone(store.get(config.KEY_DEVICE_TOKEN))

    def test_default_store_upgrades_obsolete_default_url(self):
        old = config.OBSOLETE_DEFAULT_SERVER_URLS[0]
        self.fake.items[(config.SERVICE, config.KEY_SERVER_URL)] = old
        store = config.default_store()
        self.assertEqual(store.get(config.KEY_SERVER_URL), config.DEFAULT_SERVER_URL)

    def test_keeps_custom_server_url(self):
        self.fake.items[(config.SERVICE, config.KEY_SERVER_URL)] = \
            'http://127.0.0.1:8380'
        store = config.KeyringConfigStore()
        config.upgrade_obsolete_default_url(store)
        self.assertEqual(store.get(config.KEY_SERVER_URL), 'http://127.0.0.1:8380')

    def test_keyring_failure_falls_back_without_crash(self):
        store = config.KeyringConfigStore()
        with mock.patch.dict(sys.modules, {'keyring': _BrokenKeyring()}):
            self.assertIsNone(store.get('server_url'))  # used to AttributeError
            store.set('device_token', 'dt-abc')
            self.assertEqual(store.get('device_token'), 'dt-abc')
            store.delete('device_token')
            self.assertIsNone(store.get('device_token'))
        # fallback is sticky after the first failure
        store.set('server_url', 'https://y')
        self.assertEqual(store.get('server_url'), 'https://y')


if __name__ == '__main__':
    unittest.main()
