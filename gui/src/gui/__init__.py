"""gui: organizer GUI client (recorder 的图形分发形态).

DESIGN: gui/DESIGN.md. Core logic modules (config/api/login/sessions)
are Qt-free and headless-testable; app.py + ui/ carry the PySide6 glue.
"""

import tomllib
from importlib.metadata import version
from pathlib import Path


def _read_version() -> str:
    src_dir = Path(__file__).resolve().parent.parent
    if src_dir.name == 'src':
        try:
            with (src_dir.parent / 'pyproject.toml').open('rb') as config:
                return tomllib.load(config)['project']['version']
        except FileNotFoundError:
            pass
    # Wheels and desktop bundles carry the metadata generated from pyproject.toml.
    return version('gui')


__version__ = _read_version()
