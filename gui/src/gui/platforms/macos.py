"""macOS policy: SCK loopback, mute-gated Feishu mic, Application Support."""
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from .base import ManualUpdateRequired

EXTRACTED_BUNDLE = 'MeetingAdvisor.app'


def create_sources(mic_enabled: bool) -> list:
    from recorder.audio.macos_mic import MacFeishuMicSource
    from recorder.audio.sck_capture import SwiftLoopbackSource

    sources: list = [SwiftLoopbackSource('loopback')]
    if mic_enabled:
        sources.append(MacFeishuMicSource('mic'))
    return sources


def capture_root() -> Path:
    return Path.home() / 'Library' / 'Application Support' / 'gui' / 'recorder' / 'audio'


def log_root() -> Path:
    return Path.home() / 'Library' / 'Application Support' / 'gui' / 'logs'


def update_root() -> Path:
    return Path.home() / 'Library' / 'Application Support' / 'gui' / 'updates'


def close_while_capturing() -> str:
    return 'hide'


def _locate_bundle(executable):
    path = Path(executable).resolve()
    for parent in path.parents:
        if parent.suffix == '.app':
            return parent
    return None


def _default_spawner(helper, log_path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open('a', encoding='utf-8') as log:
        subprocess.Popen(['/bin/sh', str(helper)], stdout=log, stderr=log,
                         start_new_session=True, close_fds=True)


HELPER = """#!/bin/sh
set -eu
pid={pid}
app={app}
archive={archive}
backup={backup}
extracted={extracted}
i=0
while kill -0 "$pid" 2>/dev/null; do
    i=$((i + 1))
    if [ "$i" -ge 600 ]; then
        echo "timed out waiting for app $pid to exit" >&2
        exit 1
    fi
    sleep 0.1
done
rm -rf "$backup"
mv "$app" "$backup"
if ! ditto -x -k "$archive" "$(dirname "$app")"; then
    echo "failed to extract $archive" >&2
    mv "$backup" "$app"
    exit 1
fi
if [ "$extracted" != "$app" ]; then
    if ! mv "$extracted" "$app"; then
        echo "failed to rename extracted bundle" >&2
        rm -rf "$extracted"
        mv "$backup" "$app"
        exit 1
    fi
fi
rm -rf "$backup"
open "$app"
"""


class MacInstaller:
    """Handoff helper runs after this process exits and replaces the bundle."""

    def __init__(self, *, executable=None, runner=None, spawner=None,
                 log_root_fn=None, frozen=None, tmp_dir=None):
        self.executable = Path(executable or sys.executable)
        self._runner = runner or subprocess.run
        self._spawner = spawner or _default_spawner
        self._log_root = log_root_fn or log_root
        self._frozen = getattr(sys, 'frozen', False) if frozen is None else frozen
        self._tmp_dir = tmp_dir
        self._helper = None

    def _locate_app(self):
        if not self._frozen:
            raise ManualUpdateRequired('开发模式不支持自动更新，请手动替换应用')
        app = _locate_bundle(self.executable)
        if app is None:
            raise ManualUpdateRequired('无法定位 .app 安装目录，请手动替换应用')
        if 'AppTranslocation' in str(app):
            raise ManualUpdateRequired('应用正在 App Translocation 中运行，请移动到「应用程序」后再试')
        if not os.access(app.parent, os.W_OK):
            raise ManualUpdateRequired('安装目录不可写，请手动替换应用')
        if self._has_quarantine(app):
            raise ManualUpdateRequired('应用带有 quarantine 属性，请手动替换应用')
        return app

    def _has_quarantine(self, app):
        try:
            result = self._runner(
                ['xattr', '-p', 'com.apple.quarantine', str(app)],
                capture_output=True, text=True)
        except OSError:
            return False
        return getattr(result, 'returncode', 1) == 0

    def prepare(self, archive):
        app = self._locate_app()
        workdir = Path(tempfile.mkdtemp(prefix='meetingadvisor-update-',
                                        dir=self._tmp_dir))
        extracted = app.parent / EXTRACTED_BUNDLE
        backup = app.with_name(app.name + '.bak')
        script = HELPER.format(
            pid=os.getpid(),
            app=shlex.quote(str(app)),
            archive=shlex.quote(str(archive)),
            backup=shlex.quote(str(backup)),
            extracted=shlex.quote(str(extracted)),
        )
        helper = workdir / 'apply-update.sh'
        helper.write_text(script, encoding='utf-8')
        helper.chmod(0o755)
        self._helper = helper
        return helper

    def commit(self):
        if self._helper is None:
            raise ManualUpdateRequired('更新尚未准备完成，请重新下载')
        self._spawner(self._helper, self._log_root() / 'gui.log')
        return 'applied'


def installer():
    return MacInstaller()
