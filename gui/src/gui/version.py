"""Version parsing and comparison for the GUI updater.

Only plain ``X.Y.Z`` numbers are accepted; anything else is treated as
"cannot compare" so the caller can fail safe (no prompt, no forced update).
"""

import re

_PATTERN = re.compile(r'^(\d+)\.(\d+)\.(\d+)$')


def parse(value):
    """Return ``(major, minor, patch)`` or ``None`` when not plain ``X.Y.Z``."""
    if not isinstance(value, str):
        return None
    match = _PATTERN.match(value.strip())
    if match is None:
        return None
    return tuple(int(part) for part in match.groups())


def compare(left, right):
    """Return -1/0/1, or ``None`` when either side cannot be parsed."""
    left_parts = parse(left)
    right_parts = parse(right)
    if left_parts is None or right_parts is None:
        return None
    return (left_parts > right_parts) - (left_parts < right_parts)


def is_newer(candidate, current):
    """True only when both parse and ``candidate`` is strictly newer."""
    return compare(candidate, current) == 1
