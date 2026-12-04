"""Fallback policy for development and CI (non-macOS, non-Windows)."""
from pathlib import Path

from .base import InstallError, ManualUpdateRequired


class GenericInstaller:
    def prepare(self, archive):
        raise ManualUpdateRequired('本平台不支持自动更新，请手动替换安装包')

    def commit(self):
        raise InstallError('没有可应用的更新')


def create_sources(mic_enabled: bool) -> list:
    from recorder.audio.sck_capture import SwiftLoopbackSource
    from recorder.audio.sources import MicSource

    sources: list = [SwiftLoopbackSource('loopback')]
    if mic_enabled:
        sources.append(MicSource('mic'))
    return sources


def capture_root() -> Path:
    return Path.home() / '.local' / 'state' / 'gui' / 'recorder' / 'audio'


def log_root() -> Path:
    return Path.home() / '.local' / 'state' / 'gui' / 'logs'


def update_root() -> Path:
    return Path.home() / '.local' / 'state' / 'gui' / 'updates'


def installer():
    return GenericInstaller()


def close_while_capturing() -> str:
    return 'hide'
