from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QSystemTrayIcon, QMenu


class TrayIcon(QObject):
    show_requested = Signal()
    quit_requested = Signal()
    toggle_requested = Signal()

    def __init__(self, icon, parent=None):
        super().__init__(parent)
        self._tray = QSystemTrayIcon(icon, self)
        self._tray.setToolTip("Voice Input")
        self._menu = QMenu()
        a_show = QAction("Показать", self._menu)
        a_show.triggered.connect(self.show_requested)
        a_toggle = QAction("Старт / стоп записи", self._menu)
        a_toggle.triggered.connect(self.toggle_requested)
        a_quit = QAction("Выход", self._menu)
        a_quit.triggered.connect(self.quit_requested)
        self._menu.addAction(a_show)
        self._menu.addAction(a_toggle)
        self._menu.addSeparator()
        self._menu.addAction(a_quit)
        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._activated)

    def _activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_requested.emit()

    def show(self):
        self._tray.show()

    def hide(self):
        self._tray.hide()

    def set_icon(self, icon):
        self._tray.setIcon(icon)

    def set_tooltip(self, text):
        self._tray.setToolTip(text)

    def notify(self, title, msg):
        self._tray.showMessage(title, msg, QSystemTrayIcon.MessageIcon.Information, 2500)