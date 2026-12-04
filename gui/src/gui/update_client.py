"""Update manifest client: fetch ``latest.json`` and download an asset.

Headless and stdlib-only. Remote requests reuse :func:`gui.api._opener_for`
so corporate system proxies keep working; loopback test servers stay direct.
"""

import hashlib
import json
import os
import platform
import sys
from pathlib import Path
from urllib import error, request

from .api import _opener_for

MANIFEST_URL = ('https://github.com/isaachan/feishu_meeting_adviser'
                '/releases/latest/download/latest.json')
USER_AGENT = 'meeting-advisor-gui'
CHUNK_SIZE = 1 << 20


class UpdateError(Exception):
    """Manifest or download failure; ``str`` is safe to show to the user."""


def _request(url):
    return request.Request(url, headers={'User-Agent': USER_AGENT})


def fetch_manifest(*, opener=None, timeout=10.0, url=MANIFEST_URL):
    """Fetch and structurally validate the release manifest."""
    opener = opener or _opener_for(url)
    try:
        with opener.open(_request(url), timeout=timeout) as response:
            raw = response.read()
    except (error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError(f'清单获取失败: {exc}') from exc
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise UpdateError('清单不是合法 JSON') from exc
    return _validate_manifest(payload)


def _validate_manifest(payload):
    if not isinstance(payload, dict):
        raise UpdateError('清单必须是对象')
    for field in ('version', 'min_supported'):
        if not isinstance(payload.get(field), str):
            raise UpdateError(f'清单缺少 {field}')
    assets = payload.get('assets')
    if not isinstance(assets, dict):
        raise UpdateError('清单缺少 assets')
    for key, entry in assets.items():
        if not isinstance(entry, dict):
            raise UpdateError(f'资产 {key} 不是对象')
        for field in ('name', 'url', 'sha256'):
            if not isinstance(entry.get(field), str) or not entry[field]:
                raise UpdateError(f'资产 {key} 缺少 {field}')
        size = entry.get('size')
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise UpdateError(f'资产 {key} 的 size 非法')
        if not entry['url'].startswith('https://'):
            raise UpdateError(f'资产 {key} 的 url 必须是 https')
    return payload


def platform_key(platform_name=None, machine=None):
    """Map this interpreter to a manifest asset key, or ``None``."""
    platform_name = sys.platform if platform_name is None else platform_name
    machine = (platform.machine() if machine is None else machine).lower()
    if platform_name == 'darwin' and machine in ('arm64', 'aarch64'):
        return 'macos-arm64'
    if platform_name == 'win32' and machine in ('amd64', 'x86_64'):
        return 'windows-x64'
    return None


def asset_for(manifest, *, platform_name=None, machine=None):
    """Return this platform's asset, or ``None`` when the manifest omits it."""
    key = platform_key(platform_name, machine)
    if key is None:
        return None
    asset = manifest.get('assets', {}).get(key)
    return asset if isinstance(asset, dict) else None


def download(asset, dest_dir, *, opener=None, timeout=60.0, progress=None):
    """Stream ``asset`` into ``dest_dir``, then verify and atomically rename.

    Writes ``<name>.part`` and only replaces the final file after size and
    sha256 match. A failure removes the partial file. ``progress`` is called
    with ``(received, total)`` after every chunk.
    """
    name = os.path.basename(asset['name'])
    if not name or name in ('.', '..'):
        raise UpdateError('资产文件名非法')
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name
    part = dest_dir / (name + '.part')
    url = asset['url']
    total = asset['size']
    opener = opener or _opener_for(url)
    digest = hashlib.sha256()
    size = 0
    try:
        with opener.open(_request(url), timeout=timeout) as response:
            with part.open('wb') as handle:
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    handle.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    if progress is not None:
                        progress(size, total)
        if size != total:
            raise UpdateError('下载大小与清单不一致')
        if digest.hexdigest().lower() != asset['sha256'].lower():
            raise UpdateError('下载校验和与清单不一致')
        os.replace(part, dest)
    except UpdateError:
        part.unlink(missing_ok=True)
        raise
    except (error.URLError, TimeoutError, OSError) as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f'下载失败: {exc}') from exc
    return dest
