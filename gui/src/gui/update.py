"""Client update logic: decision, state machine, and background worker.

The decision function is pure and headless. :class:`Updater` owns the
dedicated worker thread; it never touches Controller state directly and only
reports through Qt signals (delivered to the UI thread by Qt's queued
connection).
"""

import logging
import threading

from PySide6.QtCore import QObject, Signal

from . import config as config_mod
from . import platforms
from .update_client import (
    UpdateError,
    asset_for,
    download as download_asset,
    fetch_manifest as fetch_manifest_default,
)
from .version import compare, is_newer, parse

LOG = logging.getLogger(__name__)

KIND_NONE = 'none'
KIND_RECOMMENDED = 'recommended'
KIND_FORCED = 'forced'


def _format(parts):
    return '.'.join(str(part) for part in parts)


def decide(manifest, current_version, *, server_min_supported=None,
           platform_name=None, machine=None):
    """Choose the update action for ``current_version``.

    Priority: server 426 ``min_supported`` > manifest ``min_supported`` >
    manifest ``version``. Unparseable versions compare as "no update", and the
    manifest asset is only offered when it is new enough for the requirement.
    """
    current = parse(current_version)
    if current is None:
        return {'kind': KIND_NONE}
    manifest = manifest if isinstance(manifest, dict) else {}
    manifest_version = manifest.get('version')
    manifest_min = manifest.get('min_supported')

    requirements = []
    for value in (server_min_supported, manifest_min):
        parts = parse(value)
        if parts is not None and parts > current:
            requirements.append(parts)
    if requirements:
        required = max(requirements)
        asset = asset_for(manifest, platform_name=platform_name, machine=machine)
        target = manifest_version
        if parse(manifest_version) is None or compare(manifest_version, _format(required)) == -1:
            target, asset = _format(required), None
        return {'kind': KIND_FORCED, 'version': target,
                'min_supported': _format(required), 'asset': asset,
                'notes_url': manifest.get('notes_url')}

    if is_newer(manifest_version, current_version):
        return {'kind': KIND_RECOMMENDED, 'version': manifest_version,
                'min_supported': manifest_min,
                'asset': asset_for(manifest, platform_name=platform_name,
                                   machine=machine),
                'notes_url': manifest.get('notes_url')}
    return {'kind': KIND_NONE}


class Updater(QObject):
    """Runs manifest fetch, download and prepare() off the UI thread."""

    available = Signal(dict)          # decision (recommended | forced)
    progress = Signal(int, int)       # bytes received, total
    ready = Signal(dict)              # {'decision': ..., 'archive': ...}
    failed = Signal(dict)             # {'stage': ..., 'error': ...}
    state_changed = Signal(str)       # idle|available|downloading|ready|failed

    def __init__(self, store, current_version, *, installer=None,
                 fetch_manifest=None, download=None, update_root=None,
                 parent=None):
        super().__init__(parent)
        self.store = store
        self.current_version = current_version
        self.state = 'idle'
        self._installer = installer
        self._fetch_manifest = fetch_manifest or fetch_manifest_default
        self._download = download or download_asset
        self._update_root = update_root or platforms.update_root
        self._manifest = None
        self._server_min_supported = None
        self._busy = False
        self._lock = threading.Lock()
        self._thread = None

    # -- synchronous core (tests call these directly) -------------------------

    def check_now(self, *, opener=None):
        manifest = self._fetch_manifest(opener=opener)
        self._manifest = manifest
        return self._decide(manifest)

    def _decide(self, manifest):
        return decide(manifest, self.current_version,
                      server_min_supported=self._server_min_supported)

    def note_server_min_supported(self, value):
        """Remember a 426 min_supported; returns the resulting decision."""
        self._server_min_supported = value
        return self._decide(self._manifest)

    def download_now(self, decision, *, opener=None):
        asset = decision.get('asset')
        if not asset:
            raise UpdateError('没有适用于本机的更新包')
        archive = self._download(
            asset, self._update_root(), opener=opener,
            progress=lambda received, total: self.progress.emit(received, total))
        self._installer_or_default().prepare(archive)
        return {'decision': decision, 'archive': str(archive)}

    def commit(self):
        return self._installer_or_default().commit()

    # -- background wrappers (results via queued signals) ---------------------

    def start_check(self):
        return self._spawn(self._run_check)

    def start_download(self, decision):
        return self._spawn(lambda: self._run_download(decision))

    def _spawn(self, work):
        with self._lock:
            if self._busy:
                return False
            self._busy = True
        self._thread = threading.Thread(target=self._run, args=(work,), daemon=True)
        self._thread.start()
        return True

    def _run(self, work):
        try:
            work()
        except Exception:  # noqa: BLE001 - worker thread must not crash the app
            LOG.exception('update worker failed')
        finally:
            with self._lock:
                self._busy = False

    def _run_check(self):
        try:
            decision = self.check_now()
        except UpdateError as exc:
            self._set_state('failed')
            self.failed.emit({'stage': 'check', 'error': str(exc)})
            return
        if decision['kind'] == KIND_NONE:
            self._set_state('idle')
            return
        self._set_state('available')
        self.available.emit(decision)

    def _run_download(self, decision):
        self._set_state('downloading')
        try:
            result = self.download_now(decision)
        except Exception as exc:  # noqa: BLE001 - report download/prepare failure
            LOG.exception('update download failed')
            self._set_state('failed')
            self.failed.emit({'stage': 'download', 'error': str(exc),
                              'decision': decision})
            return
        self._set_state('ready')
        self.ready.emit(result)

    def _installer_or_default(self):
        if self._installer is None:
            raise UpdateError('本平台不支持自动更新')
        return self._installer

    def _set_state(self, state):
        self.state = state
        self.state_changed.emit(state)

    # -- "later" memory -------------------------------------------------------

    def is_deferred(self, decision):
        return decision.get('version') is not None and \
            config_mod.deferred_version(self.store) == decision.get('version')

    def defer(self, decision):
        if decision.get('version'):
            config_mod.save_deferred_version(self.store, decision['version'])
