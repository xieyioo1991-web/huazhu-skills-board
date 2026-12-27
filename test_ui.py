from test_board import pair as pair, install, snapshot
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
    monkeypatch.setattr(win.engine, "get_pr", lambda main: {"items": []})
    monkeypatch.setattr(win.engine, "relations", lambda *x: {})
    monkeypatch.setattr("dashboard.save", lambda *args: None)
    win.refresh(True, True)
    win.refresh(True)
    wait_for(lambda: not win.busy and not win.net and win.ready)
    assert len(calls) == 2 and win.res.main["title"] == "Snapshot 2"
    assert win.res and not win.res.error and win.res.rows[0].sides[0].mode == "ok"
    assert not win.busy and win.refreshbtn.isEnabled()
    win.close()
