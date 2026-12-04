"""Installer handoff tests: Windows rename sequence and macOS helper."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from gui.platforms.base import InstallError, ManualUpdateRequired
from gui.platforms.generic import GenericInstaller
from gui.platforms.macos import MacInstaller
from gui.platforms.windows import WindowsInstaller


class GenericInstallerTests(unittest.TestCase):
    def test_manual_fallback(self):
        installer = GenericInstaller()
        with self.assertRaises(ManualUpdateRequired):
            installer.prepare(Path('/tmp/archive'))
        with self.assertRaises(InstallError):
            installer.commit()


class WindowsInstallerTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.exe = self.root / 'MeetingAdvisor.exe'
        self.exe.write_bytes(b'old')
        self.archive = self.root / 'download.exe'
        self.archive.write_bytes(b'new')
        self.spawned = []

    def make(self, *, spawner=None, replace=None):
        def default_spawner(exe):
            self.spawned.append(Path(exe))
        return WindowsInstaller(
            executable=self.exe, spawner=spawner or default_spawner,
            replace=replace, frozen=True)

    def test_prepare_stages_new_file(self):
        installer = self.make()
        new = installer.prepare(self.archive)
        self.assertEqual(new, self.root / 'MeetingAdvisor.exe.new')
        self.assertEqual(new.read_bytes(), b'new')

    def test_commit_replaces_and_spawns(self):
        installer = self.make()
        installer.prepare(self.archive)
        self.assertEqual(installer.commit(), 'applied')
        self.assertEqual(self.exe.read_bytes(), b'new')
        self.assertEqual((self.root / 'MeetingAdvisor.exe.old').read_bytes(), b'old')
        self.assertFalse((self.root / 'MeetingAdvisor.exe.new').exists())
        self.assertEqual(self.spawned, [self.exe])

    def test_step1_failure_leaves_original(self):
        def replace(src, dst):
            raise OSError('locked')
        installer = self.make(replace=replace)
        installer.prepare(self.archive)
        with self.assertRaises(InstallError):
            installer.commit()
        self.assertEqual(self.exe.read_bytes(), b'old')
        self.assertFalse((self.root / 'MeetingAdvisor.exe.new').exists())

    def test_step2_failure_rolls_back(self):
        calls = []

        def replace(src, dst):
            calls.append((Path(src), Path(dst)))
            if len(calls) == 2:
                raise OSError('locked')
            os.replace(src, dst)

        installer = self.make(replace=replace)
        installer.prepare(self.archive)
        with self.assertRaises(InstallError):
            installer.commit()
        self.assertEqual(self.exe.read_bytes(), b'old')
        self.assertFalse((self.root / 'MeetingAdvisor.exe.old').exists())
        self.assertTrue((self.root / 'MeetingAdvisor.exe.new').exists())

    def test_step2_and_rollback_failure_reports_paths(self):
        calls = []

        def replace(src, dst):
            calls.append((Path(src), Path(dst)))
            if len(calls) >= 2:
                raise OSError('locked')
            os.replace(src, dst)

        installer = self.make(replace=replace)
        installer.prepare(self.archive)
        with self.assertRaises(InstallError) as caught:
            installer.commit()
        self.assertIn('MeetingAdvisor.exe.old', str(caught.exception))
        self.assertFalse(self.exe.exists())
        self.assertTrue((self.root / 'MeetingAdvisor.exe.old').exists())

    def test_spawn_failure_defers(self):
        def spawner(exe):
            raise OSError('cannot launch')
        installer = self.make(spawner=spawner)
        installer.prepare(self.archive)
        self.assertEqual(installer.commit(), 'deferred')
        self.assertEqual(self.exe.read_bytes(), b'new')

    def test_commit_without_prepare(self):
        installer = self.make()
        with self.assertRaises(InstallError):
            installer.commit()

    def test_non_frozen_is_manual(self):
        installer = WindowsInstaller(executable=self.exe, frozen=False)
        with self.assertRaises(ManualUpdateRequired):
            installer.prepare(self.archive)


class MacInstallerTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.app = self.root / 'Applications' / 'Foo.app'
        self.exe = self.app / 'Contents' / 'MacOS' / 'Foo'
        self.exe.parent.mkdir(parents=True)
        self.exe.write_text('old', encoding='utf-8')
        self.archive = self.root / 'download.zip'
        self.archive.write_bytes(b'zip')
        self.spawned = []

    def make(self, *, runner=None, spawner=None, executable=None, frozen=True,
             log_root=None):
        def default_runner(*args, **kwargs):
            return SimpleNamespace(returncode=1, stdout='', stderr='')

        def default_spawner(helper, log_path):
            self.spawned.append((helper, log_path))

        return MacInstaller(
            executable=executable or self.exe,
            runner=runner or default_runner,
            spawner=spawner or default_spawner,
            log_root_fn=log_root or (lambda: self.root / 'logs'),
            frozen=frozen, tmp_dir=self.root)

    def test_prepare_writes_valid_helper(self):
        helper = self.make().prepare(self.archive)
        self.assertTrue(helper.is_file())
        self.assertTrue(os.access(helper, os.X_OK))
        script = helper.read_text(encoding='utf-8')
        self.assertIn(str(self.app), script)
        self.assertIn(str(self.archive), script)
        self.assertIn(f'{self.app}.bak', script)
        subprocess.run(['sh', '-n', str(helper)], check=True)

    def test_commit_spawns_helper_with_log(self):
        installer = self.make()
        installer.prepare(self.archive)
        self.assertEqual(installer.commit(), 'applied')
        helper, log_path = self.spawned[0]
        self.assertEqual(log_path, self.root / 'logs' / 'gui.log')

    def test_non_frozen_is_manual(self):
        installer = self.make(frozen=False)
        with self.assertRaises(ManualUpdateRequired):
            installer.prepare(self.archive)

    def test_translocated_app_is_manual(self):
        exe = self.root / 'AppTranslocation' / 'x' / 'Foo.app' / 'Contents' / 'MacOS' / 'Foo'
        exe.parent.mkdir(parents=True)
        exe.write_text('old', encoding='utf-8')
        installer = self.make(executable=exe)
        with self.assertRaises(ManualUpdateRequired):
            installer.prepare(self.archive)

    def test_quarantined_app_is_manual(self):
        def runner(*args, **kwargs):
            return SimpleNamespace(returncode=0, stdout='0081', stderr='')
        installer = self.make(runner=runner)
        with self.assertRaises(ManualUpdateRequired):
            installer.prepare(self.archive)

    def test_commit_without_prepare(self):
        with self.assertRaises(ManualUpdateRequired):
            self.make().commit()


if __name__ == '__main__':
    unittest.main()
