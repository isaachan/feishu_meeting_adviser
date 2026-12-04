import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from gui.update_client import (
    UpdateError,
    asset_for,
    download,
    fetch_manifest,
    platform_key,
)


def manifest_for(payload, *, version='0.1.6', min_supported='0.1.6', name='pkg.bin',
                 url='https://example.test/pkg.bin'):
    return {
        'version': version,
        'min_supported': min_supported,
        'notes_url': 'https://example.test/notes',
        'assets': {
            'macos-arm64': {
                'name': name,
                'url': url,
                'sha256': hashlib.sha256(payload).hexdigest(),
                'size': len(payload),
            },
            'windows-x64': {
                'name': name,
                'url': url,
                'sha256': hashlib.sha256(payload).hexdigest(),
                'size': len(payload),
            },
        },
    }


class _Response:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):
        if not self._chunks:
            return b''
        return self._chunks.pop(0)


class _Opener:
    def __init__(self, *chunks):
        self._chunks = chunks

    def open(self, req, timeout=None):
        return _Response(self._chunks)


class FetchManifestTests(unittest.TestCase):
    def test_parses_and_validates_manifest(self):
        payload = json.dumps(manifest_for(b'x')).encode()
        result = fetch_manifest(opener=_Opener(payload))
        self.assertEqual(result['version'], '0.1.6')
        self.assertIn('macos-arm64', result['assets'])

    def test_rejects_invalid_json(self):
        with self.assertRaises(UpdateError):
            fetch_manifest(opener=_Opener(b'{not json'))

    def test_rejects_missing_assets_or_fields(self):
        for payload in (
            {'version': '0.1.6', 'min_supported': '0.1.6'},
            {'version': '0.1.6', 'min_supported': '0.1.6', 'assets': []},
            {'version': '0.1.6', 'min_supported': '0.1.6',
             'assets': {'macos-arm64': {'name': 'x', 'url': 'http://x',
                                        'sha256': 'a', 'size': 1}}},
            {'version': '0.1.6', 'min_supported': '0.1.6',
             'assets': {'macos-arm64': {'name': 'x', 'url': 'https://x',
                                        'sha256': 'a', 'size': '1'}}},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(UpdateError):
                    fetch_manifest(opener=_Opener(json.dumps(payload).encode()))


class PlatformSelectionTests(unittest.TestCase):
    def test_platform_key(self):
        self.assertEqual(platform_key('darwin', 'arm64'), 'macos-arm64')
        self.assertEqual(platform_key('win32', 'AMD64'), 'windows-x64')
        self.assertIsNone(platform_key('linux', 'x86_64'))
        self.assertIsNone(platform_key('darwin', 'x86_64'))

    def test_asset_for(self):
        manifest = manifest_for(b'x')
        self.assertIsNotNone(asset_for(manifest, platform_name='darwin', machine='arm64'))
        self.assertIsNone(asset_for(manifest, platform_name='linux', machine='x86_64'))

    def test_asset_for_missing_key_is_none(self):
        manifest = {'assets': {}}
        self.assertIsNone(asset_for(manifest, platform_name='win32', machine='amd64'))


class DownloadTests(unittest.TestCase):
    def test_downloads_verifies_and_renames(self):
        payload = b'hello update'
        asset = manifest_for(payload)['assets']['windows-x64']
        with tempfile.TemporaryDirectory() as tmp:
            dest = download(asset, tmp, opener=_Opener(payload[:4], payload[4:]))
            self.assertEqual(dest.read_bytes(), payload)
            self.assertFalse(dest.with_name(dest.name + '.part').exists())

    def test_checksum_mismatch_removes_partial(self):
        payload = b'hello update'
        asset = dict(manifest_for(payload)['assets']['windows-x64'])
        asset['sha256'] = '0' * 64
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UpdateError):
                download(asset, tmp, opener=_Opener(payload))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_size_mismatch_removes_partial(self):
        payload = b'hello update'
        asset = dict(manifest_for(payload)['assets']['windows-x64'])
        asset['size'] = len(payload) + 1
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UpdateError):
                download(asset, tmp, opener=_Opener(payload))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_rejects_traversal_name(self):
        asset = manifest_for(b'x')['assets']['windows-x64']
        asset = dict(asset)
        asset['name'] = '../escape'
        with tempfile.TemporaryDirectory() as tmp:
            # basename() collapses the traversal; the file stays under dest_dir.
            dest = download(asset, tmp, opener=_Opener(b'x'))
            self.assertEqual(dest, Path(tmp) / 'escape')
            self.assertTrue(dest.exists())


if __name__ == '__main__':
    unittest.main()
