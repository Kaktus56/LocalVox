from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                               QProgressBar, QMenu)

import theme
from i18n import tr

_STATE_COLOR = {
    "idle": theme.MUTED,
    "listening": theme.ACCENT,
    "paused": "#c98f3d",
    "sleeping": theme.INFO,
    "commands": theme.OK,
}


class HudWindow(QWidget):
    moved = Signal(int, int)
    show_main_requested = Signal()
    hide_requested = Signal()
    quit_requested = Signal()
    toggle_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(232, 72)
        self.setWindowOpacity(0.93)
        self._drag = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self._panel = QWidget()
        self._panel.setObjectName("hudPanel")
        self._panel.setStyleSheet(
            f"QWidget#hudPanel {{ background: {theme.PANEL}; border: 1px solid {theme.BORDER};"
            f" border-radius: 14px; }}")
        root.addWidget(self._panel)
        v = QVBoxLayout(self._panel)
        v.setContentsMargins(12, 8, 12, 8)
        v.setSpacing(4)

        row = QHBoxLayout()
        self._dot = QLabel("●")
        self._dot.setStyleSheet(f"color: {theme.MUTED}; font-size: 12px;")
        row.addWidget(self._dot)
        self._state = QLabel(tr("hud.state_idle"))
        self._state.setStyleSheet(f"color: {theme.TEXT}; font-weight: bold; font-size: 12px;")
        row.addWidget(self._state)
        row.addStretch(1)
        v.addLayout(row)

        self._text = QLabel("")
        self._text.setStyleSheet(f"color: {theme.MUTED}; font-size: 11px;")
        v.addWidget(self._text)

        self._level = QProgressBar()
        self._level.setRange(0, 100)
        self._level.setTextVisible(False)
        self._level.setFixedHeight(4)
        v.addWidget(self._level)

    def set_state(self, state):
        color = _STATE_COLOR.get(state, theme.MUTED)
        self._dot.setStyleSheet(f"color: {color}; font-size: 12px;")
        self._state.setText(tr("hud.state_" + state))
        if state == "idle":
            self._level.setValue(0)

    def set_level(self, peak):
        self._level.setValue(min(100, int(peak * 100)))

    def set_text(self, text):
        fm = QFontMetrics(self._text.font())
        self._text.setText(fm.elidedText(text, Qt.TextElideMode.ElideRight, 208))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            self._drag = None
            self.moved.emit(self.x(), self.y())

    def mouseDoubleClickEvent(self, e):
        self.show_main_requested.emit()

    def contextMenuEvent(self, e):
        menu = QMenu(self)
        a_toggle = menu.addAction(tr("tray.toggle"))
        a_show = menu.addAction(tr("tray.show"))
        a_hide = menu.addAction(tr("hud.hide"))
        menu.addSeparator()
        a_quit = menu.addAction(tr("tray.quit"))
        act = menu.exec(e.globalPos())
        if act is a_toggle:
            self.toggle_requested.emit()
        elif act is a_show:
            self.show_main_requested.emit()
        elif act is a_hide:
            self.hide_requested.emit()
        elif act is a_quit:
            self.quit_requested.emit()