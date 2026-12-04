"""Update dialogs: recommended prompt, forced prompt, download progress."""
from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)


class RecommendedDialog(QDialog):
    """Non-blocking prompt: update now, later, or open the release notes."""

    update_requested = Signal()
    deferred = Signal()

    def __init__(self, version, notes_url='', parent=None):
        super().__init__(parent)
        self.setWindowTitle('发现新版本')
        self.setModal(False)
        self._notes_url = notes_url

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f'会参谋新版本 {version} 已发布。'))

        buttons = QHBoxLayout()
        self.update_button = QPushButton('立即更新')
        self.update_button.clicked.connect(self._accept_update)
        self.later_button = QPushButton('稍后')
        self.later_button.clicked.connect(self._defer)
        self.details_button = QPushButton('查看详情')
        self.details_button.clicked.connect(self._open_details)
        self.details_button.setEnabled(bool(notes_url))
        buttons.addWidget(self.details_button)
        buttons.addStretch(1)
        buttons.addWidget(self.later_button)
        buttons.addWidget(self.update_button)
        layout.addLayout(buttons)

    def _accept_update(self):
        self.update_requested.emit()
        self.accept()

    def _defer(self):
        self.deferred.emit()
        self.reject()

    def _open_details(self):
        if self._notes_url:
            QDesktopServices.openUrl(QUrl(self._notes_url))


class ForcedDialog(QDialog):
    """Modal, unclosable prompt for a below-minimum client."""

    update_requested = Signal()
    quit_requested = Signal()

    def __init__(self, min_supported, *, version=None, can_download=True,
                 notes_url='', parent=None):
        super().__init__(parent)
        self.setWindowTitle('需要更新')
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        self._notes_url = notes_url
        self._allow_close = False

        layout = QVBoxLayout(self)
        required = f'需升级到 {min_supported} 或更高版本。'
        if version:
            required = f'需升级到 {version}（最低 {min_supported}）。'
        layout.addWidget(QLabel(required))
        layout.addWidget(QLabel('当前版本已无法继续使用，请更新后再连接。'))

        buttons = QHBoxLayout()
        self.quit_button = QPushButton('退出')
        self.quit_button.clicked.connect(self._quit)
        self.download_button = QPushButton('打开下载页')
        self.download_button.clicked.connect(self._open_details)
        self.download_button.setVisible(not can_download)
        self.download_button.setEnabled(bool(self._notes_url))
        self.update_button = QPushButton('立即更新')
        self.update_button.clicked.connect(self.update_requested.emit)
        self.update_button.setVisible(can_download)
        buttons.addWidget(self.quit_button)
        buttons.addStretch(1)
        buttons.addWidget(self.download_button)
        buttons.addWidget(self.update_button)
        layout.addLayout(buttons)

    def allow_close(self):
        self._allow_close = True

    def reject(self):
        # Esc must not dismiss a forced update.
        if self._allow_close:
            super().reject()

    def closeEvent(self, event):
        if self._allow_close:
            event.accept()
        else:
            event.ignore()

    def _quit(self):
        self.quit_requested.emit()

    def _open_details(self):
        if self._notes_url:
            QDesktopServices.openUrl(QUrl(self._notes_url))


class DownloadDialog(QDialog):
    """Progress window shown while the updater downloads and prepares."""

    def __init__(self, version='', parent=None):
        super().__init__(parent)
        self.setWindowTitle('正在下载更新')
        self.setModal(False)
        self._allow_close = False
        layout = QVBoxLayout(self)
        self.label = QLabel(f'正在下载会参谋 {version}…' if version else '正在下载更新…')
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        layout.addWidget(self.label)
        layout.addWidget(self.progress_bar)

    def set_progress(self, received, total):
        if total <= 0:
            self.progress_bar.setRange(0, 0)
            return
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(min(100, int(received * 100 / total)))

    def set_message(self, message):
        self.label.setText(message)

    def allow_close(self):
        self._allow_close = True

    def closeEvent(self, event):
        if self._allow_close:
            event.accept()
        else:
            event.ignore()
