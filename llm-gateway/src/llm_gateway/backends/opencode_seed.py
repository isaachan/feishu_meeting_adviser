"""Copy validated OpenCode artifacts into runs and harvest them for reuse."""
import logging
import os
from pathlib import Path
import shutil
import stat

from .._private import FileLock, LockBusy, LockError, private_directory

LOG = logging.getLogger(__name__)

# Seeded OpenCode artifacts and their sanity caps (bytes / entries).
SEED_MODELS_MAX_BYTES = 20 * 1024 * 1024
SEED_RG_MAX_BYTES = 32 * 1024 * 1024
SEED_PACKAGE_MAX_BYTES = 64 * 1024
SEED_LOCK_MAX_BYTES = 8 * 1024 * 1024
SEED_NODE_MODULES_MAX_BYTES = 256 * 1024 * 1024
SEED_NODE_MODULES_MAX_FILES = 30000


class OpenCodeSeeder:
    def __init__(self, seed_dir: Path | None):
        self.seed_dir = seed_dir

    def seed(self, runtime: Path | None):
        """Copy network-fetched OpenCode artifacts into the fresh runtime.

        Empty per-run XDG stores make opencode fetch its model catalog from
        models.opencode.ai, ripgrep from GitHub and the plugin dependency tree
        from npm while a decision is in flight; stalled egress freezes the
        decision. Artifacts harvested from an earlier successful run keep the
        decision path network-free. Best effort: a skipped seed only restores
        the old fetch behavior.
        """
        if self.seed_dir is None or runtime is None:
            return
        seed = self.seed_dir
        if seed.is_symlink() or not seed.is_dir():
            if seed.is_symlink():
                LOG.warning('opencode seed ignored (symlink): %s', seed)
            return
        cache = runtime / 'cache' / 'opencode'
        config = runtime / 'config' / 'opencode'
        # A current mtime matters: models-dev treats the copy as fresh for
        # five minutes and skips even its background refresh.
        self._seed_file(seed / 'models.json', cache / 'models.json',
                        SEED_MODELS_MAX_BYTES, 0o600, fresh_mtime=True)
        self._seed_file(seed / 'rg', cache / 'bin' / 'rg', SEED_RG_MAX_BYTES, 0o700)
        self._seed_file(seed / 'package.json', config / 'package.json',
                        SEED_PACKAGE_MAX_BYTES, 0o600)
        self._seed_file(seed / 'package-lock.json', config / 'package-lock.json',
                        SEED_LOCK_MAX_BYTES, 0o600)
        self._seed_tree(seed / 'node_modules', config / 'node_modules')

    def _seed_file(self, source: Path, target: Path, limit: int, mode: int, *,
                   fresh_mtime: bool = False):
        try:
            if target.exists() or source.is_symlink() or not source.is_file():
                return
            if source.stat().st_size > limit:
                LOG.warning('opencode seed item skipped (too large): %s', source.name)
                return
            private_directory(target.parent)
            shutil.copyfile(source, target)
            os.chmod(target, mode)
            if fresh_mtime:
                os.utime(target)
        except OSError:
            LOG.warning('opencode seed item skipped: %s', source.name, exc_info=True)

    def _seed_tree(self, source: Path, target: Path):
        try:
            if target.exists() or source.is_symlink() or not source.is_dir():
                return
            private_directory(target.parent)
            shutil.copytree(source, target, symlinks=True)
        except OSError:
            LOG.warning('opencode seed item skipped: node_modules', exc_info=True)

    def harvest(self, runtime: Path | None, request_id: str | None = None):
        """Persist this run's fetched artifacts as the seed for later runs.

        Called after a successful decision, before the runtime cleanup: the
        artifacts opencode fetched are copied into a staging directory and
        swapped into the seed path under a file lock. Re-harvests when the
        plugin manifest drifts (e.g. after an opencode upgrade).
        """
        if self.seed_dir is None or runtime is None:
            return
        cache = runtime / 'cache' / 'opencode'
        config = runtime / 'config' / 'opencode'
        items = [(cache / 'models.json', 'models.json'),
                 (cache / 'bin' / 'rg', 'rg'),
                 (config / 'package.json', 'package.json'),
                 (config / 'package-lock.json', 'package-lock.json'),
                 (config / 'node_modules', 'node_modules')]
        try:
            manifest = (config / 'package.json').read_text() \
                if (config / 'package.json').is_file() else None
        except OSError:
            return
        lock_path = self.seed_dir.parent / (self.seed_dir.name + '.locks') / 'harvest.lock'
        staging = self.seed_dir.with_name(f'{self.seed_dir.name}.new-{os.getpid()}')
        replaced = self.seed_dir.with_name(f'{self.seed_dir.name}.old-{os.getpid()}')
        try:
            with FileLock(lock_path):
                try:
                    seeded_manifest = (self.seed_dir / 'package.json').read_text() \
                        if (self.seed_dir / 'package.json').is_file() else None
                except OSError:
                    seeded_manifest = None
                complete = all((self.seed_dir / name).exists() for _, name in items)
                if complete and (manifest is None or manifest == seeded_manifest):
                    return
                shutil.rmtree(staging, ignore_errors=True)
                private_directory(staging)
                copied = []
                for source, name in items:
                    if source.is_symlink() or not source.exists():
                        continue
                    if name == 'node_modules':
                        if self._harvest_tree(source, staging / 'node_modules'):
                            copied.append(name)
                    else:
                        shutil.copyfile(source, staging / name)
                        copied.append(name)
                if not copied:
                    shutil.rmtree(staging, ignore_errors=True)
                    return
                shutil.rmtree(replaced, ignore_errors=True)
                if self.seed_dir.exists():
                    os.rename(self.seed_dir, replaced)
                os.rename(staging, self.seed_dir)
                shutil.rmtree(replaced, ignore_errors=True)
                LOG.info('opencode seed harvested: items=%s request_id=%s',
                         ','.join(copied), request_id or '-')
        except (LockBusy, LockError):
            return
        except OSError:
            LOG.warning('opencode seed harvest skipped', exc_info=True)
            shutil.rmtree(staging, ignore_errors=True)

    def _harvest_tree(self, source: Path, target: Path) -> bool:
        """Copy a dependency tree after validating it against the sanity caps."""
        entries = 0
        total = 0
        for root, dirs, files in os.walk(source):
            for name in dirs + files:
                try:
                    info = (Path(root) / name).lstat()
                except OSError:
                    return False
                if stat.S_ISLNK(info.st_mode):
                    continue
                total += info.st_size
                entries += 1
        if entries > SEED_NODE_MODULES_MAX_FILES or total > SEED_NODE_MODULES_MAX_BYTES:
            LOG.warning('opencode seed node_modules not harvested '
                        '(%s bytes, %s entries)', total, entries)
            return False
        try:
            shutil.copytree(source, target, symlinks=True)
        except OSError:
            LOG.warning('opencode seed node_modules not harvested', exc_info=True)
            return False
        return True

