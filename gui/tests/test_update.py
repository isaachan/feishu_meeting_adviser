"""Update decision, deferred memory, and worker state machine tests."""
import hashlib
import tempfile
import unittest
from pathlib import Path

from gui import config as config_mod
from gui.update_client import UpdateError

try:
    import PySide6  # noqa: F401
    PYSIDE_READY = True
except ImportError:
    PYSIDE_READY = False

if PYSIDE_READY:
    from gui.update import (
        KIND_FORCED,
        KIND_NONE,
        KIND_RECOMMENDED,
        Updater,
        decide,
    )


def manifest_for(payload=b'pkg', *, version='0.1.6', min_supported='0.1.6'):
    asset = {
        'name': 'pkg.bin',
        'url': 'https://example.test/pkg.bin',
        'sha256': hashlib.sha256(payload).hexdigest(),
        'size': len(payload),
    }
    return {
        'version': version,
        'min_supported': min_supported,
        'notes_url': 'https://example.test/notes',
        'assets': {'macos-arm64': asset, 'windows-x64': dict(asset)},
    }


@unittest.skipUnless(PYSIDE_READY, 'PySide6 not installed')
class DecisionTests(unittest.TestCase):
    def test_no_update_when_current_is_latest(self):
        decision = decide(manifest_for(), '0.1.6', platform_name='darwin',
                          machine='arm64')
        self.assertEqual(decision['kind'], KIND_NONE)

    def test_recommended_when_only_version_is_newer(self):
        decision = decide(manifest_for(version='0.1.6', min_supported='0.1.5'),
                          '0.1.5', platform_name='darwin', machine='arm64')
        self.assertEqual(decision['kind'], KIND_RECOMMENDED)
        self.assertEqual(decision['version'], '0.1.6')
        self.assertIsNotNone(decision['asset'])

    def test_forced_by_manifest_min(self):
        decision = decide(manifest_for(version='0.1.6', min_supported='0.1.6'),
                          '0.1.5', platform_name='darwin', machine='arm64')
        self.assertEqual(decision['kind'], KIND_FORCED)
        self.assertEqual(decision['min_supported'], '0.1.6')
        self.assertIsNotNone(decision['asset'])

    def test_server_min_overrides_and_drops_stale_asset(self):
        decision = decide(manifest_for(version='0.1.6', min_supported='0.1.6'),
                          '0.1.5', server_min_supported='0.1.7',
                          platform_name='darwin', machine='arm64')
        self.assertEqual(decision['kind'], KIND_FORCED)
        self.assertEqual(decision['min_supported'], '0.1.7')
        self.assertEqual(decision['version'], '0.1.7')
        self.assertIsNone(decision['asset'])

    def test_unparseable_current_never_updates(self):
        decision = decide(manifest_for(), 'dev', platform_name='darwin',
                          machine='arm64')
        self.assertEqual(decision['kind'], KIND_NONE)

    def test_unparseable_manifest_version_never_recommends(self):
        decision = decide(manifest_for(version='latest', min_supported='0.1.5'),
                          '0.1.5', platform_name='darwin', machine='arm64')
        self.assertEqual(decision['kind'], KIND_NONE)


class _FakeInstaller:
    def __init__(self):
        self.prepared = []
        self.commits = 0

    def prepare(self, archive):
        self.prepared.append(Path(archive))

    def commit(self):
        self.commits += 1


def _fake_download(asset, dest_dir, *, opener=None, progress=None):
    dest = Path(dest_dir) / asset['name']
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b'payload')
    if progress is not None:
        progress(7, 7)
    return dest


@unittest.skipUnless(PYSIDE_READY, 'PySide6 not installed')
class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = config_mod.MemoryConfigStore()
        self.installer = _FakeInstaller()
        self.manifest = manifest_for()

    def make_updater(self, **kwargs):
        options = {
            'installer': self.installer,
            'fetch_manifest': lambda **_: self.manifest,
            'download': _fake_download,
            'update_root': lambda: Path(self._temp.name),
        }
        options.update(kwargs)
        return Updater(self.store, '0.1.5', **options)

    def test_check_now(self):
        updater = self.make_updater()
        decision = updater.check_now()
        self.assertEqual(decision['kind'], KIND_FORCED)

    def test_note_server_min_supported_forces(self):
        updater = self.make_updater()
        updater.check_now()
        decision = updater.note_server_min_supported('0.1.9')
        self.assertEqual(decision['kind'], KIND_FORCED)
        self.assertEqual(decision['min_supported'], '0.1.9')

    def test_run_check_emits_available(self):
        updater = self.make_updater()
        events = []
        updater.available.connect(events.append)
        updater._run_check()
        self.assertEqual(updater.state, 'available')
        self.assertEqual(events[0]['kind'], KIND_FORCED)

    def test_run_check_failure_emits_failed(self):
        def boom(**_):
            raise UpdateError('offline')
        updater = self.make_updater(fetch_manifest=boom)
        failed = []
        updater.failed.connect(failed.append)
        updater._run_check()
        self.assertEqual(updater.state, 'failed')
        self.assertEqual(failed[0]['stage'], 'check')

    def test_download_prepares_and_emits_ready(self):
        updater = self.make_updater()
        decision = {'kind': KIND_FORCED, 'version': '0.1.6',
                    'min_supported': '0.1.6',
                    'asset': {'name': 'pkg.bin', 'url': 'https://x',
                              'sha256': 'x', 'size': 7}}
        ready = []
        updater.ready.connect(ready.append)
        updater._run_download(decision)
        self.assertEqual(updater.state, 'ready')
        self.assertEqual(self.installer.prepared,
                         [Path(self._temp.name) / 'pkg.bin'])
        self.assertEqual(ready[0]['archive'], str(Path(self._temp.name) / 'pkg.bin'))

    def test_download_failure_emits_failed(self):
        def boom(*args, **kwargs):
            raise UpdateError('bad checksum')
        updater = self.make_updater(download=boom)
        failed = []
        updater.failed.connect(failed.append)
        updater._run_download({'kind': KIND_FORCED, 'asset': {'name': 'pkg.bin'}})
        self.assertEqual(updater.state, 'failed')
        self.assertEqual(failed[0]['stage'], 'download')

    def test_defer_roundtrip(self):
        updater = self.make_updater()
        decision = {'kind': KIND_RECOMMENDED, 'version': '0.1.6'}
        self.assertFalse(updater.is_deferred(decision))
        updater.defer(decision)
        self.assertTrue(updater.is_deferred(decision))
        self.assertEqual(config_mod.deferred_version(self.store), '0.1.6')


if __name__ == '__main__':
    unittest.main()
