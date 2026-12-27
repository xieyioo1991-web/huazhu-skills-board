import os, copy, time
from urllib.parse import quote
from PySide6.QtCore import Qt, QRunnable, QThreadPool, QObject, Signal, Slot, QUrl, QTimer
from PySide6.QtGui import QDesktopServices, QSyntaxHighlighter, QColor, QTextCharFormat
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QCheckBox,
    QLineEdit,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QSpinBox,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSplitter,
    QStackedWidget,
    QMessageBox,
    QAbstractItemView,
)
from style import (
    AMBER,
    BLUE,
    COLORS,
    INK,
    QFrame,
    QWidget,
    RED,
    SUB,
    TEAL,
    VIOLET,
    btn,
    frame,
    label,
    layout,
    put,
)
from local import Side, resolve
from upstream import project_url, project, identify
from engine import NOTICES, changes, diff_text
import shiboken6


def openurl(url):
    if not url or (isinstance(url, str) and not url.startswith("https://github.com/")):
        QMessageBox.information(None, "GitHub", "请先选择华筑 Git 仓库并刷新。")
        return
    if not QDesktopServices.openUrl(QUrl(url) if isinstance(url, str) else QUrl.fromLocalFile(str(url))):
        QMessageBox.warning(None, "打开失败", "无法打开该位置。")


def when(stamp, fmt="%H:%M:%S"):
    return time.strftime(fmt, time.localtime(stamp)) if stamp else "尚未检查"


def pr_title(p):
    return f"#{p['num']}   {p['checks']}  ·  {p['conflict']}" + ("  ·  草稿" if p.get("draft") else "")


class Receiver(QObject):
    done = Signal(object, object)

    def __init__(self, owner, callback):
        super().__init__()
        self.owner = owner
        self.callback = callback
        self.done.connect(self.accept, Qt.QueuedConnection)

    @Slot(object, object)
    def accept(self, value, error):
        if shiboken6.isValid(self.owner):
            self.callback(value, error)
        keep.discard(self)
        self.deleteLater()


class Background(QRunnable):
    def __init__(self, fn, target):
        super().__init__()
        self.fn = fn
        self.target = target

    def run(self):
        try:
            value = self.fn()
            error = None
        except Exception as e:
            value = None
            error = str(e)[:250] or type(e).__name__
        if shiboken6.isValid(self.target):
            try:
                self.target.done.emit(value, error)
            except RuntimeError:
                pass


keep = set()


def async_do(owner, work, callback):
    r = Receiver(owner, callback)
    keep.add(r)
    QThreadPool.globalInstance().start(Background(work, r))


class Settings(QDialog):
    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = copy.deepcopy(cfg)
        self.setWindowTitle("设置 · 华筑 Skills")
        self.setMinimumWidth(605)
        box = layout(self, True, 20, 12)
        put(
            box,
            label("监控设置", 21, INK, True),
            label("可以选择仓库、skills 文件夹或其上级目录。只读取这台电脑。", 12, SUB),
        )
        pane = frame()
        ls = layout(pane, True, 15, 8)
        box.addWidget(pane)
        self.paths = []
        for i, title in enumerate(("开发端", "运行端")):
            e = QLineEdit(cfg["roots"][i])
            e.setPlaceholderText("粘贴目录路径")
            self.paths.append(e)
            dest = put(
                layout(), label(title, 13, INK, True), e, btn("选择", lambda e=e: self.pick(e), "folder")
            )
            ls.addLayout(dest)
        put(
            ls,
            put(
                layout(),
                label("GitHub", 13, INK, True),
                label((project() or "华筑 Skills") + "   ·   main", 13, BLUE),
                None,
                btn(
                    "访问",
                    lambda: openurl(project_url() if identify([e.text() for e in self.paths]) else ""),
                    "external",
                    "flat",
                ),
            ),
        )
        self.report = label("", 12, SUB)
        self.report.setWordWrap(True)
        self.report.setMinimumHeight(19)
        ls.addWidget(self.report)
        for e in self.paths:
            e.editingFinished.connect(self.verify)
        self.verify()
        row = layout()
        self.freq = QSpinBox()
        self.freq.setRange(1, 120)
        self.freq.setValue(cfg["minutes"])
        self.freq.setSuffix(" 分钟")
        self.mini = QCheckBox("显示悬浮窗")
        self.mini.setChecked(cfg["float"])
        self.top = QCheckBox("悬浮窗置顶")
        self.top.setChecked(cfg["top"])
        put(row, label("GitHub 每隔"), self.freq, label("核验"), None, self.mini, 10, self.top)
        box.addLayout(row)
        pane = frame()
        ls = layout(pane, True, 15, 8)
        box.addWidget(pane)
        put(
            ls,
            label("桌面通知", 15, INK, True),
            label("相同事件不重复提醒。Windows 的通知设置也会影响显示。", 12, SUB),
        )
        grid = QGridLayout()
        grid.setVerticalSpacing(6)
        ls.addLayout(grid)
        self.checks = {}
        for j, (k, (txt, _)) in enumerate(NOTICES.items()):
            ck = QCheckBox(txt)
            ck.setChecked(cfg["notice"][k])
            grid.addWidget(ck, j // 2, j % 2)
            self.checks[k] = ck
        put(
            box,
            label("本机约每 10 秒检查一次。私有仓库需要 gh 登录或 GH_TOKEN 读取权限。", 12, SUB),
            put(
                layout(),
                btn(
                    "复制登录命令",
                    lambda: QApplication.clipboard().setText("gh auth login --hostname github.com"),
                    "copy",
                    "flat",
                ),
                None,
                btn("取消", self.reject),
                btn("保存并刷新", self.apply, None, "primary"),
            ),
        )

    def pick(self, e):
        val = QFileDialog.getExistingDirectory(self, "选择目录", e.text())
        if val:
            e.setText(os.path.normpath(val))
            self.verify()

    def verify(self):
        try:
            d, r = [resolve(e.text(), i) for i, e in enumerate(self.paths)]
            self.report.setText(
                "开发端和运行端共用目录，请核实路径。"
                if d == r
                else "实际开发目录   " + str(d) + "\n实际运行目录   " + str(r)
            )
            return True
        except (OSError, RuntimeError, ValueError) as e:
            self.report.setText(str(e))
            return False

    def apply(self):
        if not self.verify():
            return
        self.cfg.update(
            roots=[e.text().strip().strip('"') for e in self.paths],
            minutes=self.freq.value(),
            top=self.top.isChecked(),
            float=self.mini.isChecked(),
            notice={k: c.isChecked() for k, c in self.checks.items()},
        )
        self.accept()


class DiffColors(QSyntaxHighlighter):
    def highlightBlock(self, s):
        if not s:
            return
        palette = {"@": ("#355EC0", "#EDF2FF"), "+": ("#066951", "#E0F7EA"), "-": ("#B83242", "#FDEBEE")}
        if s[0] in palette:
            fg, bg = palette[s[0]]
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(fg))
            fmt.setBackground(QColor(bg))
            self.setFormat(0, len(s.encode("utf-16-le")) // 2, fmt)


def editor():
    box = QPlainTextEdit()
    box.setReadOnly(True)
    box.setLineWrapMode(QPlainTextEdit.NoWrap)
    box.setStyleSheet("font-family:Consolas,'Microsoft YaHei UI';font-size:13px;padding:10px")
    return box


def pr_panel(ps, stamp="", only=None):
    w = QWidget()
    box = layout(w, True, 0, 8)
    put(box, label("待合并变更只供查看，不参与运行端更新判断。  " + stamp, 12, SUB))
    from PySide6.QtWidgets import QScrollArea

    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    container = QWidget()
    cl = layout(container, True, 0, 10)
    area.setWidget(container)
    box.addWidget(area, 1)
    from versions import label as title

    for p in ps:
        card = frame()
        stack = layout(card, True, 16)
        text = label(p["title"], 15, INK, True)
        text.setWordWrap(True)
        line = put(
            layout(),
            label(
                pr_title(p),
                14,
                RED if p["conflict"] == "有冲突" or p["checks"] == "失败" else BLUE,
                True,
            ),
            None,
            btn("打开 PR", lambda p=p: openurl(project_url() + "/pull/" + str(p["num"])), "external"),
        )
        put(stack, line, text)
        values = "   ·   ".join(
            title(k) + "    " + v for k, v in p["versions"].items() if only is None or k == only
        )
        subt = label(values or "不涉及已识别的技能", 13, SUB)
        subt.setWordWrap(True)
        stack.addWidget(subt)
        cl.addWidget(card)
    if not ps:
        cl.addWidget(label("当前没有可显示的 PR。", 14, SUB))
    cl.addStretch()
    return w


def pulls_dialog(parent, res):
    d = QDialog(parent)
    d.setWindowTitle("待合并 PR")
    d.resize(700, 430)
    box = layout(d, True, 20, 14)
    put(
        box,
        label("GitHub  /  待合并 PR", 19, INK, True),
        pr_panel(res.pulls.get("items", []), res.prerror or when(res.pulls.get("checked"))),
        put(
            layout(),
            None,
            btn("GitHub 全部 PR", lambda: openurl(project_url() + "/pulls"), "external"),
            btn("关闭", d.accept),
        ),
    )
    d.exec()


def prompt(row, res, mode):
    d, t = row.sides
    step = [
        "请对照开发端与 GitHub main，先确认未提交修改、分支关系、本机独有和已合并历史，再给出保留本地改动的接续开发方案。",
        "请核对正式运行端与 GitHub 已合并 main，识别落后版本、额外改动、机器配置、环境和在跑的工程。列出只从正式 main 安全更新的步骤及回滚方案。",
        "请核查技能的版本声明、发布清单与实际文件，按路径列出差异和原因，区分已合入的历史内容和本地独有修改。",
    ][mode]
    return (
        f"检查华筑技能 skills/{row.key}。\n开发目录 {res.repos[0].root}，版本 {d.ver}（{d.reason}）。\n"
        f"正式基准 {project_url() or '华筑 Skills'}/tree/main，快照 {res.main.get('sha', '未取得')}，版本 {row.remote.ver}。请重新核实实时 main。\n"
        f"运行目录 {res.repos[1].root}，版本 {t.ver}（{t.reason}）。\n"
        + step
        + "\n本轮只读核查并提供方案，不改文件、不提交或推送。开发和运行独立，禁止从开发目录覆盖运行端。保留机器配置和虚拟环境。任何发布都需走 PR，合并前单独确认。"
    )


class Detail(QDialog):
    def __init__(self, row, res, parent=None):
        super().__init__(parent)
        self.row = row
        self.res = res
        self.serial = 0
        self.setWindowTitle(row.title + " · 技能详情")
        self.resize(
            min(1110, self.screen().availableGeometry().width() - 60),
            min(750, self.screen().availableGeometry().height() - 75),
        )
        box = layout(self, True, 18, 12)
        d, t = row.sides
        gh = row.remote
        self.src = [gh, d, t]
        top = put(layout(), label(row.title, 21, INK, True), label(row.key, 12, SUB), None)
        if row.shared:
            top.addWidget(label("共用实际文件", 13, RED, True))
        if res.error:
            top.addWidget(label("离线 · 待核实", 13, AMBER))
        box.addLayout(top)
        strip = layout()
        for i, (name, src, col) in enumerate(
            [("开发端", d, BLUE), ("GitHub  ·  main", gh, VIOLET), ("运行端", t, TEAL)]
        ):
            card = frame()
            stack = layout(card, True, (14, 10, 14, 10), 3)
            where = src.path or (
                (project_url() + "/tree/" + res.main.get("sha", "main") + "/skills/" + quote(row.key))
                if i == 1 and row.main
                else ""
            )
            action = btn(
                "",
                lambda w=where: openurl(w),
                "external" if i == 1 else "folder",
                "flat",
                "打开所在位置",
            )
            action.setFixedWidth(30)
            action.setEnabled(bool(where))
            info = src.reason if i != 1 else ("正式基准" if row.main else "未收录")
            put(
                stack,
                put(layout(), label(name, 13, col, True), None, action),
                label(src.ver, 16, INK, True),
                label(info + "   ·   " + str(len(src.files)) + " 个文件", 12, COLORS.get(src.mode, SUB)),
            )
            strip.addWidget(card, 1)
        box.addLayout(strip)
        tabs = layout()
        self.stack = QStackedWidget()
        self.tabbtn = []
        for j, name in enumerate(("文件差异", "核验依据", "待合并 PR  " + str(len(row.prs)))):
            b = btn(name, lambda j=j: self.tab(j), None, "tab")
            b.setCheckable(True)
            tabs.addWidget(b)
            self.tabbtn.append(b)
        put(tabs, None, label("快照  " + when(res.main.get("checked"), "%m-%d %H:%M"), 12, SUB))
        box.addLayout(tabs)
        box.addWidget(self.stack, 1)
        w = QWidget()
        self.stack.addWidget(w)
        ls = layout(w, True)
        self.pair = QComboBox()
        self.pair.addItems(["GitHub main → 开发端", "GitHub main → 运行端", "开发端 → 运行端"])
        self.pairs = [(0, 1), (0, 2), (1, 2)]
        for idx, name in enumerate(("开发端", "运行端"), 1):
            if self.src[idx].gitdiff is not None:
                self.pairs.append((None, idx))
                self.pair.addItem(f"{name} HEAD → {name}文件")
        self.pair.setCurrentIndex(
            2 if not res.main else 1 if t.present and (not d.present or t.mode != "ok") else 0
        )
        self.stats = label("", 12, SUB)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("按路径筛选")
        self.filter.setClearButtonEnabled(True)
        self.filter.setMaximumWidth(215)
        put(ls, put(layout(), self.pair, self.stats, None, self.filter))
        self.files = QListWidget()
        self.files.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.preview = editor()
        self.hl = DiffColors(self.preview.document())
        split = QSplitter()
        split.addWidget(self.files)
        split.addWidget(self.preview)
        split.setSizes([320, 710])
        ls.addWidget(split, 1)
        self.evidence = editor()
        self.evidence.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        lines = [
            "核对范围    文件内容按 Git blob 逐个比较。嵌套扩展独立计数。",
            "GitHub main    " + res.main.get("sha", "无法核实"),
            res.error,
            "版本来源    " + gh.source,
            "",
        ]
        for i, s in enumerate(row.sides):
            repo = res.repos[i]
            lines += [
                ("开发端" if i == 0 else "运行端") + "    " + s.reason,
                repo.summary(),
                "实际技能路径    " + str(s.path or "—"),
                "版本来源    " + (s.source or "—"),
            ]
            if s.gitdiff:
                name = "运行端" if i else "开发端"
                lines += [
                    f"与本地 HEAD 快照有差异，共 {s.gitdiff} 个文件。"
                    f"在「文件差异」中选择「{name} HEAD → {name}文件」可查看明细。",
                ]
                if s.mode == "ok":
                    reference = "上次核实的 main 缓存" if res.error else " main "
                    lines += [f"磁盘上的正式文件与{reference}一致。HEAD 指本地 Git 当前检出的提交。"]
            else:
                lines += ["与本地 HEAD 快照一致" if s.gitdiff == 0 else "本地 HEAD 快照未核实"]
            if s.historical:
                lines += ["内容与历史提交一致    " + s.historical]
            if s.comparison:
                lines += ["与共同基线比较    " + s.comparison]
            if repo.origin and res.main and repo.origin != res.main["sha"]:
                lines += ["origin/main 的本机记录与线上快照不一致。"]
            if repo.anchor and repo.anchor != res.main.get("sha"):
                lines += ["历史核查起点    " + repo.anchor + "（已核实的 main 第一父链）"]
            if s.pending:
                lines += [s.pending_reason]
            for note, items in [
                ("无法核验", s.errors),
                ("来源待核实，未计入正式文件差异", sorted(s.pending)),
                (
                    "历史保留（仍核对本地 HEAD）",
                    [
                        k + "    " + s.retained_sources.get(k, "与本地 HEAD 一致")
                        for k in sorted(s.retained)
                    ],
                ),
                ("本机保留", [k for k in s.kept if k not in s.retained]),
                ("排除项（目录不展开）", s.excluded),
            ]:
                if items:
                    lines += [f"{note}   {len(items)} 项"] + ["  " + k for k in items]
            lines += [""]
        self.evidence.setPlainText("\n".join(lines))
        self.stack.addWidget(self.evidence)
        self.stack.addWidget(pr_panel(row.prs, res.prerror, row.key))
        self.kind = QComboBox()
        self.kind.addItems(["开发端接续方案", "运行端更新方案", "三端差异核查"])
        self.kind.setCurrentIndex(2)
        self.copybtn = btn("复制给 Codex", self.copy, "copy")
        put(box, put(layout(), self.kind, self.copybtn, None, btn("关闭", self.accept, None, "primary")))
        self.files.currentItemChanged.connect(self.select)
        self.pair.currentIndexChanged.connect(self.rebuild)
        self.filter.textChanged.connect(self.rebuild)
        self.tab(0)
        self.rebuild()

    def tab(self, n):
        self.stack.setCurrentIndex(n)
        for i, b in enumerate(self.tabbtn):
            b.setChecked(i == n)

    def copy(self):
        QApplication.clipboard().setText(prompt(self.row, self.res, self.kind.currentIndex()))
        self.copybtn.setText("已复制")
        QTimer.singleShot(1400, self, lambda: self.copybtn.setText("复制给 Codex"))

    def rebuild(self, *unused):
        self.serial += 1
        self.files.clear()
        a, b = self.pairs[self.pair.currentIndex()]
        self.repo = self.res.repos[b - 1]
        self.right = self.src[b]
        if a is None:
            self.left = Side(mode="head", files=self.right.headfiles)
            self.right = copy.copy(self.right)
            self.right.files = self.right.worktree_files
        else:
            self.left = self.src[a]
        if (
            (a == 0 and not self.res.main)
            or self.left.errors
            or self.right.errors
            or any(idx and self.res.repos[idx - 1].err for idx in (a, b))
        ):
            self.stats.setText("数据不完整")
            self.preview.setPlainText("请先核查读取错误，详见「核验依据」。")
            return
        missing = [
            ("开发端" if idx == 1 else "运行端") + " · " + self.src[idx].reason
            for idx in (a, b)
            if idx and not self.src[idx].present
        ]
        if missing:
            self.stats.setText("未参与逐文件对照")
            msg = "\n".join(missing) + "\n\n缺少整套本机副本，不计为逐个文件删除。"
            if self.row.main:
                msg += f"\nGitHub 正式版共 {len(self.row.remote.files)} 个文件。"
            self.preview.setPlainText(msg)
            return
        diff = changes(self.left.files, self.right.files)
        pending = 0 if a is None else len(self.left.pending.keys() | self.right.pending.keys())
        values = list(diff.values())
        self.stats.setText("   ".join(f"{s} {values.count(s)}" for s in ("新增", "删除", "修改"))
                           + (f"   待核实 {pending}" if pending else ""))
        for k, change in sorted(diff.items(), key=lambda kv: (kv[0] != "SKILL.md", kv[0])):
            if self.filter.text().strip().lower() not in k.lower():
                continue
            item = QListWidgetItem(change + "    " + k)
            item.setToolTip(k)
            item.setData(Qt.UserRole, k)
            item.setForeground(QColor({"新增": TEAL, "删除": RED, "修改": BLUE}[change]))
            self.files.addItem(item)
        if not self.files.count():
            msg = (
                "该筛选条件下没有文件。"
                if diff
                else (
                    "两边均无该技能文件。"
                    if not self.left.files
                    else f"已核对 {len(self.left.files)} 个文件，内容完全一致。"
                )
            )
            if not diff and pending:
                msg = (f"已对照的 {len(self.left.files)} 个正式文件一致。"
                       f"另有 {pending} 个本机文件的来源待核实，详见「核验依据」。")
            if a == 0 and self.res.error:
                msg = "尚未联网核实，以下对比使用上次缓存。\n\n" + msg
            if self.left.kept or self.right.kept:
                msg += "\n\n本机保留文件见「核验依据」。"
            self.preview.setPlainText(msg)
        else:
            self.files.setCurrentRow(0)

    def select(self, item, prev):
        if not item:
            return
        self.serial += 1
        id = self.serial
        a, b = self.left, self.right
        k = item.data(Qt.UserRole)
        repo = self.repo
        self.preview.setPlainText("正在读取文件…")

        def done(value, err):
            if id == self.serial:
                self.preview.setPlainText(err or value)

        async_do(self, lambda: diff_text(a, b, k, repo), done)
