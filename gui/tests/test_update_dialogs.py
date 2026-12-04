"""Update dialog tests (C4); run offscreen in CI."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

try:
    import PySide6  # noqa: F401
    from PySide6.QtWidgets import QApplication, QDialog
    PYSIDE_READY = True
except ImportError:
    PYSIDE_READY = False

if PYSIDE_READY:
    from gui.ui import update


@unittest.skipUnless(PYSIDE_READY, 'PySide6 not installed')
class UpdateDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_recommended_dialog_signals(self):
        dialog = update.RecommendedDialog('0.1.6', notes_url='https://x/notes')
        events = []
        dialog.update_requested.connect(lambda: events.append('update'))
        dialog.deferred.connect(lambda: events.append('later'))
        self.assertTrue(dialog.details_button.isEnabled())
        dialog.update_button.click()
        self.assertEqual(events, ['update'])
        later = update.RecommendedDialog('0.1.6')
        later.deferred.connect(lambda: events.append('later'))
        later.later_button.click()
        self.assertEqual(events, ['update', 'later'])

    def test_recommended_without_notes_disables_details(self):
        dialog = update.RecommendedDialog('0.1.6')
        self.assertFalse(dialog.details_button.isEnabled())

    def test_forced_dialog_rejects_escape_until_allowed(self):
        dialog = update.ForcedDialog('0.1.6', version='0.1.7')
        events = []
        dialog.update_requested.connect(lambda: events.append('update'))
        dialog.quit_requested.connect(lambda: events.append('quit'))
        with patch.object(QDialog, 'reject') as mocked:
            dialog.reject()
            mocked.assert_not_called()
        dialog.allow_close()
        with patch.object(QDialog, 'reject') as mocked:
            dialog.reject()
            mocked.assert_called_once()
        dialog.update_button.click()
        dialog.quit_button.click()
        self.assertEqual(events, ['update', 'quit'])

    def test_forced_dialog_close_event_toggle(self):
        dialog = update.ForcedDialog('0.1.6')

        class Event:
            def __init__(self):
                self.accepted = False
                self.ignored = False

            def accept(self):
                self.accepted = True

            def ignore(self):
                self.ignored = True

        first = Event()
        dialog.closeEvent(first)
        self.assertTrue(first.ignored)
        self.assertFalse(first.accepted)
        dialog.allow_close()
        second = Event()
        dialog.closeEvent(second)
        self.assertTrue(second.accepted)

    def test_forced_hides_update_when_no_download_asset(self):
        dialog = update.ForcedDialog('0.1.6', can_download=False,
                                     notes_url='https://x')
        self.assertFalse(dialog.update_button.isVisibleTo(dialog))
        self.assertTrue(dialog.download_button.isVisibleTo(dialog))
        self.assertTrue(dialog.download_button.isEnabled())

    def test_download_dialog_progress(self):
        dialog = update.DownloadDialog('0.1.6')
        self.assertEqual(dialog.progress_bar.value(), 0)
        dialog.set_progress(50, 200)
        self.assertEqual(dialog.progress_bar.value(), 25)
        dialog.set_progress(500, 200)
        self.assertEqual(dialog.progress_bar.value(), 100)
        dialog.set_progress(1, 0)
        self.assertEqual(dialog.progress_bar.maximum(), 0)
        dialog.set_message('正在安装…')
        self.assertEqual(dialog.label.text(), '正在安装…')


if __name__ == '__main__':
    unittest.main()
