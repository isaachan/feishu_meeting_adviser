"""Qt application glue: controller (state machine) + main window.

Synchronous core methods (do_*) are headless-testable; their async wrappers
(run in a worker thread, marshal back via queued signals) plus QTimer wiring
make the UI responsive. HTTP calls block only inside the worker thread.
"""
import logging
import sys
import threading
from typing import cast

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QMainWindow, QMessageBox,
                               QStackedWidget)

from . import __version__
from . import config as config_mod
from . import platforms
from .api import ApiError, GuiApiClient, NetworkError
from .login import LoginFlow
from .sessions import normalize_sessions
from .ui.pages import DashboardPage, LoginPage, SettingsDialog
from .ui.tray import IDLE_COLOR, TrayIcon, brand_icon
from .ui.update import DownloadDialog, ForcedDialog, RecommendedDialog
from .update import KIND_FORCED, KIND_RECOMMENDED, Updater

LOG = logging.getLogger(__name__)

LOGIN_POLL_INTERVAL_MS = 2500
SESSION_POLL_INTERVAL_MS = 10_000
SESSION_POLL_CAPTURING_MS = 5_000
CAPTURE_STATS_INTERVAL_MS = 1_000
UPDATE_CHECK_INTERVAL_MS = 4 * 60 * 60 * 1000
UPDATE_CHECK_DELAY_MS = 3_000
RELEASES_URL = ('https://github.com/isaachan/feishu_meeting_adviser'
                '/releases')
LOGIN_WINDOW_SIZE = (380, 220)
MONITOR_WINDOW_SIZE = (120, 120)


def _qt_app():
    """QApplication.instance() typed for pyright (QGuiApplication API)."""
    return cast(QApplication | None, QApplication.instance())


class Controller(QObject):
    """Login, settings, and one session's connection lifecycle."""

    page_changed = Signal(str)          # settings|login|listing|capturing|update_required
    login_started = Signal(dict)        # {login_url, device_code, expires_at}
    login_status = Signal(str)          # human text for the login page
    sessions_updated = Signal(dict)     # normalized snapshot
    offline_changed = Signal(bool)
    update_required = Signal(dict)      # announced once per process {min_supported, ...}
    capture_started = Signal(dict)      # selected session item
    capture_stats = Signal(dict)        # CaptureJob.stats()
    capture_finished = Signal(dict)     # CaptureJob.result

    def __init__(self, store, *, client_factory=None, job_factory=None,
                 capture_out_root=None, parent=None):
        super().__init__(parent)
        self.store = store
        self.client_factory = client_factory or (lambda: GuiApiClient(self.server_url))
        self.job_factory = job_factory
        self.capture_out_root = capture_out_root
        self.state = 'settings'
        self.client = None
        self.flow = None
        self.token = None
        self.offline = False
        self.job = None
        self.update_info = None
        self._auto_attempted_session_id = None
        self._worker_lock = threading.Lock()

    @property
    def capturing(self):
        return self.job is not None and not self.job.finished

    # -- synchronous core (tests call these directly) -------------------------

    @property
    def server_url(self):
        stored = config_mod.load_state(self.store)['server_url']
        return stored or config_mod.DEFAULT_SERVER_URL

    def do_boot(self):
        state = config_mod.load_state(self.store)
        LOG.info('boot: has_token=%s auto_connect=%s',
                 state['device_token'] is not None, state['auto_connect'])
        self._connect()
        if state['device_token'] is None:
            self._start_login()
        else:
            self.token = state['device_token']
            self._enter('listing')

    def do_edit_server(self):
        """Open settings; an active connection keeps running in the background."""
        self._enter('settings')

    def do_save_server(self, url):
        """保存服务器地址：换址清除设备凭据并重新登录；同址直接回列表。"""
        previous = self.server_url
        value = config_mod.normalize_server_url(url)
        if self.capturing:
            if value != previous:
                raise ValueError('请先断开连接，再更改服务器')
            self._enter('capturing')
            return value
        value = config_mod.save_server_url(self.store, url)
        self._connect()
        if value == previous and self.token is not None:
            self._enter('listing')
            return value
        config_mod.clear_device_token(self.store)
        self.token = None
        self._start_login()
        return value

    def do_start_login(self):
        self._connect()
        self._start_login()

    def _start_login(self):
        assert self.client is not None
        self.flow = LoginFlow(self.client)
        try:
            start = self.flow.begin()
        except ApiError as exc:
            if exc.code == 'upgrade_required':
                self.enter_update_required({'min_supported': exc.min_supported})
                return None
            LOG.warning('login start failed: %s', exc)
            self._enter('login')
            self.login_status.emit('暂时连不上服务器，请检查网络后点「刷新登录链接」重试')
            return None
        except NetworkError as exc:
            # 服务器不可达等启动期失败：进登录页给状态与「刷新登录链接」重试，
            # 不让 do_boot 在事件循环启动前崩溃。
            LOG.warning('login start failed: %s', exc)
            self._enter('login')
            self.login_status.emit('暂时连不上服务器，请检查网络后点「刷新登录链接」重试')
            return None
        self._enter('login')
        self.login_started.emit(start)
        return start

    def do_login_tick(self):
        if self.flow is None or not self.flow.in_progress:
            return None
        event = self.flow.tick()
        if event['state'] == 'upgrade_required':
            self.enter_update_required({'min_supported': event.get('min_supported')})
        elif event['state'] == 'awaiting_scan':
            self.login_status.emit('等待授权…')
        elif event['state'] == 'unavailable':
            self.login_status.emit('暂时连不上服务器，重试中…')
        elif event['state'] == 'expired':
            self._start_login()  # refresh the login link automatically
            self.login_status.emit('登录链接已过期，已自动换新，请重新打开链接')
        elif event['state'] == 'completed':
            LOG.info('login completed')
            config_mod.save_device_token(self.store, event['device_token'])
            self.token = event['device_token']
            self.flow = None
            self._enter('listing')
        return event

    def do_poll_sessions(self):
        if self.token is None:
            return None
        if self.client is None:
            self._connect()
        client = self.client
        assert client is not None
        try:
            payload = client.sessions(self.token)
            snapshot = normalize_sessions(payload)
        except ApiError as exc:
            if exc.code == 'bad_token':
                LOG.warning('device token rejected; returning to login')
                self.do_stop_capture()
                config_mod.clear_device_token(self.store)
                self.token = None
                self._start_login()
                return None
            if exc.code == 'upgrade_required':
                self.enter_update_required({'min_supported': exc.min_supported})
                return None
            if not self.offline:
                LOG.warning('session poll failed: %s', exc)
            self._set_offline(True)
            return None
        except NetworkError as exc:
            if not self.offline:
                LOG.warning('session poll failed: %s', exc)
            self._set_offline(True)
            return None
        self._set_offline(False)
        self._auto_stop_ended_session(snapshot)
        self.sessions_updated.emit(snapshot)
        sessions = snapshot['sessions']
        if len(sessions) != 1:
            self._auto_attempted_session_id = None
        elif (self.store.get(config_mod.KEY_AUTO_CONNECT) == 'true' and
              sessions[0]['phase'] == 'running' and self.job is None and
              self.state in ('listing', 'capturing') and
              self._auto_attempted_session_id != sessions[0]['session_id']):
            self._auto_attempted_session_id = sessions[0]['session_id']
            self.do_start_capture(sessions[0])
        return snapshot

    def _auto_stop_ended_session(self, snapshot):
        """会话联动（STATE_MACHINES v2）：采集中的会话不再 running 时干净停止。

        paused（owner 离会）同样停传；恢复 running 后由用户手动重新开始
        （已定 2026-11-16：不自动重录）。
        """
        job = self.job
        if job is None or job.finished:
            return
        if len(snapshot.get('sessions', [])) != 1:
            job.request_stop()
            return
        live = {s['session_id'] for s in snapshot.get('sessions', [])
                if s['phase'] == 'running'}
        if job.session_id not in live:
            job.request_stop()

    def do_logout(self):
        if self.capturing:
            return
        if self.client is None:
            self._connect()
        client = self.client
        assert client is not None
        if self.token is not None:
            try:
                client.logout(self.token)
            except (ApiError, NetworkError):
                pass
        config_mod.clear_device_token(self.store)
        self.token = None
        self._start_login()

    # -- capture (G5) -----------------------------------------------------------

    def _default_job(self, args, out_root):
        from .capture import CaptureJob
        return CaptureJob(args, out_root=out_root)

    def do_start_capture(self, session_item):
        if self.state == 'update_required':
            LOG.warning('capture start rejected: client update required')
            return None
        if self.job is not None and not self.job.finished:
            return None
        if session_item.get('phase') != 'running':
            return None
        args = session_item.get('recorder_command_args')
        if not isinstance(args, dict) or not args.get('session'):
            return None
        args = dict(args)
        args['mic'] = True  # fixed client behavior; no user-facing switch
        factory = self.job_factory or self._default_job
        out_root = self.capture_out_root or platforms.capture_root()
        job = factory(args, out_root)
        self.job = job
        try:
            job.start()
        except Exception:  # noqa: BLE001  (capture setup can fail on local permissions)
            LOG.exception('capture startup failed')
            self.job = None
            self.capture_finished.emit({'error': '连接失败，请检查系统权限'})
            return None
        LOG.info('capture started')
        self._enter('capturing')
        self.capture_started.emit(session_item)
        return job

    def do_stop_capture(self):
        job = self.job
        if job is not None and not job.finished:
            job.request_stop()

    def poll_capture_stats(self):
        job = self.job
        if job is None:
            return None
        stats = job.stats()
        self.capture_stats.emit(stats)
        if job.finished:
            result = job.result
            LOG.info('capture finished exit_code=%s',
                     result.get('exit_code') if isinstance(result, dict) else result)
            self.job = None
            if self.token is not None and self.state != 'update_required':
                self._enter('listing')
            self.capture_finished.emit(result)
        return stats

    # -- helpers --------------------------------------------------------------

    def _connect(self):
        self.client = self.client_factory()

    def _enter(self, state):
        self.state = state
        self.page_changed.emit(state)

    def _set_offline(self, value):
        if value != self.offline:
            self.offline = value
            LOG.info('network %s', 'offline' if value else 'online')
            self.offline_changed.emit(value)

    def enter_update_required(self, info=None):
        """Enter the forced-update state once; capture keeps running if active."""
        info = dict(info or {})
        if self.state == 'update_required':
            if self.update_info is None:
                self.update_info = info
            return self.update_info
        self.update_info = info
        LOG.warning('client update required: %s', info)
        self._set_offline(False)
        self._enter('update_required')
        self.update_required.emit(info)
        return info

    # -- async wrappers (UI threads; queued back via signals) -----------------

    def run_async(self, work):
        def guarded():
            with self._worker_lock:
                try:
                    work()
                except Exception:  # noqa: BLE001  (worker thread; UI stays alive)
                    LOG.exception('background task failed')
        threading.Thread(target=guarded, daemon=True).start()


class MainWindow(QMainWindow):
    def __init__(self, controller: Controller, *, updater=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle('会参谋')
        self.setWindowIcon(brand_icon())
        self._hidden_to_tray = False
        self._handling_minimize = False
        self._quit_pending = False
        self._quit_ticks = 0
        self._apply_pending = False
        self._frozen = bool(getattr(sys, 'frozen', False))
        self._available_decision = None
        self._pending_recommended = None
        self._download_decision = None
        self._ready_decision = None
        self._manual_check = False
        self._recommended_dialog = None
        self._force_dialog = None
        self._download_dialog = None
        self.updater = updater if updater is not None else Updater(
            controller.store, __version__, parent=self)
        self._app = _qt_app()
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.settings_dialog = SettingsDialog(self)
        self.settings_page = self.settings_dialog.page
        self.login_page = LoginPage()
        self.dashboard_page = DashboardPage()
        for page in (self.login_page, self.dashboard_page):
            self.stack.addWidget(page)
        self.settings_page.url_edit.setText(controller.server_url)
        self.settings_page.auto_checkbox.setChecked(
            config_mod.load_state(controller.store)['auto_connect'])
        self.dashboard_page.set_auto_connect(
            config_mod.load_state(controller.store)['auto_connect'])

        self._login_timer = QTimer(self)
        self._login_timer.setInterval(LOGIN_POLL_INTERVAL_MS)
        self._login_timer.timeout.connect(self._tick_login)
        self._session_timer = QTimer(self)
        self._session_timer.setInterval(SESSION_POLL_INTERVAL_MS)
        self._session_timer.timeout.connect(self._poll_sessions)
        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(CAPTURE_STATS_INTERVAL_MS)
        self._stats_timer.timeout.connect(self.controller.poll_capture_stats)

        self._quit_timer = QTimer(self)
        self._quit_timer.setInterval(100)
        self._quit_timer.timeout.connect(self._poll_quit)

        self.tray = TrayIcon(self)
        self.tray.open_requested.connect(self._show_from_tray)
        self.tray.connect_requested.connect(self._tray_connect)
        self.tray.disconnect_requested.connect(self.controller.do_stop_capture)
        self.tray.settings_requested.connect(self._tray_settings)
        self.tray.check_updates_requested.connect(
            lambda: self._check_updates(manual=True))
        self.tray.update_requested.connect(self._on_update_action)
        self.tray.about_requested.connect(self._show_about)
        self.tray.quit_requested.connect(self._tray_quit)
        self.dashboard_page.visual_state_changed.connect(self._on_visual_state)
        if self._app is not None:
            self._app.installEventFilter(self)
            self._app.applicationStateChanged.connect(self._on_app_state)

        self.updater.available.connect(self._on_update_available)
        self.updater.progress.connect(self._on_update_progress)
        self.updater.ready.connect(self._on_update_ready)
        self.updater.failed.connect(self._on_update_failed)
        self.updater.state_changed.connect(self._on_updater_state)
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(UPDATE_CHECK_INTERVAL_MS)
        self._update_timer.timeout.connect(self._check_updates)
        if self._frozen:
            self._update_timer.start()
            QTimer.singleShot(UPDATE_CHECK_DELAY_MS, self._check_updates)

        controller.page_changed.connect(self._on_page_changed)
        controller.login_started.connect(
            lambda start: self.login_page.show_login(start['login_url']))
        controller.login_status.connect(self.login_page.set_status)
        controller.sessions_updated.connect(self.dashboard_page.update_sessions)
        controller.offline_changed.connect(self.dashboard_page.set_offline)
        controller.capture_started.connect(self.dashboard_page.start_run)
        controller.capture_stats.connect(self.dashboard_page.update_stats)
        controller.capture_finished.connect(self._on_capture_finished)
        controller.update_required.connect(self._on_update_required)
        self.settings_page.saved.connect(self._save_server)
        self.settings_page.logout_clicked.connect(
            lambda: controller.run_async(controller.do_logout))
        self.login_page.regenerate.connect(
            lambda: controller.run_async(controller.do_start_login))
        self.dashboard_page.connect_clicked.connect(self._start_capture)
        self.dashboard_page.disconnect_clicked.connect(self.controller.do_stop_capture)

    def closeEvent(self, event):
        """D7：采集中关窗 = 隐藏窗口继续采集；无采集 = 正常退出。"""
        if self.controller.capturing:
            event.ignore()
            if platforms.close_while_capturing() == 'block':
                self.dashboard_page.set_error('请先断开连接，再关闭窗口')
            else:
                LOG.info('window hidden to tray while capturing')
                self.hide()
                self._after_hide()
        else:
            self.settings_dialog.close()
            if self._app is not None:
                self._app.removeEventFilter(self)
            event.accept()

    def changeEvent(self, event):
        """最小化收进托盘（D8）：仅在系统托盘可用时接管。"""
        if (event.type() == QEvent.Type.WindowStateChange and
                self.tray.available and self.isMinimized() and
                not self._handling_minimize):
            self._handling_minimize = True
            try:
                self.setWindowState(
                    self.windowState() & ~Qt.WindowState.WindowMinimized)
                self.hide()
            finally:
                self._handling_minimize = False
            self._after_hide()
        super().changeEvent(event)

    def eventFilter(self, obj, event):
        """Cmd-Q / 应用退出请求统一走「采集中先确认停止」。"""
        if (obj is self._app and event.type() == QEvent.Type.Quit and
                not self._request_quit()):
            return True
        return super().eventFilter(obj, event)

    def _after_hide(self):
        self._hidden_to_tray = True
        self._show_tray_hint_once()

    def _on_visual_state(self, state):
        self.tray.set_state(**state)

    def _show_from_tray(self):
        self._hidden_to_tray = False
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def _on_app_state(self, state):
        # macOS：窗口隐藏后点 Dock 图标 / Cmd-Tab 回来时恢复窗口。
        if (state == Qt.ApplicationState.ApplicationActive and
                self._hidden_to_tray and not self.isVisible()):
            self._show_from_tray()

    def _show_tray_hint_once(self):
        store = self.controller.store
        if config_mod.tray_hint_shown(store):
            return
        if self.tray.show_hint():
            config_mod.mark_tray_hint_shown(store)

    def _tray_connect(self):
        session = self.dashboard_page.session
        if session is not None and not self.controller.capturing:
            self._start_capture(session)

    def _tray_settings(self):
        self.controller.do_edit_server()

    def _tray_quit(self):
        if self._request_quit():
            self._close_and_quit()

    # -- updates --------------------------------------------------------------

    def _check_updates(self, manual=False):
        self._manual_check = manual
        if not self.updater.start_check():
            if manual:
                self.dashboard_page.set_error('正在检查更新，请稍候')
            return
        if manual:
            self.dashboard_page.set_error('正在检查更新…')

    def _on_updater_state(self, state):
        self._sync_tray_update()
        if state == 'idle' and self._manual_check:
            self._manual_check = False
            self.dashboard_page.set_error('')
            QMessageBox.information(self, '检查更新',
                                    f'已是最新版本（{__version__}）。')

    def _sync_tray_update(self):
        state = self.updater.state
        if state == 'downloading':
            self.tray.set_update('正在下载更新…', enabled=False)
        elif state == 'ready':
            self.tray.set_update('重启以完成更新', enabled=True)
        elif self.controller.state == 'update_required':
            self.tray.set_update('需要更新', enabled=True)
        elif state == 'available':
            version = (self._available_decision or {}).get('version')
            self.tray.set_update(
                f'有新版本 {version}' if version else '有新版本', enabled=True)
        elif state == 'failed':
            self.tray.set_update('更新失败，点击重试', enabled=True)
        else:
            self.tray.set_update(None)

    def _on_update_action(self):
        if self.updater.state == 'ready':
            self._apply_update()
        elif self.updater.state == 'downloading':
            return
        elif self.controller.state == 'update_required':
            self._maybe_show_forced_dialog()
        elif self._available_decision is not None:
            self._show_recommended(self._available_decision)
        else:
            self._check_updates(manual=True)

    def _on_update_available(self, decision):
        self._manual_check = False
        self._available_decision = decision
        self._sync_tray_update()
        kind = decision.get('kind')
        if kind == KIND_FORCED:
            already_required = self.controller.state == 'update_required'
            self.controller.enter_update_required({
                'min_supported': decision.get('min_supported'),
                'version': decision.get('version'),
                'notes_url': decision.get('notes_url'),
            })
            if already_required:
                self._maybe_show_forced_dialog()
        elif kind == KIND_RECOMMENDED:
            if self.controller.capturing:
                self._pending_recommended = decision
            else:
                self._show_recommended(decision)

    def _on_update_required(self, info):
        self._sync_tray_update()
        if self._frozen and self.updater.state == 'idle':
            self._check_updates()
        self._maybe_show_forced_dialog()

    def _maybe_show_forced_dialog(self):
        if self.controller.capturing:
            return
        if self.controller.state != 'update_required':
            return
        self._show_forced_dialog()

    def _show_forced_dialog(self, *, can_download=None):
        decision = self._available_decision or {}
        info = self.controller.update_info or {}
        version = decision.get('version') or info.get('version')
        min_supported = (info.get('min_supported') or
                         decision.get('min_supported') or '?')
        notes_url = (decision.get('notes_url') or info.get('notes_url')
                     or RELEASES_URL)
        if can_download is None:
            can_download = bool(decision.get('asset'))
        if self._force_dialog is not None:
            shown_download = self._force_dialog.update_button.isVisibleTo(
                self._force_dialog)
            if shown_download == can_download:
                return
            self._force_dialog.allow_close()
            self._force_dialog.reject()
            self._force_dialog = None
        dialog = ForcedDialog(min_supported, version=version,
                              can_download=can_download,
                              notes_url=notes_url, parent=self)
        dialog.update_requested.connect(self._on_forced_update_clicked)
        dialog.quit_requested.connect(self._tray_quit)
        dialog.finished.connect(lambda _code: self._clear_force_dialog(dialog))
        self._force_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _clear_force_dialog(self, dialog):
        if self._force_dialog is dialog:
            self._force_dialog = None

    def _on_forced_update_clicked(self):
        if self.updater.state == 'ready':
            self._apply_update()
            return
        decision = self._available_decision
        if decision and decision.get('asset'):
            self._start_download(decision)
        else:
            self._check_updates(manual=True)

    def _show_recommended(self, decision):
        if self._recommended_dialog is not None:
            return
        dialog = RecommendedDialog(decision.get('version', ''),
                                   notes_url=decision.get('notes_url') or '',
                                   parent=self)
        dialog.update_requested.connect(
            lambda: self._start_download(decision))
        dialog.deferred.connect(lambda: self._defer_update(decision))
        dialog.finished.connect(
            lambda _code: self._clear_recommended_dialog(dialog))
        self._recommended_dialog = dialog
        dialog.show()

    def _clear_recommended_dialog(self, dialog):
        if self._recommended_dialog is dialog:
            self._recommended_dialog = None

    def _defer_update(self, decision):
        self.updater.defer(decision)

    def _start_download(self, decision):
        asset = decision.get('asset') if decision else None
        if not asset:
            url = decision.get('notes_url') if decision else ''
            if url:
                QDesktopServices.openUrl(QUrl(url))
            return
        self._download_decision = decision
        self._close_recommended_dialog()
        self._close_force_dialog()
        self._close_download_dialog()
        dialog = DownloadDialog(decision.get('version', ''), parent=self)
        self._download_dialog = dialog
        dialog.show()
        if not self.updater.start_download(decision):
            self._close_download_dialog()
            self.dashboard_page.set_error('更新正在准备中，请稍候')

    def _on_update_progress(self, received, total):
        if self._download_dialog is not None:
            self._download_dialog.set_progress(received, total)

    def _on_update_ready(self, result):
        self._close_download_dialog()
        decision = result.get('decision') or self._download_decision or {}
        self._ready_decision = decision
        self._sync_tray_update()
        if decision.get('kind') == KIND_FORCED or \
                self.controller.state == 'update_required':
            self._apply_update()
            return
        answer = QMessageBox.question(
            self, '更新已下载', '更新已下载，现在重启以完成安装？',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if answer == QMessageBox.StandardButton.Yes:
            self._apply_update()

    def _on_update_failed(self, payload):
        self._close_download_dialog()
        self._sync_tray_update()
        stage = payload.get('stage')
        message = str(payload.get('error') or '未知错误')
        if stage == 'check':
            if self._manual_check:
                self._manual_check = False
                QMessageBox.information(self, '检查更新',
                                        f'检查更新失败：{message}')
            return
        decision = payload.get('decision') or self._download_decision or {}
        if decision.get('kind') == KIND_FORCED or \
                self.controller.state == 'update_required':
            QMessageBox.warning(self, '更新失败',
                                f'自动更新失败：{message}\n请手动下载并安装。')
            self._show_forced_dialog(can_download=False)
        else:
            QMessageBox.warning(self, '更新失败',
                                f'更新下载失败：{message}')

    def _close_recommended_dialog(self):
        if self._recommended_dialog is not None:
            dialog = self._recommended_dialog
            self._recommended_dialog = None
            dialog.reject()

    def _close_force_dialog(self):
        if self._force_dialog is not None:
            dialog = self._force_dialog
            self._force_dialog = None
            dialog.allow_close()
            dialog.reject()

    def _close_download_dialog(self):
        if self._download_dialog is not None:
            dialog = self._download_dialog
            self._download_dialog = None
            dialog.allow_close()
            dialog.reject()

    def _apply_update(self):
        if self._apply_pending:
            return
        self._apply_pending = True
        if self._request_quit():
            self._close_and_quit()
        elif not self._quit_pending:
            self._apply_pending = False

    def _show_about(self):
        QMessageBox.about(self, '关于会参谋', f'会参谋客户端 {__version__}')

    def _request_quit(self):
        """True when the app may quit now; False when deferred or cancelled."""
        if self._quit_pending:
            return True
        if not self.controller.capturing:
            return True
        answer = QMessageBox.question(
            self, '退出会参谋', '正在连接会议，停止连接并退出？',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return False
        LOG.info('quit requested while capturing; stopping capture')
        self._quit_pending = True
        self._quit_ticks = 0
        self.controller.do_stop_capture()
        self.tray.set_state(color=IDLE_COLOR, label='正在退出…',
                            capturing=True)
        self._quit_timer.start()
        return False

    def _poll_quit(self):
        self._quit_ticks += 1
        if not self.controller.capturing or self._quit_ticks >= 60:
            self._quit_timer.stop()
            self._close_and_quit()

    def _close_and_quit(self):
        if self._apply_pending:
            try:
                outcome = self.updater.commit()
            except Exception as exc:  # noqa: BLE001 - manual fallback keeps app alive
                self._apply_pending = False
                LOG.exception('update commit failed')
                QMessageBox.critical(
                    self, '更新失败',
                    f'更新未能完成：{exc}\n请手动下载并安装新版本。')
                return
            self._apply_pending = False
            if outcome == 'deferred':
                QMessageBox.information(
                    self, '更新已就绪',
                    '更新已就绪，重新打开会参谋后生效。')
                return
        LOG.info('quitting')
        if self._app is not None:
            self._app.quit()

    def _save_server(self, url, auto_connect):
        try:
            value = config_mod.normalize_server_url(url)
            if self.controller.capturing and value != self.controller.server_url:
                raise ValueError('请先断开连接，再更改服务器')
            config_mod.save_auto_connect(self.controller.store, auto_connect)
            self.dashboard_page.set_auto_connect(auto_connect)
            if auto_connect:
                self.controller._auto_attempted_session_id = None
            self.controller.do_save_server(value)
        except ValueError as exc:
            self.settings_page.show_error(str(exc))

    def _on_page_changed(self, state):
        if state == 'settings':
            # Settings is an independent window over the current page; keep the
            # underlying timers running so closing it resumes seamlessly.
            self._open_settings()
            return
        self.settings_dialog.hide()
        if state == 'login':
            if self.stack.indexOf(self.login_page) < 0:
                self.stack.addWidget(self.login_page)
            self.stack.setCurrentWidget(self.login_page)
            self.setMinimumSize(0, 0)
            self.resize(*LOGIN_WINDOW_SIZE)
        else:
            self.stack.setCurrentWidget(self.dashboard_page)
            # The login page keeps the stack wide; detach it while the compact
            # monitor is showing so the window can wrap the orb.
            if self.stack.indexOf(self.login_page) >= 0:
                self.stack.removeWidget(self.login_page)
            self.setMinimumSize(0, 0)
            self.stack.updateGeometry()
            self.resize(*MONITOR_WINDOW_SIZE)
        if state == 'login':
            self._login_timer.start()
            if self.controller.job is not None:
                self._stats_timer.start()
            self.tray.set_state(color=IDLE_COLOR, label='未登录',
                                capturing=self.controller.capturing)
        else:
            self._login_timer.stop()
        if state == 'listing':
            if not self.controller.capturing:
                self.dashboard_page.stop_run()
            self._session_timer.setInterval(SESSION_POLL_INTERVAL_MS)
            self._session_timer.start()
            self._poll_sessions()
        elif state == 'capturing':
            self._session_timer.setInterval(SESSION_POLL_CAPTURING_MS)
            self._session_timer.start()
            self._stats_timer.start()
        elif state == 'update_required':
            self._session_timer.stop()
            self._login_timer.stop()
            if self.controller.job is None:
                self._stats_timer.stop()
            self._sync_tray_update()
        else:
            self._session_timer.stop()
            if self.controller.job is None:
                self._stats_timer.stop()

    def _open_settings(self):
        self.settings_page.url_edit.setText(self.controller.server_url)
        self.settings_page.auto_checkbox.setChecked(
            config_mod.load_state(self.controller.store)['auto_connect'])
        self.settings_page.url_edit.setEnabled(not self.controller.capturing)
        self.settings_page.logout_button.setEnabled(
            self.controller.token is not None and not self.controller.capturing)
        self.settings_page.show_error('')
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def _tick_login(self):
        self.controller.run_async(self.controller.do_login_tick)

    def _poll_sessions(self):
        self.controller.run_async(self.controller.do_poll_sessions)

    def _start_capture(self, session):
        if self.controller.state == 'update_required':
            self.dashboard_page.set_error('请先完成客户端更新')
            return
        args = session.get('recorder_command_args')
        if not args:
            self.dashboard_page.set_error('当前会话无法连接')
            return
        self.controller.run_async(
            lambda: self.controller.do_start_capture(session))

    def _on_capture_finished(self, result):
        if self.controller.job is None and self.controller.state == 'login':
            self._stats_timer.stop()
        self.dashboard_page.stop_run()
        code = result.get('exit_code') if isinstance(result, dict) else None
        notes = {0: '', 2: '会话已失效，请回飞书重新入会',
                 3: '连接失败，请稍后重试', 130: '连接已中断'}
        note = notes.get(code if isinstance(code, int) else -1, '连接已断开')
        if isinstance(result, dict) and result.get('error'):
            note = result['error']
        self.dashboard_page.set_error(note)
        if self.controller.state == 'update_required':
            self._maybe_show_forced_dialog()
            return
        self._poll_sessions()
        if self._pending_recommended is not None:
            decision = self._pending_recommended
            self._pending_recommended = None
            self._show_recommended(decision)


def run(argv=None):
    import sys
    from .logging_setup import setup_logging
    setup_logging()
    LOG.info('gui starting')
    app = QApplication(sys.argv if argv is None else argv)
    app.setWindowIcon(brand_icon())
    controller = Controller(config_mod.default_store())
    window = MainWindow(controller)
    window.resize(*LOGIN_WINDOW_SIZE)
    window.show()
    controller.do_boot()
    code = app.exec()
    LOG.info('gui exited code=%s', code)
    return code


def main(argv=None):
    return run(argv)
