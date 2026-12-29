from test_board import (
    pair as pair,
    installation as installation,
    retired_workspace as retired_workspace,
    install,
    snapshot,
    cmd,
    commit,
    PLAN,
    ELECTRIC,
)
from PySide6.QtTest import QTest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QDialog
from dashboard import Detail, QApplication, Qt, Settings, Window, create
from engine import scan
from dialogs import prompt
import pytest


@pytest.fixture(scope="module")
def app():
    a = create()
    yield a


def visible(w):
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    QApplication.processEvents()


def wait_for(predicate, timeout=2400):
    """Run Qt's event loop, so queued worker callbacks can finish during tests."""
    loop = QEventLoop()
    timer = QTimer(loop)
    timer.timeout.connect(lambda: loop.quit() if predicate() else None)
    timer.start(15)
    QTimer.singleShot(timeout, loop, loop.quit)
    loop.exec()
    assert predicate(), "The expected UI state was not reached"


def test_ui(app, pair, monkeypatch):
    m = snapshot(pair[0])
    install(pair[1], body="green\n")
    pr = {
        "items": [
            dict(title="测试", versions={"demo": "2.0.0"}, num=99, checks="通过", conflict="无冲突")
        ]
    }
    result = scan(pair, m, pr)
    win = Window(False)
    visible(win)
    win.update_data(result)
    assert win.grid.model().rowCount() == 1
    win.search.setText("zzz")
    assert win.grid.model().rowCount() == 0
    win.clear.click()
    assert win.grid.model().rowCount() == 1
    win.filters.setCurrentIndex(3)
    assert win.grid.model().rowCount() == 1
    win.filters.setCurrentIndex(1)
    assert win.grid.model().rowCount() == 0
    win.reset()
    picked = []
    win.grid.open = lambda row, col: picked.append((row.title, col))
    QTest.mouseClick(
        win.grid.viewport(),
        Qt.LeftButton,
        Qt.NoModifier,
        win.grid.visualRect(win.grid.model().index(0, 1)).center(),
    )
    assert picked == [("demo", 1)]
    for b in win.tabs:
        b.click()
    assert win.grid.model().rowCount() == 1
    win.cfg["float"] = False
    win.minibar.setAttribute(Qt.WA_DontShowOnScreen)
    win.save = lambda: None
    win.toggle()
    assert win.minibar.isVisible()
    win.minibar.fold()
    assert win.minibar.height() == 44
    win.minibar.pin()
    assert not win.cfg["top"]
    win.minibar.dismiss()
    assert not win.minibar.isVisible()
    cfg = Settings(win.cfg, win)
    visible(cfg)
    cfg.paths[0].setText(str(pair[0]))
    cfg.paths[1].setText(str(pair[1]))
    cfg.checks["behind"].setChecked(False)
    cfg.apply()
    assert cfg.result() == QDialog.Accepted and not cfg.cfg["notice"]["behind"]
    # No GitHub text request is needed to exercise the pairwise unified diff.
    monkeypatch.setattr("engine.GitHub.__init__", lambda self: None)
    monkeypatch.setattr("engine.GitHub.blob", lambda self, h: b"red\n")
    d = Detail(result.rows[0], result, win)
    visible(d)
    d.pair.setCurrentIndex(2)
    wait_for(lambda: "+green" in d.preview.toPlainText(), timeout=2000)
    assert "-red" in d.preview.toPlainText() and "+green" in d.preview.toPlainText()
    assert "只读" in prompt(result.rows[0], result, 1)
    assert "运行端" in d.evidence.toPlainText()
    d.tab(2)
    assert d.stack.currentIndex() == 2
    d.close()
    win.close()


def test_unselected(app, pair):
    m = snapshot(pair[0])
    m["versions"]["missing"] = ["1.0.0", "SKILL.md"]
    m["files"]["missing/SKILL.md"] = m["files"]["demo/SKILL.md"]
    result = scan(pair, m, {})
    r = next(r for r in result.rows if r.key == "missing")
    d = Detail(r, result)
    visible(d)
    assert d.files.count() == 0 and "未参与" in d.stats.text()
    assert "不计为逐个文件删除" in d.preview.toPlainText()
    d.close()


def test_update_concurrent(app, pair, monkeypatch):
    win = Window(False)
    win.cfg["roots"] = [str(p) for p in pair]
    visible(win)
    m = snapshot(pair[0])
    calls = []

    def get_main(roots):
        calls.append(tuple(roots))
        return dict(m, title=f"Snapshot {len(calls)}")

    monkeypatch.setattr(win.engine, "get_main", get_main)
    monkeypatch.setattr(win.engine, "get_pr", lambda main: {"items": [], "ref": main["sha"]})
    monkeypatch.setattr(win.engine, "relations", lambda *x: {})
    monkeypatch.setattr("dashboard.save", lambda *args: None)
    win.refresh(True, True)
    win.refresh(True)
    wait_for(lambda: not win.busy and not win.net and win.ready)
    assert len(calls) == 2 and win.res.main["title"] == "Snapshot 2"
    assert win.res and not win.res.error and not win.res.prerror
    assert win.res.rows[0].sides[0].mode == "ok"
    assert not win.busy and win.refreshbtn.isEnabled()
    win.close()


def test_local_files_filters_and_details(app, installation, monkeypatch):
    roots, main, _, _ = installation
    monkeypatch.setattr("engine.GitHub.__init__", lambda self: None)
    monkeypatch.setattr("engine.GitHub.blob", lambda self, h: b'{"version":"1.1.0"}')
    win = Window(False)
    visible(win)
    cache = {}
    for full in (True, False):
        result = scan(roots, main, {}, cache, full)
        win.update_data(result)
        win.reset()
        win.tab(2)
        assert [r.key for r in win.grid.model().rows] == [ELECTRIC]
        win.reset()
        win.filters.setCurrentIndex(13)
        assert win.grid.model().rowCount() == 0
        win.filters.setCurrentIndex(11)
        assert {r.key for r in win.grid.model().rows} == {PLAN, ELECTRIC}
        for row in result.rows:
            detail = Detail(row, result, win)
            visible(detail)
            if row.key == PLAN:
                assert detail.files.count() == 0
                assert "host/local-fonts/gbcbig.shx" in detail.evidence.toPlainText()
            else:
                assert (
                    detail.files.count() == 1 and "runtime/version.json" in detail.files.item(0).text()
                )
                detail.pair.setCurrentIndex(3)
                assert detail.files.count() == 0
            detail.close()
    win.close()


def test_hide_unmanaged_filter(app, tmp_path):
    dev, run = tmp_path / "dev", tmp_path / "Skills" / "huazhu-website-skills"
    section = "architectural-section-automation"
    door = "architectural-door-window"
    for key in (section, door, "missing", "broken"):
        install(dev, key=key)
    install(run, key=door)  # Installed here, even though this name can be unmanaged.
    install(run, key="broken").joinpath("SKILL.md").write_bytes(b"")
    main = snapshot(dev)
    result = scan([dev, run], main, {})
    rows = {r.key: r for r in result.rows}
    assert rows[section].sides[1].reason == "未受管"
    assert rows["missing"].sides[1].reason == "未安装"
    assert rows["broken"].sides[1].mode == "error"

    win = Window(False)
    visible(win)
    win.update_data(result)

    def shown():
        return {r.key for r in win.grid.model().rows}

    assert not win.hide_unmanaged.isChecked() and shown() == set(rows)
    win.hide_unmanaged.click()
    assert shown() == {door, "missing", "broken"}
    assert "已隐藏 1 项未受管" in win.summary.text()
    assert win.tabs[0].text().endswith("  3")
    assert len(result.rows) == 4
    win.tab(2)
    assert shown() == {"broken"}
    win.tab(0)
    win.filters.setCurrentText("缺少运行端")
    assert shown() == {"missing"}
    win.update_data(scan([dev, run], main, {}, full=False))
    assert win.hide_unmanaged.isChecked() and shown() == {"missing"}
    win.filters.setCurrentText("未受管")
    assert not win.hide_unmanaged.isChecked() and shown() == {section}
    win.hide_unmanaged.click()
    assert win.filters.currentIndex() == 0 and shown() == {door, "missing", "broken"}
    win.search.setText("建筑")
    assert shown() == {door}
    win.search.setText("建筑剖面")
    assert not shown() and win.clear.isVisible()
    win.clear.click()
    assert not win.hide_unmanaged.isChecked() and shown() == set(rows)
    win.hide_unmanaged.click()
    win.update_data(scan([dev, tmp_path / "unavailable"], main, {}))
    assert shown() == set(rows)  # An unreadable runtime is not unmanaged.
    win.close()


def test_retired_workspace_details(app, retired_workspace):
    roots, main, _, published, middle = retired_workspace
    result = scan(roots, main, {})
    win = Window(False)
    visible(win)
    win.update_data(result)
    win.tab(2)  # Needs attention
    assert win.grid.model().rowCount() == 0
    win.reset()
    win.filters.setCurrentIndex(11)  # Retained files
    assert [r.key for r in win.grid.model().rows] == [ELECTRIC]
    d = Detail(result.rows[0], result, win)
    visible(d)
    for index in (1, 2):
        d.pair.setCurrentIndex(index)
        assert d.files.count() == 0
    evidence = d.evidence.toPlainText()
    assert "历史保留" in evidence and middle[:12] in evidence
    assert evidence.count("仅换行不同") == 3
    d.pair.setCurrentIndex(d.pairs.index((None, 2)))
    assert {d.files.item(i).data(Qt.UserRole) for i in range(d.files.count())} == set(published)
    wait_for(lambda: "原文件" in d.preview.toPlainText())
    d.close()
    win.close()


def test_stale_origin_is_evidence_not_an_alert(app, pair):
    from dashboard import TEAL
    result = scan(pair, snapshot(pair[0]), {})
    for repo in result.repos:
        repo.origin = "b" * 40
    win = Window(False)
    visible(win)
    win.update_data(result)
    assert not win.warning.isVisible() and win.minibar.color == TEAL
    for i in (0, 2):
        assert win.sources[i].note == "已装文件一致"
        assert "origin/main" in win.sources[i].toolTip()
    win.close()


def test_pending_vs_real_difference_in_every_view(app, retired_workspace):
    from dashboard import AMBER, RED, TEAL

    roots, main, root, published, _ = retired_workspace
    pending = main | {"sha": "f" * 40}
    result = scan(roots, pending, {})
    win = Window(False)
    visible(win)
    win.update_data(result)
    win.filters.setCurrentText("待核实")
    assert win.grid.model().rowCount() == 1
    assert win.sources[2].note == "1 项待核实"
    assert win.minibar.color == AMBER and win.minibar.lines[1][1:] == ("1", AMBER)
    assert "来源待核实" in win.warning.text()
    model = win.grid.model()
    assert "历史不足" in model.data(model.index(0, 3), Qt.ToolTipRole)
    win.filters.setCurrentIndex(3)
    assert model.rowCount() == 0
    d = Detail(result.rows[0], result, win)
    visible(d)
    d.pair.setCurrentIndex(d.pairs.index((0, 2)))
    assert "待核实 4" in d.stats.text() and d.files.count() == 0
    assert "来源待核实" in d.preview.toPlainText() and "完全一致" not in d.preview.toPlainText()
    assert all(k in d.evidence.toPlainText() for k in published)
    d.pair.setCurrentIndex(d.pairs.index((None, 2)))
    assert d.files.count() == len(published) and "待核实" not in d.stats.text()
    d.close()
    win.update_data(scan(roots, main, {}))
    assert win.minibar.color == TEAL and win.sources[2].note == "已装文件一致"
    (root / "app.py").write_bytes(b"actual change")
    win.update_data(scan(roots, pending, {}))
    assert win.minibar.color == RED and win.sources[2].note == "1 项异常"
    assert model.rowCount() == 1
    win.update_data(scan(roots, pending, {}, errors=("offline", "")))
    assert win.minibar.color == AMBER and model.rowCount() == 0
    assert win.minibar.lines[1][1] == "—"
    win.close()


def test_head_diff_uses_own_repo(app, pair, monkeypatch):
    def offline(*args):
        raise AssertionError("Local HEAD must never trigger a GitHub request")

    monkeypatch.setattr("engine.GitHub.blob", offline)
    main = snapshot(pair[0])
    for p, old in zip(pair, ["dev", "run"]):
        cmd(p, "init", "-b", "main")
        install(p, body=old + "\n")
        commit(p)
        install(p)
    result = scan(pair, main, {})
    row = result.rows[0]
    assert not row.attention and all(s.reason == "与 main 一致" for s in row.sides)
    d = Detail(row, result)
    visible(d)
    assert d.files.count() == 0 and "与本地 HEAD 快照有差异" in d.evidence.toPlainText()
    for idx, old in [(3, "dev"), (4, "run")]:
        d.pair.setCurrentIndex(idx)
        assert d.files.count() == 1
        wait_for(lambda: "-" + old in d.preview.toPlainText())
        assert "+red" in d.preview.toPlainText()
    d.pair.setCurrentIndex(1)
    assert d.files.count() == 0
    d.close()


def test_missing_entry_visible_in_detail(app, pair, monkeypatch):
    m = snapshot(pair[0])
    f = pair[1] / "skills/demo/SKILL.md"
    original = f.read_bytes()
    monkeypatch.setattr("engine.GitHub.__init__", lambda self: None)
    monkeypatch.setattr("engine.GitHub.blob", lambda self, h: original)
    f.unlink()
    r = scan(pair, m, {})
    d = Detail(r.rows[0], r)
    visible(d)
    assert d.files.count() == 1
    assert d.files.item(0).text().split() == ["删除", "SKILL.md"]
    wait_for(lambda: "-name: demo" in d.preview.toPlainText())
    d.close()
