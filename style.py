from PySide6.QtCore import Qt, QSize, QRect, QPointF
from PySide6.QtGui import QColor, QPixmap, QIcon, QPainter, QFont, QPolygonF
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QFrame
from functools import lru_cache

BLUE = "#2657D8"
INK = "#142640"
SUB = "#5B6D86"
FAINT = "#8492A6"
TEAL = "#047E6A"
RED = "#BF4143"
AMBER = "#B56413"
VIOLET = "#714CBD"
COLORS = {
    "ok": TEAL,
    "behind": AMBER,
    "samever": RED,
    "altered": RED,
    "error": RED,
    "empty": FAINT,
    "unknown": AMBER,
    "local": VIOLET,
    "ahead": BLUE,
    "both": RED,
    "different": AMBER,
}
BG = {
    BLUE: "#EAF0FF",
    TEAL: "#E1F6EE",
    RED: "#FDECEE",
    VIOLET: "#F1EDFD",
    AMBER: "#FFF2DD",
    FAINT: "#F0F3F8",
    SUB: "#EAF0F7",
}
CSS = """
QWidget{font-family:'Microsoft YaHei UI';font-size:13px;color:#142640;}
QMainWindow,QDialog,#canvas{background:#F4F6FA}
QFrame#card,QWidget#panel{background:white;border:1px solid #DFE5EF;border-radius:12px}
QFrame#top{background:white;border-bottom:1px solid #DFE5EF}
QLabel{background:transparent;border:0}
QPushButton{min-height:32px;border-radius:7px;background:white;border:1px solid #D9E1EE;padding:0 12px;font-weight:500}
QPushButton:hover{border-color:#9CB1D9;background:#F5F8FF}
QPushButton:pressed{background:#E2EBFF}
QPushButton:disabled{color:#8A9CB6;background:#F0F4F9}
QPushButton#primary{background:#2657D8;color:white;border:1px solid #2657D8;font-weight:600}
QPushButton#primary:hover{background:#1946BC}
QPushButton#primary:disabled{background:#7592E0;border-color:#7592E0}
QPushButton#flat{border:none;background:transparent;padding:0px 8px;color:#556983}
QPushButton#flat:hover{background:#EDF2FA;color:#2657D8}
QPushButton#tab{border:0;border-radius:6px;background:transparent;color:#506581;padding:0 11px}
QPushButton#tab:checked{background:#EAF0FF;color:#244FCB;font-weight:600}
QPushButton#tab:hover{background:#F1F5FC}
QLineEdit,QComboBox,QSpinBox{background:white;min-height:32px;border:1px solid #D9E1EE;border-radius:7px;padding:0 9px;selection-background-color:#2657D8}
QLineEdit:focus,QComboBox:focus{border:1px solid #6088DE}
QComboBox QAbstractItemView{background:white;selection-background-color:#EAF0FF;selection-color:#142640;outline:none;}
QListWidget,QPlainTextEdit,QTextBrowser{background:white;border:1px solid #DFE5EF;border-radius:7px;padding:6px;outline:none;}
QListWidget::item{padding:8px;border-radius:5px}
QListWidget::item:selected{background:#EAF0FF;color:#1744BA;}
QListWidget::item:hover{background:#F3F6FA;}
QCheckBox{spacing:8px;min-height:22px}
QScrollBar:vertical{width:10px;background:transparent;margin:0}
QScrollBar:horizontal{height:10px;background:transparent;margin:0}
QScrollBar::handle{background:#CCD6E4;min-height:24px;min-width:24px;border-radius:5px}
QScrollBar::handle:hover{background:#A8B8CF}
QScrollBar::add-line,QScrollBar::sub-line{width:0;height:0}
QScrollBar::add-page,QScrollBar::sub-page{background:transparent}
QToolTip{background:#182B48;color:white;border:0;padding:8px}
QMenu{background:white;border:1px solid #DFE5EF;padding:5px}
QMenu::item{padding:7px 20px}
QMenu::item:selected{background:#EAF0FF}
QMenu::separator{height:1px;background:#EDF0F6;margin:4px}
"""
ICONS = {
    "folder": '<path d="M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M3 10h18"/>',
    "dev": '<path d="m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16"/>',
    "main": '<circle cx="6" cy="5" r="2.6"/><circle cx="6" cy="19" r="2.6"/><circle cx="18" cy="6" r="2.6"/><path d="M6 8v8m0-2c0-5 12 1 12-5"/>',
    "run": '<rect x="3" y="4" width="18" height="13" rx="2.4"/><path d="M8 21h8m-4-4v4"/><path d="m10 8 4 2.5-4 2.5z"/>',
    "external": '<path d="M14 4h6v6M20 4l-9 9m7 0v5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h5"/>',
    "refresh": '<path d="M20 10a8 8 0 0 0-14-4l-2 3m0-5v5h5m-5 5a8 8 0 0 0 14 4l2-3m0 5v-5h-5"/>',
    "float": '<rect x="3" y="4" width="18" height="16" rx="2"/><rect x="11" y="11" width="7" height="6" rx="1"/>',
    "settings": '<path d="M3 6h4m5 0h9M3 12h10m5 0h3M3 18h3m5 0h10"/><circle cx="9.5" cy="6" r="2.1"/><circle cx="15.5" cy="12" r="2.1"/><circle cx="8.5" cy="18" r="2.1"/>',
    "search": '<circle cx="10" cy="10" r="6.8"/><path d="m15 15 6 6"/>',
    "copy": '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 4H5a2 2 0 0 0-2 2v9"/>',
    "close": '<path d="m6 6 12 12m0-12L6 18"/>',
    "up": '<path d="m6 15 6-6 6 6"/>',
    "down": '<path d="m6 9 6 6 6-6"/>',
    "pin": '<path d="m14 3 7 7-3 1-4 4v4l-9-9h4l4-4zM9 15l-6 6"/>',
    "next": '<path d="m9 6 6 6-6 6"/>',
    "pr": '<circle cx="6" cy="5" r="2.4"/><circle cx="6" cy="19" r="2.4"/><circle cx="18" cy="19" r="2.4"/><path d="M6 8v8m12 0V9a3 3 0 0 0-3-3h-3m3-3-3 3 3 3"/>',
    "check": '<path d="m4 12 5 5L20 6"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.4"/>',
    "box": '<path d="M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5"/>',
}


@lru_cache(None)
def icon(name, color=SUB):
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    svg = (
        '<svg width="24" height="24" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg" fill="none" stroke="'
        + color
        + '" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        + ICONS[name]
        + "</svg>"
    )
    QSvgRenderer(svg.encode()).render(p)
    p.end()
    return QIcon(pix)


def mark(color=BLUE):
    pic = QPixmap(128, 128)
    pic.fill(Qt.transparent)
    p = QPainter(pic)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawRoundedRect(1, 1, 126, 126, 32, 32)
    for y, c in [(78, "#73E5CA"), (57, "#C6D9FF"), (36, "#FFFFFF")]:
        p.setBrush(QColor(c))
        p.drawPolygon(
            QPolygonF(
                [QPointF(20, y + 5), QPointF(64, y - 16), QPointF(108, y + 5), QPointF(64, y + 26)]
            )
        )
        if y != 36:
            p.setBrush(QColor(color))
            p.drawPolygon(
                QPolygonF(
                    [QPointF(14, y - 9), QPointF(64, y + 14), QPointF(114, y - 9), QPointF(64, y - 28)]
                )
            )
    p.end()
    return QIcon(pic)


def layout(parent=None, vertical=False, m=0, g=8):
    box = (QVBoxLayout if vertical else QHBoxLayout)(parent)
    box.setContentsMargins(*((m,) * 4 if isinstance(m, int) else m))
    box.setSpacing(g)
    return box


def put(box, *widgets):
    for w in widgets:
        if w is None:
            box.addStretch()
        elif isinstance(w, int):
            box.addSpacing(w)
        elif isinstance(w, QWidget):
            box.addWidget(w)
        else:
            box.addLayout(w)
    return box


def label(text="", size=13, color=INK, bold=False):
    a = QLabel(str(text))
    a.setTextFormat(Qt.PlainText)
    a.setStyleSheet(f"color:{color};font-size:{size}px;font-weight:{600 if bold else 400}")
    return a


def btn(text, action, ico=None, kind="", tip=""):
    b = QPushButton(text)
    b.setObjectName(kind)
    b.setCursor(Qt.PointingHandCursor)
    b.setAutoDefault(False)
    if ico:
        b.setIcon(icon(ico, "white" if kind == "primary" else SUB))
        b.setIconSize(QSize(17, 17))
    if tip:
        b.setToolTip(tip)
    if action:
        b.clicked.connect(lambda _=False: action())
    return b


def frame(name="card"):
    f = QFrame()
    f.setObjectName(name)
    return f


def font(size=13, strong=False, mono=False):
    f = QFont("Consolas" if mono else "Microsoft YaHei UI")
    f.setPixelSize(size)
    if strong:
        f.setWeight(QFont.DemiBold)
    return f


def draw(p, x, y, w, h, s, c=INK, sz=13, bold=False, mono=False):
    p.setFont(font(sz, bold, mono))
    p.setPen(QColor(c))
    p.drawText(
        QRect(x, y, w, h),
        Qt.AlignLeft | Qt.AlignVCenter,
        p.fontMetrics().elidedText(str(s), Qt.ElideRight, max(1, w)),
    )


def chip(p, x, y, text, color):
    p.setFont(font(12, True))
    w = p.fontMetrics().horizontalAdvance(text) + 18
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(BG.get(color, "#F0F4FA")))
    p.drawRoundedRect(x, y, w, 22, 6, 6)
    draw(p, x + 9, y, w - 10, 22, text, color, 12, True)
