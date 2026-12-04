"""Offscreen UI and controller tests for the single-session monitor."""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

try:
    import PySide6  # noqa: F401
    from PySide6.QtCore import QObject, Qt, Signal
    from PySide6.QtWidgets import (QApplication, QLabel, QMessageBox,
                                   QPushButton)
    PYSIDE_READY = True
except ImportError:
    PYSIDE_READY = False

from gui import config as config_mod
from gui.api import ApiError, NetworkError

if PYSIDE_READY:
    from gui.app import Controller, MainWindow
    from gui.ui.pages import DashboardPage, LoginPage, StatusOrb


@unittest.skipUnless(PYSIDE_READY, 'PySide6 not installed')
class AppSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = config_mod.MemoryConfigStore()
        self.client = ScriptedClient()
        self.controller = Controller(
            self.store, client_factory=lambda: self.client,
            job_factory=lambda args, out_root: FakeJob(args),
            capture_out_root=self._temp.name)
        self.window = MainWindow(self.controller)
        # Tests drive synchronous core methods; no background HTTP workers.
        self.controller.run_async = lambda work: None
        self.addCleanup(self.window.settings_dialog.close)
        self.addCleanup(self.window.close)
        self.addCleanup(self.window._login_timer.stop)
        self.addCleanup(self.window._session_timer.stop)
        self.addCleanup(self.window._stats_timer.stop)
        self.addCleanup(self.window._quit_timer.stop)
        self.addCleanup(lambda: self.window._app.removeEventFilter(self.window)
                        if self.window._app else None)

    def login_with_stored_token(self):
        config_mod.save_device_token(self.store, 'dt-x')
        self.controller.do_boot()

    def test_first_login_and_settings(self):
        self.controller.do_boot()
        self.assertEqual(self.controller.state, 'login')
        self.assertIsInstance(self.window.stack.currentWidget(), LoginPage)
        self.assertIn('https://accounts.feishu.cn/', self.window.login_page.link_label.text())
        self.window.tray.settings_action.trigger()
        self.assertTrue(self.window.settings_dialog.isVisible())
        self.assertIsInstance(self.window.stack.currentWidget(), LoginPage)
        self.assertFalse(self.window.settings_page.auto_checkbox.isChecked())
        self.assertEqual(self.controller.server_url, config_mod.DEFAULT_SERVER_URL)

    def test_boot_survives_login_network_error(self):
        self.client.start_error = NetworkError('<urlopen error [Errno 22]>')
        self.controller.do_boot()  # 服务器不可达时不得在 boot 期抛出
        self.assertEqual(self.controller.state, 'login')
        self.assertIsInstance(self.window.stack.currentWidget(), LoginPage)
        self.assertIn('重试', self.window.login_page.status_label.text())
        self.assertNotIn('https://accounts.feishu.cn/', self.window.login_page.link_label.text())
        self.client.start_error = None
        self.controller.do_start_login()  # 「刷新登录链接」恢复
        self.assertIn('https://accounts.feishu.cn/', self.window.login_page.link_label.text())

    def test_login_completion_and_token_expiry(self):
        self.controller.do_boot()
        self.client.poll_result = {'status': 'completed', 'device_token': 'dt-2',
                                   'user': {'open_id': 'ou_A'}}
        self.controller.do_login_tick()
        self.assertEqual(self.controller.state, 'listing')
        self.assertIsInstance(self.window.stack.currentWidget(), DashboardPage)
        self.client.sessions_error = ApiError(401, 'bad_token', 'x')
        self.assertIsNone(self.controller.do_poll_sessions())
        self.assertEqual(self.controller.state, 'login')
        self.assertIsNone(config_mod.load_state(self.store)['device_token'])

    def test_login_start_upgrade_required_enters_update_state(self):
        self.client.start_error = ApiError(426, 'upgrade_required', 'x',
                                           min_supported='0.1.6')
        events = []
        self.controller.update_required.connect(events.append)
        self.controller.do_boot()
        self.assertEqual(self.controller.state, 'update_required')
        self.assertEqual(self.controller.update_info['min_supported'], '0.1.6')
        self.assertEqual(events, [{'min_supported': '0.1.6'}])

    def test_login_poll_upgrade_required_enters_update_state(self):
        self.controller.do_boot()
        self.client.poll_result = ApiError(426, 'upgrade_required', 'x',
                                           min_supported='0.1.6')
        self.controller.do_login_tick()
        self.assertEqual(self.controller.state, 'update_required')
        self.assertFalse(self.controller.flow.in_progress)

    def test_sessions_upgrade_required_keeps_token(self):
        self.login_with_stored_token()
        self.client.sessions_error = ApiError(426, 'upgrade_required', 'x',
                                              min_supported='0.1.6')
        self.assertIsNone(self.controller.do_poll_sessions())
        self.assertEqual(self.controller.state, 'update_required')
        self.assertEqual(self.controller.token, 'dt-x')
        self.assertFalse(self.controller.offline)

    def test_capture_finish_keeps_update_state_and_rejects_new_capture(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        session = self.client.sessions_payload['sessions'][0]
        self.controller.do_start_capture(session)
        self.assertEqual(self.controller.state, 'capturing')
        self.controller.enter_update_required({'min_supported': '0.1.6'})
        self.assertEqual(self.controller.state, 'update_required')
        self.controller.job.finish()
        self.controller.poll_capture_stats()
        self.assertIsNone(self.controller.job)
        self.assertEqual(self.controller.state, 'update_required')
        self.assertIsNone(self.controller.do_start_capture(session))

    def _stub_updater(self):
        stub = StubUpdater()
        self.window.updater = stub
        return stub

    def test_manual_check_with_no_update_reports_latest(self):
        stub = self._stub_updater()
        with patch.object(QMessageBox, 'information') as info:
            self.window._check_updates(manual=True)
            stub.state = 'idle'
            self.window._on_updater_state('idle')
        self.assertEqual(stub.check_calls, 1)
        info.assert_called_once()

    def test_apply_update_commits_and_clears_pending(self):
        stub = self._stub_updater()
        stub.state = 'ready'
        self.window._apply_update()
        self.assertEqual(stub.commit_calls, 1)
        self.assertFalse(self.window._apply_pending)

    def test_apply_update_deferred_stays_running(self):
        stub = self._stub_updater()
        stub.commit_result = 'deferred'
        with patch.object(QMessageBox, 'information') as info:
            self.window._apply_update()
        self.assertEqual(stub.commit_calls, 1)
        self.assertFalse(self.window._apply_pending)
        info.assert_called_once()

    def test_apply_update_error_falls_back_to_manual(self):
        stub = self._stub_updater()
        stub.commit_result = RuntimeError('boom')
        with patch.object(QMessageBox, 'critical') as critical:
            self.window._apply_update()
        self.assertEqual(stub.commit_calls, 1)
        self.assertFalse(self.window._apply_pending)
        critical.assert_called_once()

    def test_apply_update_cancelled_while_capturing_stays(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        session = self.client.sessions_payload['sessions'][0]
        self.controller.do_start_capture(session)
        stub = self._stub_updater()
        with patch.object(QMessageBox, 'question',
                          return_value=QMessageBox.StandardButton.No):
            self.window._apply_update()
        self.assertEqual(stub.commit_calls, 0)
        self.assertFalse(self.window._apply_pending)
        self.assertFalse(self.window._quit_pending)

    def test_forced_update_defers_dialog_until_capture_ends(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        session = self.client.sessions_payload['sessions'][0]
        self.controller.do_start_capture(session)
        self.controller.enter_update_required({'min_supported': '0.1.6'})
        self.assertIsNone(self.window._force_dialog)
        self.controller.job.finish()
        self.controller.poll_capture_stats()
        self.assertIsNotNone(self.window._force_dialog)
        self.window._close_force_dialog()

    def test_forced_available_enters_required_and_shows_dialog(self):
        self._stub_updater()
        self.window._on_update_available({
            'kind': 'forced', 'version': '0.1.7', 'min_supported': '0.1.6',
            'asset': {'url': 'https://x/y.zip'}, 'notes_url': ''})
        self.assertEqual(self.controller.state, 'update_required')
        self.assertIsNotNone(self.window._force_dialog)
        self.window._close_force_dialog()

    def test_forced_without_asset_keeps_manual_download_enabled(self):
        self._stub_updater()
        self.window._on_update_available({
            'kind': 'forced', 'version': '0.1.7', 'min_supported': '0.1.7',
            'asset': None, 'notes_url': ''})
        dialog = self.window._force_dialog
        self.assertIsNotNone(dialog)
        self.assertFalse(dialog.update_button.isVisibleTo(dialog))
        self.assertTrue(dialog.download_button.isVisibleTo(dialog))
        self.assertTrue(dialog.download_button.isEnabled())
        self.window._close_force_dialog()

    def test_recommended_available_defers_while_capturing(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        session = self.client.sessions_payload['sessions'][0]
        self.controller.do_start_capture(session)
        self._stub_updater()
        decision = {'kind': 'recommended', 'version': '0.1.7',
                    'asset': {'url': 'https://x/y.zip'}, 'notes_url': ''}
        self.window._on_update_available(decision)
        self.assertIsNone(self.window._recommended_dialog)
        self.controller.job.finish()
        self.controller.poll_capture_stats()
        self.assertIsNotNone(self.window._recommended_dialog)
        self.window._close_recommended_dialog()

    def test_settings_saves_auto_connect_and_server_change_relogs(self):
        self.login_with_stored_token()
        self.window.tray.settings_action.trigger()
        self.window.settings_page.auto_checkbox.setChecked(True)
        self.window.settings_page._emit_saved()
        self.assertTrue(config_mod.load_state(self.store)['auto_connect'])
        self.assertEqual(self.controller.state, 'listing')
        self.controller.do_edit_server()
        self.window.settings_page.url_edit.setText('https://new.internal/')
        self.window.settings_page._emit_saved()
        self.assertEqual(self.controller.state, 'login')
        self.assertIsNone(config_mod.load_state(self.store)['device_token'])

    def test_invalid_server_keeps_settings(self):
        self.controller.do_boot()
        self.controller.do_edit_server()
        self.window.settings_page.url_edit.setText('ftp://bad')
        self.window.settings_page._emit_saved()
        self.assertEqual(self.controller.state, 'settings')
        self.assertIn('http', self.window.settings_page.error_label.text())

    def test_single_session_discovery_requires_no_selection(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        page = self.window.dashboard_page
        self.assertEqual(page.session['session_id'], 's-1')
        self.assertEqual(page.status_label.text(), '已断开')
        self.assertTrue(page.connect_button.isVisibleTo(page) if page.isVisible()
                        else not page.auto_connect)
        seen = []
        page.connect_clicked.connect(seen.append)
        page._toggle_connection()
        self.assertEqual(seen[0]['session_id'], 's-1')

    def test_manual_capture_forces_mic_and_green_requires_both_sources(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        session = self.client.sessions_payload['sessions'][0]
        job = self.controller.do_start_capture(session)
        self.assertTrue(job.args['mic'])
        self.assertFalse(session['recorder_command_args']['mic'])
        page = self.window.dashboard_page
        self.assertEqual(self.window.stack.currentWidget(), page)
        self.assertEqual(page.status_label.text(), '连接中…')
        self.controller.poll_capture_stats()
        self.assertEqual(page.status_label.text(), '已入会')
        self.assertEqual(page.orb.color, '#38a976')
        job.mic_state = 'muted'
        self.controller.poll_capture_stats()
        self.assertEqual(page.orb.mic_state, 'muted')
        self.assertTrue(page.orb.show_mic)
        job.mic_state = 'unknown'
        self.controller.poll_capture_stats()
        self.assertEqual(page.orb.color, '#38a976')
        self.assertEqual(page.status_label.text(), '已入会')
        job.mic_connected = False
        self.controller.poll_capture_stats()
        self.assertEqual(page.orb.color, '#d8645e')
        self.assertEqual(page.status_label.text(), '连接中…')
        job.mic_connected = True
        job.mic_state = 'no_device'
        self.controller.poll_capture_stats()
        self.assertEqual(page.status_label.text(), '设备不可用')
        job.finish()
        self.controller.poll_capture_stats()
        self.assertEqual(page.status_label.text(), '已断开')

    def test_auto_connection_attempts_once(self):
        config_mod.save_auto_connect(self.store, True)
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        job = self.controller.job
        self.assertIsNotNone(job)
        self.assertFalse(self.window.dashboard_page.connect_button.isVisible())
        job.finish()
        self.controller.poll_capture_stats()
        self.controller.do_poll_sessions()
        self.assertIsNone(self.controller.job)

    def test_pause_stops_without_auto_resuming(self):
        config_mod.save_auto_connect(self.store, True)
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        job = self.controller.job
        self.client.sessions_payload['sessions'][0]['phase'] = 'paused'
        self.controller.do_poll_sessions()
        self.assertTrue(job.stop_requested)
        self.controller.poll_capture_stats()
        self.client.sessions_payload['sessions'][0]['phase'] = 'running'
        self.controller.do_poll_sessions()
        self.assertIsNone(self.controller.job)

    def test_multiple_sessions_stop_and_block_arbitrary_choice(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        job = self.controller.do_start_capture(self.client.sessions_payload['sessions'][0])
        self.client.sessions_payload['sessions'] *= 2
        self.controller.do_poll_sessions()
        self.assertTrue(job.stop_requested)
        self.assertIsNone(self.window.dashboard_page.session)
        self.assertIn('多个会话', self.window.dashboard_page.status_label.text())

    def test_auto_mode_can_be_turned_off_while_connected(self):
        config_mod.save_auto_connect(self.store, True)
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        self.controller.do_edit_server()
        self.assertEqual(self.controller.state, 'settings')
        self.assertFalse(self.window.settings_page.url_edit.isEnabled())
        self.window.settings_page.auto_checkbox.setChecked(False)
        self.window.settings_page._emit_saved()
        self.assertEqual(self.controller.state, 'capturing')
        self.assertFalse(config_mod.load_state(self.store)['auto_connect'])
        self.assertTrue(self.window.dashboard_page.connect_button.isHidden())

    def test_monitor_window_wraps_the_orb(self):
        self.window.show()
        self.controller.do_boot()
        self.assertGreaterEqual(self.window.width(), 300)
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        self.assertLessEqual(self.window.width(), 140)
        self.assertLessEqual(self.window.height(), 140)
        page = self.window.dashboard_page
        self.assertTrue(page.status_label.isHidden())
        self.assertTrue(page.connect_button.isHidden())

    def test_close_hides_while_connected(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        self.controller.do_start_capture(self.client.sessions_payload['sessions'][0])
        self.window.show()
        self.window.close()
        self.assertFalse(self.window.isVisible())
        self.assertTrue(self.controller.capturing)

    def test_revoked_login_stops_connection_and_stays_on_login(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        job = self.controller.do_start_capture(self.client.sessions_payload['sessions'][0])
        self.client.sessions_error = ApiError(401, 'bad_token', 'x')
        self.controller.do_poll_sessions()
        self.assertTrue(job.stop_requested)
        self.assertEqual(self.controller.state, 'login')
        self.controller.poll_capture_stats()
        self.assertEqual(self.controller.state, 'login')

    def test_visible_copy_avoids_sensitive_terms(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        self.controller.do_start_capture(self.client.sessions_payload['sessions'][0])
        self.controller.poll_capture_stats()
        labels = [w.text() for w in self.window.dashboard_page.findChildren(QLabel)]
        buttons = [w.text() for w in self.window.dashboard_page.findChildren(QPushButton)]
        self.assertNotIn('采集', ' '.join(labels + buttons))
        self.assertNotIn('声音', ' '.join(labels + buttons))

    def test_mute_slash_is_drawn_only_for_muted_state(self):
        orb = StatusOrb()
        orb.show()
        self.addCleanup(orb.close)

        def red_pixels(state):
            orb.set_state('#38a976', show_mic=True, mic_state=state)
            self.app.processEvents()
            image = orb.grab().toImage()
            return sum(1 for y in range(image.height()) for x in range(image.width())
                       if (pixel := image.pixelColor(x, y)).red() > 170 and
                       pixel.red() > pixel.green() * 1.4 and
                       pixel.red() > pixel.blue() * 1.4)

        self.assertGreater(red_pixels('muted'), 20)
        self.assertEqual(red_pixels('open'), 0)

    def test_minimize_moves_to_tray_and_restores(self):
        self.window.tray.available = True
        self.window.show()
        self.app.processEvents()
        self.assertTrue(self.window.isVisible())
        self.window.showMinimized()
        self.app.processEvents()
        self.assertFalse(self.window.isVisible())
        self.assertTrue(self.window._hidden_to_tray)
        self.window._on_app_state(Qt.ApplicationState.ApplicationActive)
        self.app.processEvents()
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window._hidden_to_tray)

    def test_minimize_is_native_without_tray(self):
        self.window.tray.available = False
        self.window.show()
        self.window.showMinimized()
        self.app.processEvents()
        self.assertTrue(self.window.isMinimized())
        self.assertFalse(self.window._hidden_to_tray)

    def test_dashboard_state_drives_tray_tooltip(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        self.assertIn('已断开', self.window.tray.tray.toolTip())
        self.assertIn('周会', self.window.tray.tray.toolTip())

    def test_tray_connect_and_disconnect_actions(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        self.window._tray_connect()
        job = self.controller.job
        self.assertIsNone(job)  # run_async is disabled in tests
        self.controller.run_async = lambda work: work()
        self.window._tray_connect()
        job = self.controller.job
        self.assertIsNotNone(job)
        self.window.tray.disconnect_action.trigger()
        self.assertTrue(job.stop_requested)

    def test_first_tray_hint_is_shown_once(self):
        with patch.object(self.window.tray, 'show_hint',
                          return_value=True) as hint:
            self.window._after_hide()
            self.assertTrue(config_mod.tray_hint_shown(self.store))
            self.window._after_hide()
        hint.assert_called_once()

    def test_quit_allowed_when_idle(self):
        self.assertTrue(self.window._request_quit())
        self.assertFalse(self.window._quit_pending)

    def test_quit_confirm_can_cancel_while_connected(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        job = self.controller.do_start_capture(
            self.client.sessions_payload['sessions'][0])
        with patch('gui.app.QMessageBox.question',
                   return_value=QMessageBox.StandardButton.No):
            self.assertFalse(self.window._request_quit())
        self.assertFalse(job.stop_requested)
        self.assertFalse(self.window._quit_pending)

    def test_quit_confirm_stops_and_defers_while_connected(self):
        self.login_with_stored_token()
        self.controller.do_poll_sessions()
        job = self.controller.do_start_capture(
            self.client.sessions_payload['sessions'][0])
        with patch('gui.app.QMessageBox.question',
                   return_value=QMessageBox.StandardButton.Yes):
            self.assertFalse(self.window._request_quit())
        self.assertTrue(job.stop_requested)
        self.assertTrue(self.window._quit_pending)
        self.assertTrue(self.window._quit_timer.isActive())
        self.window._quit_timer.stop()


class ScriptedClient:
    def __init__(self):
        self.poll_result = {'status': 'pending'}
        self.sessions_error = None
        self.start_error = None
        self.sessions_payload = {'user': {'open_id': 'ou_A', 'name': 'Kai Han',
                                          'email': 'kai.han@nio.com'},
                                 'sessions': [{'session_id': 's-1', 'meeting_no': '111',
                                               'title': '周会', 'phase': 'running',
                                               'started_at': 1_763_000_000.0,
                                               'recorder_command_args': {
                                                   'session': 's-1', 'event': 'c/e',
                                                   'url': 'ws://h:8400/ingest',
                                                   'token': 'st-x', 'mic': False}}]}

    def login_start(self):
        if self.start_error is not None:
            raise self.start_error
        return {'login_url': 'https://accounts.feishu.cn/open-apis/authen/v1/'
                             'authorize?client_id=x&state=st',
                'device_code': 'dc-xyz-123456', 'expires_at': 1.0}

    def login_poll(self, device_code):
        if isinstance(self.poll_result, Exception):
            raise self.poll_result
        return dict(self.poll_result)

    def sessions(self, token):
        if self.sessions_error is not None:
            raise self.sessions_error
        return self.sessions_payload

    def logout(self, token):
        return {'ok': True}


if PYSIDE_READY:
    class StubUpdater(QObject):
        available = Signal(dict)
        progress = Signal(int, int)
        ready = Signal(dict)
        failed = Signal(dict)
        state_changed = Signal(str)

        def __init__(self):
            super().__init__()
            self.state = 'idle'
            self.commit_calls = 0
            self.commit_result = 'applied'
            self.defer_calls = []
            self.check_calls = 0
            self.download_calls = []

        def start_check(self):
            self.check_calls += 1
            return True

        def start_download(self, decision):
            self.download_calls.append(decision)
            return True

        def commit(self):
            self.commit_calls += 1
            if isinstance(self.commit_result, Exception):
                raise self.commit_result
            return self.commit_result

        def defer(self, decision):
            self.defer_calls.append(decision)

        def is_deferred(self, decision):
            return False


class FakeJob:
    def __init__(self, args):
        self.args = dict(args)
        self.session_id = args['session']
        self.state = 'idle'
        self.result = None
        self.stop_requested = False
        self.mic_state = 'open'
        self.mic_connected = True
        self._done = __import__('threading').Event()

    def start(self):
        self.state = 'running'

    @property
    def finished(self):
        return self._done.is_set()

    def finish(self, *, exit_code=0):
        self.state = 'stopped'
        self.result = {'session_id': self.session_id, 'exit_code': exit_code,
                       'sources': {}, 'summary': {}}
        self._done.set()

    def request_stop(self, *, interrupt=False):
        self.stop_requested = True
        self.state = 'stopping'
        self.finish(exit_code=130 if interrupt else 0)

    def stats(self):
        return {'state': self.state, 'session_id': self.session_id,
                'sources': {'loopback': {'connected': not self.finished},
                            'mic': {'connected': self.mic_connected and not self.finished,
                                    'capture': {'state': self.mic_state}}}}


if __name__ == '__main__':
    unittest.main()
