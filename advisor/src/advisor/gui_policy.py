"""GUI client version policy provided as advisor configuration.

The minimum supported client version is a deployment setting; advisor never
reads client-repository files.
"""

import logging
import re
import threading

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


def parse_gui_min_supported(value):
    """Build a policy from a configured ``X.Y.Z`` string.

    Empty or missing configuration disables the gate. A non-empty value that is
    not ``X.Y.Z`` is a deployment error and raises ``ValueError`` so advisor
    fails fast instead of silently running without the gate.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f'gui min_supported must be a string, got {value!r}')
    value = value.strip()
    if value == '':
        return None
    if parse_version(value) is None:
        raise ValueError(f'gui min_supported must be X.Y.Z, got {value!r}')
    return GuiPolicy(value)
