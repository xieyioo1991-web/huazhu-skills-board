import sys, time
from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, QTimer
from PySide6.QtGui import QKeySequence, QShortcut, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QTableView,
    QStyledItemDelegate,
    QMainWindow,
    QMenu,
    QSystemTrayIcon,
    QStyle,
    QStackedWidget,
    QApplication,
    QCheckBox,
    QLineEdit,
    QComboBox,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from style import (
    AMBER,
    BG,
    BLUE,
    COLORS,
    CSS,
    FAINT,
    INK,
    QColor,
    QPainter,
    QPointF,
    QWidget,
    RED,
    SUB,
    TEAL,
    VIOLET,
    btn,
    chip,
    draw,
    font,
    frame,
    icon,
    label,
    layout,
    mark,
    put,
)
from engine import Engine, defaults, events, fingerprint, remote_snapshot, Row
from local import Side
from workspace_ui import Board
from upstream import project_url, project, save, load, HOME
from dialogs import Settings, Detail, async_do, openurl, when, pulls_dialog, pr_title

APP = "华筑 Skills 版本看板"
VERSION = "1.1.1"
UNMANAGED_LABEL = "未受管"


class Source(QWidget):
    def __init__(self, i, cb):
        super().__init__()
        self.i = i
        self.cb = cb
        self.setMinimumHeight(108)
        self.setCursor(Qt.PointingHandCursor)
        self.title = ["开发端", "GitHub", "运行端"][i]
        self.color = [BLUE, VIOLET, TEAL][i]
        self.detail = "等待读取"
        self.summary = ""
        self.indicator = ""
        self.location = None
        self.note = ""

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.cb()

    def enterEvent(self, e):
        self.update()

    def leaveEvent(self, e):
        self.update()

    def sync(self, res):
        if self.i == 1:
            m = res.main
            self.indicator = "main"
            self.location = project_url() + "/tree/main"
            if m:
                self.detail = "main   /   " + m["sha"][:8]
                self.summary = f"{sum('/' not in k for k in m['versions'])} 个技能    ·    {len(m['files']):,} 个文件"
                self.note = (
                    "离线缓存" if res.error else ("部分版号未知" if m.get("errors") else "正式版")
                )
                self.setToolTip(project() + "\n" + m["sha"] + "\n" + m["title"] + "\n" + res.error)
            else:
                self.detail = "无法核实 main"
                self.summary = "请检查网络或登录状态"
                self.note = "离线"
                self.setToolTip(res.error)
        else:
            j = self.i // 2
            r = res.repos[j]
            self.location = r.root
            self.detail = (r.branch + "   /   " + r.head[:8]) if r.head else (r.status or "检查目录")
            count = sum(row.sides[j].present and not row.extra for row in res.rows)
            files = sum(len(row.sides[j].files) for row in res.rows)
            self.summary = f"{count} 个技能    ·    {files:,} 个文件"
            if r.err:
                self.summary = r.err
            stale = r.origin and res.main and r.origin != res.main["sha"] and not res.error
            self.note = "目录不可用" if r.err else "待核实"
            if not r.err and not res.error and res.main:
                modes = [row.sides[j].mode for row in res.rows]
                bad = sum(m in ("error", "altered", "samever") for m in modes)
                changed = sum(m not in ("ok", "empty", "unknown") for m in modes)
                if j and bad:
                    self.note = f"{bad} 项异常"
                elif changed and (not j or changed != modes.count("behind")):
                    self.note = f"{changed} 项差异"
                elif "unknown" in modes:
                    self.note = f"{modes.count('unknown')} 项待核实"
                elif "behind" in modes:
                    self.note = f"{modes.count('behind')} 项待更新"
                elif "ok" in modes and all(m in ("ok", "empty") for m in modes):
                    self.note = "已装文件一致"
            self.setToolTip(
                r.summary()
                + ("\n本地 origin/main 与线上记录不同，文件已按 GitHub main 核对。" if stale else "")
                + "\n点击打开实际目录"
            )
        self.setAccessibleName(self.title + " " + self.detail + " " + self.summary + " " + self.note)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        c = self.color
        p.setPen(QColor("#ABBFEB" if self.underMouse() else "#DEE5F0"))
        p.setBrush(QColor("white"))
        p.drawRoundedRect(1, 1, w - 2, self.height() - 2, 12, 12)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(BG[c]))
        p.drawRoundedRect(17, 14, 30, 30, 8, 8)
        icon(["dev", "main", "run"][self.i], c).paint(p, 23, 20, 18, 18)
        draw(p, 56, 15, 100, 27, self.title, INK, 15, True)
        icon("external" if self.i == 1 else "folder", FAINT).paint(p, w - 34, 21, 16, 16)
        if self.note:
            cc = (
                TEAL
                if self.note in ("工作区干净", "正式版", "已装文件一致")
                else RED if self.note.endswith("项异常")
                else AMBER
                if self.note != "普通目录"
                else SUB
            )
            p.setFont(font(12, True))
            width = p.fontMetrics().horizontalAdvance(self.note)
            chip(p, w - 65 - width, 18, self.note, cc)
        draw(p, 18, 48, w - 28, 26, self.detail, INK, 17, True, bool("/" in self.detail))
        draw(p, 18, 76, w - 32, 21, self.summary, SUB, 12)


class TableModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.trees = {}
        self.cached = False
        self.prcache = False

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 7

    def headerData(self, col, orient, role):
        if role == Qt.DisplayRole and orient == Qt.Horizontal:
            return [
                "技能名称",
                "开发端",
                "GitHub  ·  main" + ("  (缓存)" if self.cached else ""),
                "运行端",
                "待合并 PR" + ("  (缓存)" if self.prcache else ""),
                "工作树",
                "",
            ][col]

    def data(self, idx, role=Qt.DisplayRole):
        if not idx.isValid() or idx.row() >= len(self.rows):
            return None
        r = self.rows[idx.row()]
        i = idx.column()
        if i == 5 and role in (Qt.DisplayRole, Qt.ToolTipRole, Qt.AccessibleTextRole):
            return "\n".join(t.name+' · '+t.state for t in self.trees.get(r.key,[])) or '未发现关联工作树'
        if role in (Qt.AccessibleTextRole, Qt.DisplayRole):
            if not i:
                return r.title + " " + r.key
            if i < 4:
                s = [r.sides[0], r.remote, r.sides[1]][i - 1]
                return s.ver + " " + s.reason
            if i == 4:
                return "\n".join(pr_title(p) for p in r.prs)
        if role == Qt.ToolTipRole:
            if i == 0:
                return r.key + ("\n注意，两端共用实际文件" if r.shared else "\n点击查看文件核验结果")
            if i == 4:
                return (
                    "\n".join(
                        pr_title(p) + "\n" + p["title"] + "\n" + p["versions"].get(r.key, "")
                        for p in r.prs
                    )
                    or "没有关联的待合并 PR"
                )
            if i < 4:
                s = [r.sides[0], r.remote, r.sides[1]][i - 1]
                headnote = f"与本地 HEAD 相差 {s.gitdiff} 个文件" if s.gitdiff is not None else ""
                return "\n".join(
                    x
                    for x in [
                        str(s.path or ""),
                        s.reason,
                        s.hint(),
                        s.pending_reason,
                        headnote,
                        s.comparison,
                        *s.errors[:1],
                    ]
                    if x
                )

    def setrows(self, rows, cache, prcache):
        if self.rows == rows and self.cached == cache and self.prcache == prcache:
            return
        self.beginResetModel()
        self.rows = rows
        self.cached = cache
        self.prcache = prcache
        self.endResetModel()


class Delegate(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.view = view

    def paint(self, p, opt, idx):
        row = idx.model().rows[idx.row()]
        col = idx.column()
        rect = opt.rect
        w = rect.width()
        h = rect.height()
        p.save()
        p.setClipRect(rect)
        p.translate(rect.topLeft())
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(
            0,
            0,
            w,
            h,
            QColor(
                "#EEF4FE"
                if opt.state & QStyle.State_Selected
                else "#F6F9FF"
                if self.view.hover == idx.row()
                else "white"
            ),
        )
        p.fillRect(0, h - 1, w, 1, QColor("#EDF1F6"))
        if col == 0:
            x = 18
            if row.extra:
                x += 15
                draw(p, 18, 12, 18, 22, "└", FAINT)
            if row.shared:
                draw(p, x, 7, w - x - 6, 22, row.title + "  · 共用文件", RED, 14, True)
            else:
                draw(p, x, 7, w - x - 6, 22, row.title, INK, 14, True)
            draw(p, x, 30, w - x - 5, 19, row.key.split("/")[-1], SUB, 12, False, True)
        elif col in (1, 3):
            s = row.sides[col // 2]
            color = COLORS.get(s.mode, SUB)
            if s.mode == "empty":
                draw(p, 17, 0, w - 20, h, s.reason, FAINT, 12)
            else:
                draw(p, 17, 7, w - 22, 21, s.ver, INK, 14, True, s.ver.isascii())
                if s.mode == "ok":
                    if idx.model().cached:
                        color = AMBER
                    icon("check", color).paint(p, 16, 33, 14, 14)
                    txt = "与缓存相同" if idx.model().cached else s.reason
                    draw(p, 33, 29, w - 36, 21, txt, color, 12)
                else:
                    chip(
                        p,
                        16,
                        29,
                        ("缓存 · " if idx.model().cached and s.mode != "unknown" else "") + s.reason,
                        color,
                    )
        elif col == 2:
            if row.main:
                draw(p, 17, 7, w - 22, 22, row.remote.ver, INK, 14, True, row.remote.ver.isascii())
                draw(p, 17, 30, w - 22, 20, f"{len(row.remote.files):,} 个文件", SUB, 12)
            else:
                draw(p, 17, 0, w - 20, h, "—", FAINT, 14)
        elif col == 4:
            if not row.prs:
                draw(p, 17, 0, w - 20, h, "—", FAINT)
            else:
                pr = row.prs[0]
                conflict = pr["conflict"] == "有冲突"
                fail = pr["checks"] == "失败"
                draw(
                    p,
                    17,
                    6,
                    w - 19,
                    23,
                    "#"
                    + str(pr["num"])
                    + "   "
                    + ("有冲突" if conflict else pr["checks"])
                    + ("  +" + str(len(row.prs) - 1) if len(row.prs) > 1 else ""),
                    RED if conflict or fail else VIOLET,
                    13,
                    True,
                )
                draw(p, 17, 30, w - 19, 20, pr["versions"][row.key], SUB, 12)
        elif col == 5:
            tasks = idx.model().trees.get(row.key, [])
            if not tasks:
                draw(p, 17, 0, w - 20, h, "—", FAINT)
            else:
                dirty = sum(bool(t.dirty) for t in tasks)
                conflict = any(t.level == 4 for t in tasks)
                draw(p, 17, 7, w - 19, 22, f"{len(tasks)} 个任务", BLUE, 13, True)
                draw(p,17,30,w-18,19,'模拟有冲突' if conflict else f'{dirty} 个有修改' if dirty else '查看详情',RED if conflict else AMBER if dirty else SUB,12)
        else:
            icon("next", FAINT).paint(p, 1, (h - 15) // 2, 15, 15)
        p.restore()


class Grid(QTableView):
    def __init__(self, cb):
        super().__init__()
        self.hover = -1
        self.open = cb
        self.setModel(TableModel())
        self.setItemDelegate(Delegate(self))
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setShowGrid(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(57)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.horizontalHeader().setFixedHeight(36)
        self.horizontalHeader().setMinimumSectionSize(20)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.horizontalHeader().setHighlightSections(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setStyleSheet(
            "QTableView{background:white;border:0;outline:0} QHeaderView{background:#F6F8FC;border:0} QHeaderView::section{border:0;border-top:1px solid #E7ECF4;border-bottom:1px solid #E7ECF4;background:#F6F8FC;padding-left:17px;color:#52657F;font-size:12px;font-weight:600}"
        )
        self.clicked.connect(self.pick)

    def pick(self, idx):
        if idx.isValid():
            self.open(self.model().rows[idx.row()], idx.column())

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.pick(self.currentIndex())
        else:
            super().keyPressEvent(e)

    def mouseMoveEvent(self, e):
        new = self.indexAt(e.position().toPoint()).row()
        if self.hover != new:
            self.hover = new
            self.viewport().update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        self.hover = -1
        self.viewport().update()
        super().leaveEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        w = self.viewport().width() - 30
        widths = [int(w * n) for n in (0.205, 0.18, 0.177, 0.18, 0.143)]
        for i, a in enumerate(widths + [w - sum(widths), 30]):
            self.setColumnWidth(i, a)


class Floating(QWidget):
    def __init__(self, main):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint)
        self.main = main
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("华筑 Skills · 悬浮窗")
        self.dragpos = None
        self.color = BLUE
        self.head = "正在检查"
        self.lines = []
        self.pinbtn = btn("", self.pin, "pin", "flat", "切换置顶")
        self.collapse = btn("", self.fold, "up", "flat", "折叠或展开")
        close = btn("", self.dismiss, "close", "flat", "隐藏悬浮窗")
        for i, b in enumerate([self.pinbtn, self.collapse, close]):
            b.setParent(self)
            b.setGeometry(166 + 28 * i, 5, 26, 32)
            b.setStyleSheet("padding:0;min-height:22px")
        self.setToolTip("拖动顶部移动 · 双击打开看板")
        self.apply(True)

    def apply(self, initial=False):
        cfg = self.main.cfg
        self.setWindowFlag(Qt.WindowStaysOnTopHint, cfg["top"])
        self.pinbtn.setIcon(icon("pin", BLUE if cfg["top"] else FAINT))
        self.collapse.setIcon(icon("down" if cfg["fold"] else "up"))
        self.setFixedSize(262, 44 if cfg["fold"] else 184)
        if initial:
            geo = QGuiApplication.primaryScreen().availableGeometry()
            x, y = cfg["pos"] or (geo.right() - 288, geo.top() + 65)
            if not QGuiApplication.screenAt(QPointF(x + 90, y + 20).toPoint()):
                x, y = geo.right() - 288, geo.top() + 65
            self.move(x, y)
        self.setVisible(cfg["float"] and (self.main.auto or not initial))
        self.update()

    def edit(self, key):
        self.main.cfg[key] = not self.main.cfg[key]
        self.main.save()
        self.apply()
        self.main.floatbtn.setText("隐藏小窗" if self.main.cfg["float"] else "显示小窗")

    def fold(self):
        self.edit("fold")

    def pin(self):
        self.edit("top")

    def dismiss(self):
        if self.main.cfg["float"]:
            self.edit("float")

    def closeEvent(self, e):
        self.dismiss()
        e.ignore()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and e.position().y() <= 44:
            self.dragpos = e.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, e):
        if self.dragpos is not None:
            self.move(e.globalPosition().toPoint() - self.dragpos)

    def mouseReleaseEvent(self, e):
        if self.dragpos is not None:
            self.dragpos = None
            self.main.cfg["pos"] = [self.x(), self.y()]
            self.main.save()
        elif e.position().y() > 44:
            self.main.reveal()

    def mouseDoubleClickEvent(self, e):
        self.main.reveal()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor("#C9D6EA"))
        p.setBrush(QColor("white"))
        p.drawRoundedRect(1, 1, 259, self.height() - 2, 12, 12)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.color))
        p.drawEllipse(15, 17, 10, 10)
        draw(p, 33, 6, 130, 32, "华筑 · " + self.head, self.color, 13, True)
        if self.height() < 60:
            return
        for i, (txt, num, c) in enumerate(self.lines):
            draw(p, 17, 46 + i * 25, 180, 22, txt, SUB, 13)
            draw(p, 214, 46 + i * 25, 42, 22, num, c, 14, True)
        p.fillRect(15, 147, 231, 1, QColor("#E4EBF4"))
        draw(p, 16, 152, 150, 24, getattr(self, "at", "等待首次核验"), SUB, 11)
        draw(p, 175, 152, 78, 24, "打开看板  ›", BLUE, 12, True)

    def sync(self, res, col, headline):
        self.head = headline
        self.color = col

        def num(i, ok):
            return str(sum((not r.extra and r.sides[i].mode in ok) for r in res.rows))

        self.lines = [
            ("运行端一致", "—" if res.error else num(1, {"ok"}), TEAL),
            (
                "运行端待核对",
                "—" if res.error else num(1, {"error", "behind", "altered", "samever", "unknown"}),
                RED if not res.error and any(
                    r.sides[1].mode in ("error", "altered", "samever") for r in res.rows
                ) else AMBER,
            ),
            (
                "开发端差异",
                "—"
                if res.error
                else num(0, {"ahead", "behind", "different", "samever", "error", "both"}),
                AMBER,
            ),
            ("待合并 PR", "—" if res.prerror else str(len(res.pulls.get("items", []))), VIOLET),
        ]
        self.at = ("缓存 " if res.error else "GitHub ") + when(res.main.get("checked"))
        self.update()


class Window(QMainWindow):
    def __init__(self, auto=True):
        super().__init__()
        self.setWindowTitle(APP)
        self.setWindowIcon(mark())
        self.cfg = defaults()
        self.engine = Engine()
        self.res = None
        self.quitting = False
        self.busy = False
        self.pending = False
        self.idx = 0
        self.last_remote = 0
        self.auto = auto
        self.state = load("events.json", {}) or {}
        self.hideHint = False
        self.net = False
        self.ready = False
        self.queued = False
        self.force = False
        self.setMinimumSize(1000, 610)
        area = self.screen().availableGeometry()
        self.resize(min(1320, area.width() - 35), min(875, area.height() - 40))
        canvas = QWidget()
        canvas.setObjectName("canvas")
        self.setCentralWidget(canvas)
        box = layout(canvas, True, 0, 0)
        top = frame("top")
        header = layout(top, False, (24, 14, 24, 14), 10)
        box.addWidget(top)
        logo = label()
        logo.setPixmap(mark().pixmap(35, 35))
        self.connection = label("正在核验…", 12, SUB)
        self.connection.setToolTip("上一次成功读取 GitHub 的时间")
        self.refreshbtn = btn(
            "刷新", lambda: self.refresh(True), "refresh", "primary", "重新联网并逐文件核验 (F5)"
        )
        self.floatbtn = btn("隐藏小窗" if self.cfg["float"] else "显示小窗", self.toggle, "float")
        self.nav = [
            btn(s, lambda i=i: self.page(i), None, "tab")
            for i, s in enumerate(["版本看板", "工作树", "任务历史"])
        ]
        for b in self.nav:
            b.setCheckable(True)
        self.nav[0].setChecked(True)
        put(
            header,
            logo,
            label("华筑 Skills", 20, INK, True),
            label("  /  ", 18, "#BAC6D6"),
            *self.nav,
            None,
            self.connection,
            6,
            self.floatbtn,
            btn("设置", self.settings, "settings"),
            self.refreshbtn,
        )
        self.pages = QStackedWidget()
        home = QWidget()
        self.pages.addWidget(home)
        box.addWidget(self.pages, 1)
        content = layout(home, True, (22, 16, 22, 10), 14)
        self.sources = [Source(i, lambda i=i: self.visit(i)) for i in range(3)]
        band = layout(g=14)
        content.addLayout(band)
        for src in self.sources:
            band.addWidget(src, 1)
        self.warning = label("", 12, AMBER)
        self.warning.setStyleSheet(
            "background:#FFF2DD;color:#925012;border-radius:7px;padding:8px 12px;font-size:12px;"
        )
        self.warning.setWordWrap(True)
        self.warning.hide()
        content.addWidget(self.warning)
        panel = frame()
        pl = layout(panel, True, (1, 1, 1, 1), 0)
        content.addWidget(panel, 1)
        toolbar = layout(None, False, (12, 11, 14, 11), 3)
        pl.addLayout(toolbar)
        self.tabs = []
        for i, txt in enumerate(["全部技能", "本机已有", "需关注", "待合并"]):
            b = btn(txt, lambda i=i: self.tab(i), None, "tab")
            b.setCheckable(True)
            self.tabs.append(b)
            toolbar.addWidget(b)
        self.tabs[0].setChecked(True)
        self.hide_unmanaged = QCheckBox("隐藏未受管")
        self.hide_unmanaged.setToolTip("只隐藏运行端标为「未受管」的行，后台核验和提醒不变。")
        self.filters = QComboBox()
        self.filters.addItems(
            [
                "所有状态",
                "三端文件一致",
                "版本或内容不同",
                "同版本内容不同",
                "运行端待更新",
                "缺少运行端",
                "仅本机",
                "仅 GitHub",
                "稀疏未选",
                UNMANAGED_LABEL,
                "共用目录或文件",
                "本机保留项",
                "嵌套扩展",
                "开发端未提交",
                "待核实",
            ]
        )
        self.filters.currentTextChanged.connect(self.status_changed)
        self.hide_unmanaged.toggled.connect(self.visibility_changed)
        self.search = QLineEdit()
        self.search.addAction(icon("search", FAINT), QLineEdit.LeadingPosition)
        self.search.setPlaceholderText("查找技能或版本")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(245)
        self.search.setMinimumWidth(160)
        self.search.textChanged.connect(self.display)
        self.allpr = btn("PR 列表", self.prview, "pr", "flat")
        self.allpr.setToolTip("查看全部开放 PR，包括未涉及技能的 PR")
        put(toolbar, None, self.allpr, 6, self.hide_unmanaged, 7, self.filters, 7, self.search)
        self.grid = Grid(self.detail)
        self.board = Board(self)
        for page in self.board.pages:self.pages.addWidget(page)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.grid)
        empty = QWidget()
        emp = layout(empty, True, 20, 8)
        self.none = label("正在读取本机技能…", 16, SUB, True)
        self.none.setAlignment(Qt.AlignCenter)
        self.clear = btn("清除筛选", self.reset)
        self.clear.hide()
        put(emp, None, self.none, put(layout(), None, self.clear, None), None)
        self.stack.addWidget(empty)
        self.stack.setCurrentIndex(1)
        pl.addWidget(self.stack, 1)
        self.summary = label("读取所选目录中的文件，所有操作均为只读。", 12, SUB)
        self.last = label("", 12, SUB)
        line = layout(None, False, (16, 9, 16, 10), 6)
        put(line, self.summary, None, self.last)
        pl.addLayout(line)
        self.footer = label("只读监控   ·   正在建立本机快照", 12, SUB)
        put(
            content,
            put(layout(), self.footer, None, label("按 F5 刷新     ·     点击技能查看差异", 12, SUB)),
        )
        self.minibar = Floating(self)
        if not auto:
            self.minibar.hide()
        self.tray = QSystemTrayIcon(mark(), self)
        self.tray.setToolTip(APP)
        menu = QMenu(self)
        self.menu = menu
        for name, f in [
            ("打开看板", self.reveal),
            ("刷新", lambda: self.refresh(True)),
            ("显示 / 隐藏悬浮窗", self.toggle),
            ("监控设置", self.settings),
        ]:
            menu.addAction(name, f)
        menu.addSeparator()
        menu.addAction("退出程序", self.quitapp)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.activated)
        self.tray.messageClicked.connect(self.reveal)
        self.timer = QTimer(self)
        self.timer.setInterval(10000)
        self.timer.timeout.connect(self.poll)
        QShortcut(QKeySequence("F5"), self, activated=lambda: self.refresh(True))
        QShortcut(QKeySequence("Ctrl+F"), self, activated=lambda:self.pages.currentWidget().search.setFocus() if self.pages.currentIndex() else self.search.setFocus())
        if auto:
            self.tray.show()
            self.timer.start()
            QTimer.singleShot(20, self.start)

    def page(self, i, key=None):
        self.pages.setCurrentIndex(i)
        for j, b in enumerate(self.nav):
            b.setChecked(j == i)
        if key and i == 1:
            self.board.pages[0].select(key)
        if key and i == 0:
            self.reset()
            self.search.setText(key)

    def start(self):
        if not all(self.cfg["roots"]):
            self.settings()
        else:
            self.refresh(True, True)

    def reveal(self):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def toggle(self):
        self.minibar.edit("float")

    def activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.reveal()

    def closeEvent(self, e):
        if not self.quitting and self.auto and QSystemTrayIcon.isSystemTrayAvailable():
            e.ignore()
            self.hide()
            if not self.hideHint:
                self.tray.showMessage(
                    "华筑 Skills 仍在监控",
                    "点击托盘图标打开看板，右键可退出程序。",
                    QSystemTrayIcon.Information,
                    2500,
                )
                self.hideHint = True
        else:
            e.accept()
            if self.auto:
                self.quitapp()

    def quitapp(self):
        self.quitting = True
        self.timer.stop()
        self.tray.hide()
        self.minibar.hide()
        QApplication.quit()

    def save(self):
        try:
            save("settings.json", self.cfg)
        except OSError:
            self.warn("设置未能保存，请检查本地应用数据目录权限。")

    def settings(self):
        d = Settings(self.cfg, self)
        if d.exec():
            changed = d.cfg["roots"] != self.cfg["roots"]
            self.cfg = d.cfg
            self.save()
            self.minibar.apply()
            self.floatbtn.setText("隐藏小窗" if self.cfg["float"] else "显示小窗")
            if changed:
                self.res = None
                self.grid.model().trees = {}
                self.board.res = None
                self.board.tasks = []
                self.board.history = []
                for page in self.board.pages:page.update_list()
                self.stack.setCurrentIndex(1)
                self.none.setText("正在读取新目录…")
            self.refresh(True)
        elif not self.res and not all(self.cfg["roots"]):
            self.none.setText("请在「设置」里选择开发端和运行端目录。")

    def poll(self):
        if not self.busy and all(self.cfg["roots"]):
            self.refresh(
                not self.net and time.monotonic() - self.last_remote >= self.cfg["minutes"] * 60
            )

    def refresh(self, remote, initial=False):
        if not all(self.cfg["roots"]):
            self.settings()
            return
        if remote:
            if self.net:
                self.pending = True
            else:
                self.fetch()
        if initial or not remote or not self.res:
            self.local(False)

    def fetch(self):
        self.net = True
        self.refreshbtn.setText("刷新中")
        self.refreshbtn.setEnabled(False)
        self.connection.setText("正在核对 GitHub…")
        self.board.pages[0].update_status()
        roots = list(self.cfg["roots"])

        def finish():
            self.net = False
            self.ready = True
            self.last_remote = time.monotonic()
            self.refreshbtn.setEnabled(True)
            self.refreshbtn.setText("刷新")
            self.local(True)
            if self.pending:
                self.pending = False
                self.fetch()

        def recv(m, err):
            if self.quitting:
                return
            if err:
                self.engine.error = err
                self.engine.prerror = "PR 暂未更新"
                finish()
                return
            # Local polls must see a complete main/PR pair, even when main has advanced.
            self.connection.setText("正在核对 PR…")
            parts = {}

            def receive(key, value, error):
                if self.quitting:
                    return
                parts[key] = value, error
                if len(parts) < 2:
                    return
                prs, prerror = parts["pr"]
                relations, _ = parts["relations"]
                self.engine.main = dict(m, relations=relations) if relations else m
                self.engine.error = ""
                if not prerror and prs and prs.get("ref") == m.get("sha"):
                    self.engine.pulls = prs
                    self.engine.prerror = ""
                else:
                    self.engine.prerror = prerror or "PR 结果与主干不匹配"
                finish()

            async_do(self, lambda: self.engine.get_pr(m), lambda v, e: receive("pr", v, e))
            async_do(
                self, lambda: self.engine.relations(m, roots), lambda v, e: receive("relations", v, e)
            )

        async_do(self, lambda: self.engine.get_main(roots), recv)

    def local(self, full):
        if self.quitting:
            return
        self.force |= full
        if self.busy:
            self.queued = True
            return
        self.busy = True
        full = self.force
        self.force = False
        snapshot = remote_snapshot(self.engine)
        roots = list(self.cfg["roots"])

        def done(result, error):
            self.busy = False
            if self.quitting:
                return
            if snapshot != remote_snapshot(self.engine):
                # The completed fetch already queued a scan of the new snapshot.
                self.queued = True
            elif error:
                self.warn("本次核查失败，保留上次结果。 " + error)
                self.connection.setText("核查失败")
            elif roots == self.cfg["roots"]:
                self.update_data(result, self.ready and not self.net and not self.queued)
            if self.queued:
                self.queued = False
                self.local(False)

        async_do(self, lambda: self.engine.run(roots, full, snapshot), done)

    def warn(self, txt):
        self.warning.setText(txt)
        self.warning.setVisible(bool(txt))

    def update_data(self, res, notify=False):
        self.res = res
        warn = []
        if res.shared:
            warn.append("两端有共用目录或文件，请检查设置。")
        if res.error:
            warn.append(
                (
                    "正在获取 GitHub 正式清单，先显示本机文件。"
                    if self.net and not res.main
                    else "GitHub 未核实 · "
                    + res.error
                    + (
                        "，对照仅参考缓存 " + when(res.main.get("checked"), "%m-%d %H:%M")
                        if res.main
                        else "。"
                    )
                )
            )
        elif res.prerror:
            warn.append("PR 信息未核实 · " + res.prerror)
        if res.main.get("errors"):
            warn.append("部分版本声明未取得，将在下次检查时重试。")
        # A stale origin/main describes Git's cache, not a skill difference.
        # Keep it in the source tooltip and evidence, outside the alarm path.
        if not res.error and any(s.pending for row in res.rows for s in row.sides):
            warn.append("部分本机文件来源待核实，见「核验依据」。")
        for j, r in enumerate(res.repos):
            if r.err:
                warn.append(("运行端" if j else "开发端") + "路径不可读 · " + r.err)
        self.warn("   ".join(warn))
        n = sum(r.attention for r in res.rows)
        bad = any(r.sides[1].mode in ("error", "samever", "altered") for r in res.rows)
        col = RED if bad or res.shared else AMBER if n or warn else TEAL
        if res.error:
            col = AMBER
        headline = (
            "未联网核实"
            if res.error
            else "共用文件"
            if res.shared
            else "路径异常"
            if any(r.err for r in res.repos)
            else f"{n} 项需关注"
            if n
            else "核验提示"
            if warn
            else "监控正常"
        )
        self.tray.setIcon(mark(col))
        self.tray.setToolTip(APP + " · " + headline)
        self.minibar.sync(res, col, headline)
        if not self.net:
            self.connection.setText(
                "●  离线参考"
                if res.error
                else "●  PR 待核实"
                if res.prerror
                else "●  已联网  " + when(res.main.get("checked"))
            )
        self.connection.setStyleSheet(
            "color:" + (AMBER if res.error or res.prerror else TEAL) + ";font-size:12px;font-weight:600"
        )
        for src in self.sources:
            src.sync(res)
        self.allpr.setText(
            "PR 列表" + ("  ·  " + str(len(res.pulls["items"])) if "items" in res.pulls else "")
        )
        self.display()
        self.footer.setText(
            f"只读监控   ·   本机每 10 秒检查   ·   GitHub 每 {self.cfg['minutes']} 分钟核验   ·   v{VERSION}"
        )
        self.last.setText("本机检查  " + when(res.checked))
        if self.auto or "--verify" in sys.argv:self.board.request()
        if notify:
            scope = fingerprint(self.cfg["roots"])
            state, ev = events(res, self.state.get(scope))
            if self.state.get(scope) != state:
                self.state[scope] = state
                try:
                    save("events.json", self.state)
                except OSError:
                    pass
            notes = list(dict.fromkeys(s for k, s in ev if self.cfg["notice"].get(k)))
            if notes:
                self.tray.showMessage(
                    f"华筑 Skills · {len(notes)} 条提醒",
                    "\n".join(notes[:4]) + ("…" if len(notes) > 4 else ""),
                    QSystemTrayIcon.Information,
                    6500,
                )

    def status_changed(self, status):
        if status == UNMANAGED_LABEL and self.hide_unmanaged.isChecked():
            self.hide_unmanaged.setChecked(False)
        else:
            self.display()

    def visibility_changed(self, hide):
        if hide and self.filters.currentText() == UNMANAGED_LABEL:
            self.filters.setCurrentIndex(0)
        else:
            self.display()

    def display(self, *a):
        if not self.res:
            return
        rows = list(self.res.rows)
        trees = self.grid.model().trees
        for key in sorted(trees.keys() - {r.key for r in rows}):
            rows.insert(
                0,
                Row(
                    key,
                    Side(mode="empty"),
                    [Side(mode="empty", reason="未检出"), Side(mode="empty", reason="未安装")],
                    [],
                ),
            )
        total=len(rows)
        if self.hide_unmanaged.isChecked():
            rows = [r for r in rows if r.sides[1].reason != UNMANAGED_LABEL]
        hidden = total - len(rows)

        def needs_attention(row):
            return row.attention or any(t.level == 4 or t.issues for t in trees.get(row.key, []))

        counts = [
            len(rows),
            sum(r.here or r.key in trees for r in rows),
            sum(needs_attention(r) for r in rows),
            sum(bool(r.prs) for r in rows),
        ]
        for b, title, count in zip(self.tabs, ["全部技能", "本机已有", "需关注", "待合并"], counts):
            b.setText(f"{title}  {count}")
        q = self.search.text().strip().casefold()
        f = self.filters.currentIndex()

        def accept(r):
            d, t = r.sides
            mode = (d.mode, t.mode)
            if (
                self.idx == 1
                and not (r.here or r.key in trees)
                or self.idx == 2
                and not needs_attention(r)
                or self.idx == 3
                and not r.prs
            ):
                return False
            if (
                q
                and q
                not in " ".join(
                    [r.title, r.key, d.ver, t.ver, r.remote.ver, d.reason, t.reason]
                    + [task.name+' '+task.branch+' '+task.versions.get(r.key,'') for task in trees.get(r.key,[])]
                    + [
                        p["title"] + " #" + str(p["num"]) + " " + p["versions"].get(r.key, "")
                        for p in r.prs
                    ]
                ).casefold()
            ):
                return False
            return (
                True,
                mode == ("ok", "ok"),
                any(m in ("ahead", "behind", "different", "both", "altered", "samever") for m in mode),
                "samever" in mode,
                t.mode == "behind",
                not t.present and not self.res.repos[1].err,
                r.here and not r.main and bool(self.res.main),
                not r.here and r.main and not any(rp.err for rp in self.res.repos),
                any(s.reason == "稀疏未选" for s in r.sides),
                t.reason == UNMANAGED_LABEL,
                r.shared,
                d.kept or t.kept,
                r.extra,
                bool(d.gitdiff),
                "unknown" in mode or d.pending or t.pending,
            )[f]

        view = [r for r in rows if accept(r)]
        scroll = self.grid.verticalScrollBar().value()
        self.grid.model().setrows(view, bool(self.res.error), bool(self.res.prerror))
        self.stack.setCurrentIndex(0 if view else 1)
        self.grid.verticalScrollBar().setValue(scroll)
        if not view:
            self.none.setText(
                "当前没有需关注的技能"
                if self.idx == 2 and not q and not f and not hidden
                else "没有符合条件的技能"
            )
            self.clear.show()
        extra = sum(r.extra for r in view)
        self.summary.setText(
            f"显示 {len(view) - extra} 个一级技能  ·  {extra} 个嵌套扩展     /     两端与"
            + ("缓存" if self.res.error else "正式版")
            + f"一致 {sum(all(s.mode == 'ok' for s in r.sides) for r in view if not r.extra)} 个一级技能"
            + (f"  ·  已隐藏 {hidden} 项未受管" if hidden else "")
        )

    def reset(self):
        self.hide_unmanaged.setChecked(False)
        self.search.clear()
        self.filters.setCurrentIndex(0)
        self.tab(0)

    def tab(self, i):
        self.idx = i
        for j, b in enumerate(self.tabs):
            b.setChecked(i == j)
        self.display()
        self.grid.scrollToTop()

    def visit(self, i):
        path = self.sources[i].location
        if path:
            openurl(path)
        else:
            self.settings()

    def detail(self, row, col):
        if self.grid.model().trees.get(row.key) and (col == 5 or row not in self.res.rows):
            self.page(1, row.key)
            return
        d = Detail(row, self.res, self)
        if col == 4 and row.prs:
            d.tab(2)
        if self.res.main and col == 1:
            d.pair.setCurrentIndex(0)
        if self.res.main and col == 3:
            d.pair.setCurrentIndex(1)
        d.exec()
        d.deleteLater()

    def prview(self):
        if self.res:
            pulls_dialog(self, self.res)
        else:
            openurl(project_url() + "/pulls")


def create():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP)
    app.setStyle("Fusion")
    app.setStyleSheet(CSS)
    app.setWindowIcon(mark())
    app.setQuitOnLastWindowClosed(False)
    return app


def verify(app):
    # Exercise the real window, refresh callbacks and data model without a tray or any deployment action.
    w = Window(False)
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    if not all(w.cfg["roots"]):
        save("verification.json", dict(error="请先在程序里选择两个目录。"))
        return
    started = time.monotonic()
    w.start()

    def check():
        if w.res and w.ready and not w.net and not w.busy and not w.board.running:
            r = w.res
            info = dict(
                version=VERSION,
                worktrees=len(w.board.tasks),
                tree_error=w.board.error,
                tree_audit=[
                    dict(
                        task=t.name,
                        state=t.state,
                        direct_pr=t.remote.get("pr", {}).get("num"),
                        included_in=[p["num"] for p in t.related if p["full"]],
                        partial_in=[p["num"] for p in t.related if not p["full"]],
                        own=t.own,
                        dirty=t.dirty,
                        issues=t.issues,
                        peers=[(p["level"], p["note"]) for p in t.comparisons],
                    )
                    for t in w.board.tasks
                ],
                main=r.main.get("sha"),
                error=r.error,
                prerror=r.prerror,
                checks=[
                    dict(number=p["num"], checks=p["checks"], conflict=p["conflict"])
                    for p in r.pulls.get("items", [])
                ],
                rows=w.grid.model().rowCount(),
                seconds=round(time.monotonic() - started, 1),
                repo_errors=[p.err for p in r.repos],
                shared=r.shared,
                history=[p.anchor for p in r.repos],
                audit={
                    x.key: [
                        dict(
                            mode=s.mode,
                            files=len(s.files),
                            pending=sorted(s.pending),
                            retained=len(s.retained),
                            errors=len(s.errors),
                        )
                        for s in x.sides
                    ]
                    for x in r.rows
                },
                files=[sum(len(row.sides[i].files) for row in r.rows) for i in range(2)],
                skills=[
                    (
                        x.key,
                        x.sides[0].ver,
                        x.remote.ver,
                        x.sides[1].ver,
                        x.sides[0].reason,
                        x.sides[1].reason,
                    )
                    for x in r.rows
                ],
            )
            if r.rows:
                d = Detail(r.rows[0], r, w)
                info["detail"] = d.stats.text()
                d.close()
            w.grab().save(str(HOME / "dashboard.png"))
            w.page(1)
            w.grab().save(str(HOME / "worktrees.png"))
            save("verification.json", info)
            w.quitapp()
        elif time.monotonic() - started > 150:
            save("verification.json", dict(error="核验超时"))
            w.quitapp()

    timer = QTimer()
    timer.timeout.connect(check)
    timer.start(200)
    app.exec()


def main():
    if "--register" in sys.argv:
        from worktrees import register

        try:
            return register(sys.argv[1:])
        except Exception as exc:
            save("register-error.json", dict(error=str(exc), at=time.time()))
            raise SystemExit(1)
    app = create()
    if "--verify" in sys.argv:
        verify(app)
        return
    name = "HuazhuSkillsBoard_" + fingerprint(str(HOME))[:20]
    socket = QLocalSocket()
    socket.connectToServer(name)
    if socket.waitForConnected(400):
        socket.disconnectFromServer()
        return
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    if not server.listen(name):
        return
    w = Window()
    if "--worktrees" in sys.argv:
        w.page(1)
    w.show()

    def activate():
        conn = server.nextPendingConnection()
        if conn:
            conn.close()
            conn.deleteLater()
        w.reveal()

    server.newConnection.connect(activate)
    app.exec()
    server.close()


if __name__ == "__main__":
    main()
