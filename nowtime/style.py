"""Small vector controls stay crisp when the pet moves between different DPIs."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout

STYLE = """
QWidget { color:#202944; font:14px "Microsoft YaHei UI"; }
QFrame#card, QDialog { background:#FAFBFF; }
QFrame#card { border:1px solid #DDE2F0; border-radius:22px; }
QLabel#name {font:700 19px "Segoe UI","Microsoft YaHei UI"; color:#212D51;}
QLabel#status { color:#59667E; font-size:12px; }
QLabel#dot { background:#27A984; border-radius:3px; }
QLabel#hero {color:white; font-size:22px; font-weight:700;}
QLabel#light {color:#ECEDFF; font-size:13px;}
QLabel#title {font-weight:700; font-size:20px;}
QLabel#small { color:#6C748A; font-size:12px; }
QLabel#sub { color:#59667E; font-size:13px; }
QLabel#warning {color:#B83538; font-size:13px;}
QFrame#shortcuts { background:white; border:1px solid #E1E6F3; border-radius:16px; }
QFrame#divider { background:#E9EDF6; }
QLabel#option {color:#1C2846; font-size:14px; font-weight:600;}
QLabel#purpose { color:#65718D; font-size:12px; }
QTextEdit#bubble, QLabel#bubble { border:none; padding:10px 13px; color:#202944; background:#EBEFF9; border-radius:15px; border-top-left-radius:4px; }
QTextEdit#user, QLabel#user { border:none; padding:10px 13px; background:#4656C6; color:white; border-radius:15px; border-top-right-radius:4px; }
QTextEdit#hint, QLabel#hint { border:none; font-size:12px; color:#485777; background:#EDF2FF; padding:9px 11px; border-radius:10px; }
QTextEdit#alert, QLabel#alert { border:none; font-size:13px; color:#983D29; background:#FFEFE9; padding:9px 11px; border-radius:10px; }
QLabel#listening { color:#3245AF; background:#E7ECFF; border-radius:10px; padding:8px 11px; font-size:13px; }
QPushButton { border:none; background:transparent; border-radius:9px; padding:6px 9px; font-size:13px; }
QPushButton:hover {background:#E8ECF8;}
QPushButton:pressed {background:#D8E0F8;}
QPushButton:checked {background:#E4E9FF; color:#3243AD;}
QPushButton:disabled {color:#8B94A7;}
QPushButton#act {background:#4556CC; color:white; font-weight:600; padding:8px 16px; border-radius:10px;}
QPushButton#act:hover { background:#3647B9; }
QPushButton#act:pressed { background:#2C3998; }
QPushButton#act:disabled {background:#AAB2CC;}
QPushButton#stop,QPushButton#danger {background:#CC3F50; color:white; padding:8px 12px; border-radius:11px;}
QPushButton#stop:hover,QPushButton#danger:hover {background:#B52940;}
QPushButton#stop {padding:0;}
QPushButton#send {background:#4556CC; color:white; padding:0; border-radius:11px;}
QPushButton#send:hover { background:#3443B0; }
QPushButton#flat { background:#EBEEF8; color:#414E72; padding:8px 12px; }
QPushButton#flat:hover { background:#E0E5F7; }
QPushButton#target { background:#E4F5F0; color:#196353; padding:8px; text-align:left; }
QPushButton#tile { background:transparent; padding:0; }
QPushButton#tile:hover { background:#F1F4FF; }
QPushButton#tile:pressed { background:#E8EEFF; }
QPushButton#deep { background:#FFE3A0; color:#2F2848; padding:8px 13px; border-radius:10px; font-weight:600; font-size:14px; }
QPushButton#deep:hover { background:#FFEDBF; }
QPushButton#deep:pressed { background:#FACF71; }
QPushButton#live { background:#126E68; color:white; text-align:left; padding:10px 13px; font-weight:600; font-size:14px; }
QPushButton#live:hover { background:#0F5E59; }
QPushButton#next {background:#E6EBFF; color:#3243AD; font-size:12px; padding:7px;}
QPushButton#tool {padding:6px 8px; font-size:13px; color:#465373;}
QPushButton#tool:checked {background:#E8EBFF; color:#3643B1;}
QPushButton#tool::menu-indicator {image:none; width:0;}
QPushButton#mic {padding:7px 9px; font-size:13px; color:#363F60;}
QPushButton#mic:checked {background:#DDF4EC; color:#146957;}
QFrame#composer {border-radius:16px; border:1px solid #D6DDED; background:white;}
QFrame#composer[focus="true"] {border-color:#A5B3E9;}
QPlainTextEdit#entry {background:transparent; border:none; padding:3px; selection-background-color:#4D59B7; selection-color:white;}
QComboBox,QLineEdit {border:1px solid #D9DEEC; background:white; padding:7px 10px; border-radius:8px; selection-background-color:#4556CC; selection-color:white;}
QComboBox {padding-right:24px;}
QComboBox::drop-down {border:none; width:25px;}
QComboBox:focus,QLineEdit:focus {border:1px solid #8090E6;}
QComboBox:disabled,QLineEdit:disabled {background:#EEF1FA; color:#798599;}
QComboBox QAbstractItemView {background:white; border:1px solid #D8DFF0; selection-background-color:#4556CC; selection-color:white; outline:0;}
QComboBox QAbstractItemView::item {min-height:28px;}
QScrollArea, QWidget#history {background:transparent;border:none;}
QScrollBar:vertical {background:transparent; width:6px; margin:0;}
QScrollBar::handle:vertical {background:#C9D0E4; border-radius:3px; min-height:22px;}
QScrollBar::handle:vertical:hover {background:#ABB4D7;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
QScrollBar::sub-page:vertical,QScrollBar::add-page:vertical {background:transparent;}
QToolTip { background:#243052; border:0; padding:6px; color:white;}
QMenu {background:white; padding:6px; border:1px solid #D8DFF0;}
QMenu::item {padding:8px 28px 8px 34px; border-radius:6px;}
QMenu::item:selected {background:#E9EDFF; color:#3445B2;}
QMenu::item:disabled {color:#8A91A7;}
QMenu::separator {height:1px; background:#E3E8F3; margin:5px 9px;}
QCheckBox {spacing:8px; font-size:13px;}
QCheckBox:disabled {color:#808A9E;}
QFrame#review {background:#FFF7E6; border:1px solid #F4DFB4; border-radius:15px;}
QLabel#reviewTitle {color:#704923; font-size:13px; font-weight:600;}
QTextEdit#proposal {background:transparent; color:#503720; border:none; font-size:13px;}
QFrame#scope {background:#E7F6F3; border:1px solid #CBE9E1; border-radius:14px;}
QLabel#scopeTitle { color:#114D4D; font-weight:600; font-size:13px; }
QLabel#scopeText {color:#426E70; font-size:11px;}
QLabel#progress {color:#146957; font-size:12px; font-weight:600;}
QPushButton#leave { color:#165650; background:white; padding:6px 10px; border-radius:8px; }
QPushButton#leave:hover { background:#BF3545; color:white; }
"""

PATHS = {
    "pointer": '<path d="M5 3l15 9-7 1 4 6-3 2-4-7-5 5Z"/>',
    "right": '<path d="M9 5l7 7-7 7"/>',
    "down": '<path d="M6 9l6 6 6-6"/>',
    "tools": '<rect x="3" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/><path d="M17.5 3v7M14 6.5h7"/>',
    "inspect": '<circle cx="10" cy="10" r="7"/><path d="m15 15 6 6m-14-11 2 2 4-4"/>',
    "share": '<rect x="2" y="4" rx="2" width="20" height="14"/><path d="M8 21h8M12 18v3M6 14l4-4-4-4m6 8h5"/>',
    "orbit": '<path d="M3 12q7-1 9-9 1 7 9 9-8 1-9 9-2-8-9-9Z"/><path d="M18 2v5m-2.5-2.5h5"/>',
    "mic": '<rect x="9" y="3" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 17v4M9 21h6"/>',
    "sound": '<path d="M3 10v5h4l5 4V5L7 10zM16 9a5 5 0 0 1 0 6M19 6a9 9 0 0 1 0 12"/>',
    "mute": '<path d="M3 10v5h4l5 4V5L7 10zM16 10l5 5m-5 0 5-5"/>',
    "deep": '<path d="M3 12h2m3-5v10m4-14v18m4-14v10m3-5h2"/>',
    "native": '<rect x="2" y="5" width="14" height="14" rx="3"/><path d="M16 10l6-4v12l-6-4M6 11v2m3-5v8m3-6v4"/>',
    "live": '<path d="M3 10V6a3 3 0 0 1 3-3h4m4 0h4a3 3 0 0 1 3 3v4m0 4v4a3 3 0 0 1-3 3h-4m-4 0H6a3 3 0 0 1-3-3v-4M6 12h2l2-4 3 8 2-4h3"/>',
    "screen": '<rect x="2" y="4" rx="2" width="20" height="14"/><path d="M8 21h8M12 18v3M6 8h4M6 11h2"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2" fill="white"/>',
    "send": '<path d="M12 20V4m-7 7 7-7 7 7"/>',
    "close": '<path d="M6 6l12 12M6 18 18 6"/>',
    "minus": '<path d="M5 12h14"/>',
    "sliders": '<path d="M4 7h4m4 0h8M4 17h9m4 0h3"/><circle cx="10" cy="7" r="2.3"/><circle cx="15" cy="17" r="2.3"/>',
    "clear": '<path d="M12 4H6q-3 0-3 3v11q0 3 3 3h11q3 0 3-3v-6M10 11l8-8 3 3-8 8-4 1z"/>',
    "refresh": '<path d="M20 5v6h-6m6 0a8 8 0 1 0-1 6"/>',
    "plus": '<path d="M4 12h16M12 4v16"/>',
}


def icon(key, color="#495674"):
    data = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round">'
        + PATHS[key]
        + "</svg>"
    )
    pix = QPixmap(60, 60)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(data.encode()).render(painter)
    painter.end()
    return QIcon(pix)


def btn(name, glyph="", text="", kind="", check=False):
    w = QPushButton(text)
    w.setAutoDefault(False)
    w.setObjectName(kind)
    w.setAccessibleName(name)
    w.setToolTip(name)
    w.setCursor(Qt.PointingHandCursor)
    w.setCheckable(check)
    if glyph:
        w.setIcon(icon(glyph))
        w.setIconSize(QSize(18, 18))
        if not text:
            w.setFixedSize(34, 34)
    return w


def label(text, kind="", wrap=False):
    w = QLabel()
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(kind)
    w.setText(text)
    w.setWordWrap(wrap)
    return w


def box(parent=None, vertical=False, gap=6, margins=(0, 0, 0, 0)):
    layout = QVBoxLayout(parent) if vertical else QHBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(gap)
    return layout
