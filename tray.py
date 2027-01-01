from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QSystemTrayIcon, QMenu
from i18n import tr


class TrayIcon(QObject):
    show_requested = Signal()
    quit_requested = Signal()
    toggle_requested = Signal()
    hud_requested = Signal()

    def __init__(self, icon, parent=None):
        super().__init__(parent)
        self._tray = QSystemTrayIcon(icon, self)
        self._tray.setToolTip("Voice Input")
        self._menu = QMenu()
        for text, sig in [(tr("tray.show"), self.show_requested),
                          (tr("tray.toggle"), self.toggle_requested),
                          (tr("tray.hud"), self.hud_requested)]:
            a = QAction(text, self._menu)
            a.triggered.connect(sig)
            self._menu.addAction(a)
        self._menu.addSeparator()
        a_quit = QAction(tr("tray.quit"), self._menu)
        a_quit.triggered.connect(self.quit_requested)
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