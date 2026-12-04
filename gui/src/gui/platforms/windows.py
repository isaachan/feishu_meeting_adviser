"""Windows policy: process loopback, default mic, LocalAppData, block close."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .base import InstallError, ManualUpdateRequired


def create_sources(mic_enabled: bool) -> list:
    from recorder.audio.windows_loopback import WindowsLoopbackSource
    from recorder.audio.windows_mic import WindowsMicSource

    sources: list = [WindowsLoopbackSource()]
    if mic_enabled:
        sources.append(WindowsMicSource())
    return sources


def capture_root() -> Path:
    base = os.environ.get('LOCALAPPDATA')
    root = Path(base) if base else Path.home() / 'AppData' / 'Local'
    return root / 'gui' / 'recorder' / 'audio'


def log_root() -> Path:
    base = os.environ.get('LOCALAPPDATA')
    root = Path(base) if base else Path.home() / 'AppData' / 'Local'
    return root / 'gui' / 'logs'


def update_root() -> Path:
    base = os.environ.get('LOCALAPPDATA')
    root = Path(base) if base else Path.home() / 'AppData' / 'Local'
    return root / 'gui' / 'updates'


def close_while_capturing() -> str:
    return 'block'


def _default_spawner(executable):
    subprocess.Popen([str(executable)], close_fds=True)


class WindowsInstaller:
    """onefile exe can be renamed while running but not overwritten."""

    def __init__(self, *, executable=None, spawner=None, replace=None,
                 frozen=None):
        self.executable = Path(executable or sys.executable)
        self._spawner = spawner or _default_spawner
        self._replace = replace or os.replace
        self._frozen = getattr(sys, 'frozen', False) if frozen is None else frozen

    def prepare(self, archive):
        if not self._frozen:
            raise ManualUpdateRequired('开发模式不支持自动更新，请手动替换程序')
        if not os.access(self.executable.parent, os.W_OK):
            raise ManualUpdateRequired('安装目录不可写，请手动替换程序')
        new = self._sibling('.new')
        shutil.copyfile(archive, new)
        return new

    def commit(self):
        exe = self.executable
        new = self._sibling('.new')
        old = self._sibling('.old')
        if not new.exists():
            raise InstallError('没有待应用的更新，请重新下载')
        try:
            if old.exists():
                old.unlink()
            self._replace(exe, old)
        except OSError as exc:
            new.unlink(missing_ok=True)
            raise InstallError(f'无法备份当前版本：{exc}') from exc
        try:
            self._replace(new, exe)
        except OSError as exc:
            try:
                self._replace(old, exe)
            except OSError as rollback:
                raise InstallError(
                    f'替换失败且回滚失败，请手动把 {old} 改名为 {exe}'
                    f'（{rollback}）') from exc
            raise InstallError(f'无法替换为新版本：{exc}') from exc
        try:
            self._spawner(exe)
        except OSError:
            return 'deferred'
        return 'applied'

    def _sibling(self, suffix):
        return self.executable.with_name(self.executable.name + suffix)


def installer():
    return WindowsInstaller()
