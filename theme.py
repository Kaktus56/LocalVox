from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor

try:
    import qtawesome as qta
except ImportError:
    qta = None

BG = "#0b1a33"
PANEL = "#12264d"
BORDER = "#24406e"
ACCENT = "#ff9f43"
ACCENT_H = "#ffb066"
TEXT = "#e8eef8"
MUTED = "#8fa3c8"
DANGER = "#ff6b6b"
OK = "#4cd97b"


def icon(name: str, color: str = TEXT) -> QIcon:
    if qta:
        return qta.icon(name, color=color)
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(10, 10, 44, 44)
    p.end()
    return QIcon(pm)

'''------'''

QSS = f"""
QWidget {{ background: {BG}; color: {TEXT}; font-size: 14px; }}
QLabel {{ background: transparent; }}
QLabel[muted="true"] {{ color: {MUTED}; font-size: 12px; }}
QGroupBox {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px;
             margin-top: 16px; padding: 18px 12px 12px 12px; font-weight: bold; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 6px; color: {MUTED}; }}
QPushButton {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 8px; padding: 9px 16px; }}
QPushButton:hover {{ background: #1a3260; }}
QPushButton:disabled {{ color: {MUTED}; background: #101f3d; }}
QPushButton[accent="true"] {{ background: {ACCENT}; color: {BG}; border: none; font-weight: bold; }}
QPushButton[accent="true"]:hover {{ background: {ACCENT_H}; }}
QPushButton[ghost="true"] {{ background: transparent; border: 1px solid {ACCENT}; color: {ACCENT}; }}
QLineEdit, QComboBox {{ background: #0e2142; border: 1px solid {BORDER}; border-radius: 8px; padding: 8px 10px; }}
QComboBox QAbstractItemView {{ background: #0e2142; selection-background-color: {ACCENT}; selection-color: {BG}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QRadioButton, QCheckBox {{ spacing: 8px; padding: 3px 0; background: transparent; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border: 2px solid {BORDER}; border-radius: 9px; background: #0e2142; }}
QRadioButton::indicator:checked {{ border-color: {ACCENT}; background: {ACCENT}; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 2px solid {BORDER}; border-radius: 4px; background: #0e2142; }}
QCheckBox::indicator:checked {{ border-color: {ACCENT}; background: {ACCENT}; }}
QProgressBar {{ background: #0e2142; border: none; border-radius: 4px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QPlainTextEdit {{ background: #0e2142; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px; }}
QScrollArea {{ border: none; }}
QToolTip {{ background: {PANEL}; color: {TEXT}; border: 1px solid {BORDER}; }}
"""

MIC_STYLE = {
    "idle": "QPushButton#micButton{background:#3a4a60;border:none;border-radius:70px;}"
            "QPushButton#micButton:hover{background:#4a5a70;}"
            "QPushButton#micButton:disabled{background:#22334f;}",
    "listening": f"QPushButton#micButton{{background:{ACCENT};border:none;border-radius:70px;}}"
                 f"QPushButton#micButton:hover{{background:{ACCENT_H};}}",
    "paused": "QPushButton#micButton{background:#7a5c2e;border:none;border-radius:70px;}"
              "QPushButton#micButton:hover{background:#8a6c3e;}",
}

BANNER_STYLE = {
    "info": f"background:{PANEL};color:{OK};border:1px solid {BORDER};border-radius:8px;padding:8px 12px;",
    "error": f"background:#3a1522;color:{DANGER};border:1px solid #6e2436;border-radius:8px;padding:8px 12px;",
}