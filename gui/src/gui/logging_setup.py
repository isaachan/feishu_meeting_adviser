"""Local-only GUI diagnostics: rotating file log plus crash hooks.

Everything is written under the platform app-data directory
(``platforms.log_root()``, or ``GUI_LOG_DIR`` when set); nothing is uploaded.
Daily files are kept for ``RETENTION_DAYS`` days. Logging is best-effort: a
failure to open the log file never prevents the app from starting.

Crash hooks cover the cases that would otherwise leave no trace in a frozen
windowed build (stdout/stderr point at ``os.devnull``):
* uncaught exceptions on the main thread, worker threads, and unraisable ones;
* Qt warnings/critical/fatal messages;
* native crashes (segfault/abort) via ``faulthandler``.
"""
from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path

from . import platforms

RETENTION_DAYS = 7
LOG_FILENAME = 'gui.log'
FATAL_FILENAME = 'gui-fatal.log'
FORMAT = ('%(asctime)s.%(msecs)03d %(levelname)-7s [%(threadName)s] '
          '%(name)s: %(message)s')
DATEFMT = '%Y-%m-%d %H:%M:%S'

_configured_dir: Path | None = None
_owned_handlers: list[logging.Handler] = []
_fatal_handle = None
_qt_handler = None
_hooks_installed = False
_original_excepthook = sys.excepthook
_original_threading_excepthook = threading.excepthook
_original_unraisablehook = sys.unraisablehook

LOG = logging.getLogger(__name__)


def log_directory() -> Path:
    """Directory for local logs; ``GUI_LOG_DIR`` overrides the platform root."""
    override = os.environ.get('GUI_LOG_DIR')
    if override:
        return Path(override).expanduser()
    return platforms.log_root()


def prune_old_logs(log_dir, retention_days: int = RETENTION_DAYS, *,
                   now: float | None = None) -> list[Path]:
    """Delete ``gui*.log`` files older than ``retention_days``; return removed."""
    cutoff = (now if now is not None else time.time()) - retention_days * 86_400
    removed: list[Path] = []
    try:
        candidates = list(Path(log_dir).glob('gui.log*'))
        candidates += list(Path(log_dir).glob(FATAL_FILENAME + '*'))
    except OSError:
        return removed
    for path in candidates:
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                removed.append(path)
        except OSError:
            continue
    return removed


def setup_logging(log_dir=None, *,
                  retention_days: int = RETENTION_DAYS) -> Path | None:
    """Install file logging and crash hooks; returns the log dir (or None).

    Safe to call more than once: a repeated call for the same directory is a
    no-op, and a call for a different directory swaps the GUI-owned handlers.
    """
    global _configured_dir
    target = Path(log_dir).expanduser() if log_dir is not None else log_directory()
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    if _configured_dir == target and _owned_handlers:
        return target

    _clear_owned_handlers()
    prune_old_logs(target, retention_days)

    handler = logging.handlers.TimedRotatingFileHandler(
        target / LOG_FILENAME, when='midnight', backupCount=retention_days,
        encoding='utf-8', delay=True)
    handler.setFormatter(logging.Formatter(FORMAT, DATEFMT))
    handler.setLevel(logging.INFO)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    _owned_handlers.append(handler)

    if not getattr(sys, 'frozen', False) and sys.stderr is not None:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(logging.Formatter(FORMAT, DATEFMT))
        stream.setLevel(logging.INFO)
        root.addHandler(stream)
        _owned_handlers.append(stream)

    _configured_dir = target
    _install_crash_hooks(target)
    LOG.info('logging started dir=%s pid=%d platform=%s frozen=%s',
             target, os.getpid(), sys.platform, getattr(sys, 'frozen', False))
    return target


def reset_logging() -> None:
    """Remove handlers/hooks installed by :func:`setup_logging` (tests/shutdown)."""
    global _configured_dir, _hooks_installed
    _clear_owned_handlers()
    _configured_dir = None
    if _hooks_installed:
        sys.excepthook = _original_excepthook
        threading.excepthook = _original_threading_excepthook
        sys.unraisablehook = _original_unraisablehook
        _hooks_installed = False


def _clear_owned_handlers() -> None:
    global _fatal_handle
    root = logging.getLogger()
    for handler in _owned_handlers:
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # noqa: BLE001  (best-effort cleanup)
            pass
    _owned_handlers.clear()
    if _fatal_handle is not None:
        try:
            faulthandler.disable()
        except Exception:  # noqa: BLE001
            pass
        try:
            _fatal_handle.close()
        except Exception:  # noqa: BLE001
            pass
        _fatal_handle = None


def _install_crash_hooks(log_dir: Path) -> None:
    global _fatal_handle, _hooks_installed
    if not _hooks_installed:
        sys.excepthook = _excepthook
        threading.excepthook = _threading_excepthook
        sys.unraisablehook = _unraisablehook
        _install_qt_handler()
        _hooks_installed = True
    try:
        handle = open(Path(log_dir) / FATAL_FILENAME, 'a', encoding='utf-8')
        faulthandler.enable(file=handle, all_threads=True)
        handle.write(f'\n=== gui started {time.ctime()} pid={os.getpid()} ===\n')
        handle.flush()
    except (OSError, ValueError):
        LOG.warning('faulthandler unavailable', exc_info=True)
        return
    _fatal_handle = handle


def _excepthook(exc_type, exc, tb):
    if not issubclass(exc_type, SystemExit):
        try:
            LOG.critical('uncaught exception', exc_info=(exc_type, exc, tb))
        except Exception:  # noqa: BLE001  (never mask the original failure)
            pass
    _original_excepthook(exc_type, exc, tb)


def _threading_excepthook(args):
    if not issubclass(args.exc_type, SystemExit):
        try:
            LOG.critical('uncaught exception in thread %s',
                         getattr(args.thread, 'name', '?'),
                         exc_info=(args.exc_type, args.exc_value,
                                   args.exc_traceback))
        except Exception:  # noqa: BLE001
            pass
    _original_threading_excepthook(args)


def _unraisablehook(unraisable):
    try:
        LOG.error('unraisable exception: %s', unraisable.err_msg,
                  exc_info=(unraisable.exc_type, unraisable.exc_value,
                            unraisable.exc_traceback))
    except Exception:  # noqa: BLE001
        pass
    _original_unraisablehook(unraisable)


def _install_qt_handler() -> None:
    global _qt_handler
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    except ImportError:
        return
    levels = {QtMsgType.QtDebugMsg: logging.DEBUG,
              QtMsgType.QtInfoMsg: logging.INFO,
              QtMsgType.QtWarningMsg: logging.WARNING,
              QtMsgType.QtCriticalMsg: logging.ERROR,
              QtMsgType.QtFatalMsg: logging.CRITICAL}
    qt_log = logging.getLogger('gui.qt')

    def handler(mode, context, message):
        try:
            location = (f' ({context.file}:{context.line})'
                        if context.file else '')
            qt_log.log(levels.get(mode, logging.INFO), '%s%s', message, location)
            if mode == QtMsgType.QtFatalMsg:
                for installed in logging.getLogger().handlers:
                    installed.flush()
        except Exception:  # noqa: BLE001  (Qt must never crash on logging)
            pass

    _qt_handler = handler  # keep a reference: Qt does not own the callback
    qInstallMessageHandler(handler)
