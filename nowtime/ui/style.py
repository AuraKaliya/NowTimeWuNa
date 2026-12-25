"""Small vector controls stay crisp when the pet moves between different DPIs."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout

STYLE = """
QWidget { color:#1A2846; font:14px "Microsoft YaHei UI"; }
QLabel#name {font:700 19px "Segoe UI","Microsoft YaHei UI"; color:#1C2C51;}
QLabel#status {color:#354B64; font-size:12px;}
QLabel#dot {background:#169979; border-radius:3px;}
QLabel#dot[active="true"] {background:#5461D8;}
QLabel#hero {color:#172750; font-size:28px; font-weight:700;}
QLabel#hero[compact="true"] {font-size:21px;}
QLabel#light {color:#384B6E; font-size:14px;}
QLabel#title {font-weight:700; font-size:21px; color:#1B2E53;}
QLabel#small {color:#596680; font-size:12px;}
QLabel#sub {color:#4C5C78; font-size:13px;}
QLabel#warning {color:#B83538; font-size:13px;}
QFrame#shortcuts {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 rgba(255,255,255,201),stop:1 rgba(255,255,255,119));
    border:1px solid rgba(255,255,255,235); border-radius:22px;
}
QFrame#divider {background:rgba(99,118,164,34);}
QLabel#option {color:#1C2B4B; font-size:15px; font-weight:600;}
QLabel#purpose {color:#536786; font-size:12px;}
QTextEdit#bubble, QLabel#bubble {border:1px solid rgba(255,255,255,225); padding:10px 13px; color:#172A49; background:rgba(255,255,255,200); border-radius:16px; border-top-left-radius:5px;}
QTextEdit#user, QLabel#user {border:1px solid rgba(81,99,195,50); padding:10px 13px; background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #5167D9,stop:1 #6354C5); color:white; border-radius:16px; border-top-right-radius:5px;}
QTextEdit#hint, QLabel#hint {border:1px solid rgba(255,255,255,174); font-size:12px; color:#405578; background:rgba(255,255,255,118); padding:10px 12px; border-radius:13px;}
QTextEdit#alert, QLabel#alert {border:1px solid #F6D5C7; font-size:13px; color:#963B2C; background:#FFF1EA; padding:9px 11px; border-radius:13px;}
QLabel#listening {color:#35439B; background:rgba(255,255,255,176); border-radius:12px; padding:8px 11px; font-size:13px;}
QPushButton {border:1px solid transparent; background:transparent; border-radius:11px; padding:6px 9px; font-size:13px;}
QPushButton:hover {background:rgba(255,255,255,166);}
QPushButton:pressed {background:rgba(163,180,231,81);}
QPushButton:checked {background:#E1E8FF; color:#3443A3;}
QPushButton:disabled {color:#7C879D;}
QPushButton:focus {border-color:#7283D9;}
QPushButton#header {background:rgba(255,255,255,113); border:1px solid rgba(255,255,255,167); border-radius:17px; padding:0;}
QPushButton#header:hover {background:rgba(255,255,255,225);}
QPushButton#header:pressed {background:#D4DEFA;}
QPushButton#act, QPushButton#deep, QPushButton#send {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:0.7,stop:0 #4774E8,stop:1 #6653CD);
    border:1px solid rgba(73,90,178,92); color:white; font-weight:600; padding:9px 18px; border-radius:13px;
}
QPushButton#act:hover, QPushButton#deep:hover, QPushButton#send:hover {background:#4257C8;}
QPushButton#act:pressed, QPushButton#deep:pressed, QPushButton#send:pressed {background:#323F9D;}
QPushButton#act:disabled, QPushButton#deep:disabled {background:#BCC6E0; border-color:transparent;}
QPushButton#deep {border-radius:21px; padding:0 20px; font-size:15px;}
QPushButton#stop,QPushButton#danger {background:#CC394D; color:white; padding:8px 12px; border-radius:13px;}
QPushButton#stop:hover,QPushButton#danger:hover {background:#AE263F;}
QPushButton#send, QPushButton#stop {padding:0; border-radius:19px;}
QPushButton#flat {background:rgba(255,255,255,160); border:1px solid rgba(255,255,255,220); color:#37496C; padding:8px 13px;}
QPushButton#flat:hover {background:white;}
QPushButton#target {background:rgba(242,255,250,210); color:#146455; padding:8px; text-align:left;}
QPushButton#tile {background:transparent; border-radius:15px; padding:0;}
QPushButton#tile:hover {background:rgba(255,255,255,165);}
QPushButton#tile:pressed {background:rgba(210,222,255,176);}
QPushButton#next {background:#E0E8FF; color:#3243AD; font-size:12px; padding:7px;}
QPushButton#tool, QPushButton#mic {padding:6px 8px; font-size:13px; color:#3A4F71; border-radius:15px;}
QPushButton#tool:hover,QPushButton#mic:hover {background:#E9EDFC;}
QPushButton#tool:checked {background:#E8ECFF; color:#3546A4;}
QPushButton#tool::menu-indicator {image:none; width:0;}
QPushButton#mic:checked {background:#D6F4E8; color:#106654;}
QPushButton#disclosure {text-align:left; color:#405699; padding:5px 3px;}
QPushButton#disclosure:checked {background:rgba(255,255,255,90);}
QFrame#segments {background:rgba(145,165,221,44); border:1px solid rgba(255,255,255,153); border-radius:15px;}
QPushButton#reply {color:#475879; padding:7px 6px;}
QPushButton#reply:checked {background:white; color:#3A51AA; font-weight:600;}
QPushButton#header:focus, QPushButton#tile:focus, QPushButton#flat:focus, QPushButton#tool:focus,
QPushButton#mic:focus, QPushButton#disclosure:focus {border-color:#6477D8;}
QFrame#composer {border-radius:22px; border:1px solid white; background:rgba(255,255,255,194);}
QFrame#composer[focus="true"] {border-color:#8E9EE0; background:rgba(255,255,255,226);}
QPlainTextEdit#entry {background:transparent; border:none; padding:3px; font-size:15px; selection-background-color:#5265C4; selection-color:white;}
QComboBox,QLineEdit {border:1px solid rgba(104,126,186,63); background:rgba(255,255,255,195); padding:8px 11px; border-radius:11px; selection-background-color:#4556CC; selection-color:white;}
QComboBox {padding-right:26px; combobox-popup:0;}
QComboBox::down-arrow {image:none;}
QComboBox::drop-down {border:none; width:25px;}
QComboBox:focus,QLineEdit:focus {border:1px solid #6D81D6; background:white;}
QComboBox:disabled,QLineEdit:disabled {background:rgba(255,255,255,80); color:#707E99;}
QComboBox QAbstractItemView {background:#FAFBFF; border:1px solid #D8DFF0; selection-background-color:#E3EAFF; selection-color:#243E84; outline:0;}
QComboBox QAbstractItemView::item {min-height:34px; padding:0 7px; border-radius:7px;}
QComboBox QAbstractItemView::item:selected {background:#E3EAFF; color:#243E84;}
QFrame#choices {
    background:qlineargradient(x1:0,y1:0,x2:0.8,y2:1,stop:0 #F1F5FF,stop:0.46 #FFFFFF,stop:1 #F7F6FF);
    border:1px solid #D3DDF5; border-radius:16px;
}
QLineEdit#lookup {padding:4px 8px; font-size:13px; background:white;}
QPushButton#category {font-size:13px; padding:0; border-radius:9px; color:#506180;}
QPushButton#category:hover {background:#EFF2FF;}
QPushButton#category:checked {background:#DFE7FF; color:#314BBD; font-weight:600;}
QListView#sourceList {background:transparent; border:none; outline:0;}
QTabWidget::pane {border:0; background:transparent;}
QTabBar::tab {padding:8px 16px; color:#4D6085; margin:1px 4px 1px 0; border-radius:11px;}
QTabBar::tab:selected {color:#304CA7; font-weight:600; background:rgba(255,255,255,222);}
QTabBar::tab:hover:!selected {background:rgba(255,255,255,120);}
QScrollArea, QWidget#history {background:transparent; border:none;}
QScrollBar:vertical {background:transparent; width:6px; margin:0;}
QScrollBar::handle:vertical {background:rgba(135,155,200,118); border-radius:3px; min-height:22px;}
QScrollBar::handle:vertical:hover {background:#A2B3DB;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
QScrollBar::sub-page:vertical,QScrollBar::add-page:vertical {background:transparent;}
QToolTip {background:#233154; border:0; padding:6px; color:white;}
QMenu {background:#FBFCFF; padding:6px; border:1px solid #D8DFF0;}
QMenu::item {padding:8px 28px 8px 34px; border-radius:7px;}
QMenu::item:selected {background:#E9EDFF; color:#3445B2;}
QMenu::item:disabled {color:#8A91A7;}
QMenu::separator {height:1px; background:#E3E8F3; margin:5px 9px;}
QCheckBox {spacing:9px; font-size:13px; padding:1px 0;}
QCheckBox::indicator {width:31px; height:18px; border:none; image:none; background:transparent;}
QCheckBox:disabled {color:#707D96;}
QFrame#review {background:rgba(255,250,237,245); border:1px solid #FFF5D8; border-radius:18px;}
QLabel#reviewTitle {color:#744517; font-size:14px; font-weight:600;}
QTextEdit#proposal {background:transparent; color:#503720; border:none; font-size:13px;}
QFrame#scope {background:rgba(242,255,253,207); border:1px solid rgba(255,255,255,241); border-radius:18px;}
QLabel#scopeTitle {color:#104D4D; font-weight:600; font-size:13px;}
QLabel#scopeText {color:#335F68; font-size:12px;}
QLabel#progress {color:#146957; font-size:12px; font-weight:600;}
QPushButton#leave {color:#14584F; background:rgba(255,255,255,205); border-radius:12px; padding:7px 12px;}
QPushButton#leave:hover {background:#C3374C; color:white;}
"""

PATHS = {
    "window": '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M3 9h18M7 6.5h.1M10 6.5h.1"/>',
    "layers": '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M15 5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2"/>',
    "popup": '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M7 10h10M13 15h4"/>',
    "globe": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18 15 15 0 0 1 0-18Z"/>',
    "message": '<path d="M8 19H5a3 3 0 0 1-3-3V7a3 3 0 0 1 3-3h14a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3h-5l-6 3Z"/><path d="M7 9h10M7 14h6"/>',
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
