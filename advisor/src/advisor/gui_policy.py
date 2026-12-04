"""GUI client version policy loaded from ``[tool.gui.release]``.

The file is treated as data (``tomllib``); advisor never imports gui code.
"""

import logging
import re
import threading
import tomllib
from pathlib import Path

LOG = logging.getLogger(__name__)

_VERSION = re.compile(r'^(\d+)\.(\d+)\.(\d+)$')


def parse_version(value):
    """Return ``(major, minor, patch)`` or ``None`` when unparseable."""
    if not isinstance(value, str):
        return None
    match = _VERSION.match(value.strip())
    if match is None:
        return None
    return int(match[1]), int(match[2]), int(match[3])


class GuiPolicy:
    def __init__(self, min_supported):
        self.min_supported = min_supported
        parsed = parse_version(min_supported)
        self._min: tuple[int, int, int] = parsed or (0, 0, 0)
        self._warned = set()
        self._lock = threading.Lock()

    def check(self, client_version):
        """Return the normalized client version when blocked, else ``None``."""
        parts = parse_version(client_version)
        normalized = client_version.strip() if parts is not None else '0.0.0'
        if parts is None:
            parts = (0, 0, 0)
        if parts < self._min:
            return normalized
        return None

    def note_rejection(self, path, client_version):
        """WARNING once per client version; DEBUG for repeats."""
        with self._lock:
            first = client_version not in self._warned
            if first:
                self._warned.add(client_version)
        level = logging.WARNING if first else logging.DEBUG
        LOG.log(level,
                'gui version gate rejected %s client_version=%s min_supported=%s',
                path, client_version, self.min_supported)


def load_gui_policy(path):
    """Load ``min_supported``; ``None`` path or empty section means no gate."""
    if path is None:
        return None
    policy_path = Path(path)
    try:
        data = tomllib.loads(policy_path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise ValueError(f'gui policy file not found: {policy_path}') from None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f'cannot read gui policy {policy_path}: {exc}') from None
    release = data.get('tool', {}).get('gui', {}).get('release', {})
    if not isinstance(release, dict):
        raise ValueError(f'{policy_path}: [tool.gui.release] must be a table')
    value = release.get('min_supported')
    if value is None or value == '':
        return None
    if not isinstance(value, str) or parse_version(value) is None:
        raise ValueError(
            f'{policy_path}: min_supported must be X.Y.Z, got {value!r}')
    return GuiPolicy(value)
