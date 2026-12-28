"""Exercise temporary Git repositories and real Qt views. No user data or network."""

import pytest
from PySide6.QtCore import QThreadPool

import upstream
import worktrees as wt
from dashboard import Window
from engine import changes, scan
from test_board import cmd, commit, install, snapshot
from test_board import pair as pair
from test_ui import app as app
from test_ui import visible
from tree_conflicts import Monitor, risk
from workspace_ui import TaskDialog


@pytest.fixture
def setup(pair, tmp_path, monkeypatch):
    dev, run = pair
    monkeypatch.setattr(wt, "HOME", tmp_path / "profile")
    monkeypatch.setattr(upstream, "HOME", tmp_path / "profile")
    cmd(dev, "init", "-b", "main")
    cmd(dev, "config", "core.autocrlf", "false")
    base = commit(dev)

    def tree(branch):
        path = tmp_path / branch
        cmd(dev, "worktree", "add", "-b", branch, str(path), base)
        return path

    result = scan(pair, snapshot(dev, base), dict(items=[], ref=base, branches={"main": base}))
    return result, tree, dev, base


def touch(tree, text):
    f = tree / "skills/demo/app.py"
    f.write_bytes(text.encode())
    return f


def test_status_uncommitted_changes_and_read_only(setup):
    res, tree, dev, base = setup
    a = tree("feature")
    touch(a, "first\n")
    tasks, _ = wt.scan_tasks(res)
    t = tasks[0]
    assert t.base == base and t.birth and not t.commits
    assert t.state == "有未提交修改" and not t.remote["merged"]
    head = commit(a)
    f = touch(a, "staged\n")
    cmd(a, "add", "skills")
    touch(a, "again\n")
    (f.parent / "新功能.py").write_bytes(b"new\n")
    index = wt.Path(cmd(a, "rev-parse", "--path-format=absolute", "--git-path", "index"))
    before = index.read_bytes()
    refs = cmd(dev, "show-ref")
    t = wt.scan_tasks(res)[0][0]
    assert t.head == head and t.own == 1 and t.dirty == 2
    assert len(t.staged) == len(t.unstaged) == len(t.new) == 1
    assert t.commits[0]["pushed"] == "未推送"
    assert t.commits[0]["run"] == "运行内容不同"
    assert "+again" in wt.text_diff(t, "skills/demo/app.py", t.index, t.disk)
    assert "-first" in wt.text_diff(t, "skills/demo/app.py", t.tracked, t.index)
    for kind in ["base", "github", "dev", "head"]:
        assert len(changes(*wt.diff_sources(t, kind, res))) == 2
    assert cmd(dev, "show-ref") == refs and index.read_bytes() == before


def test_imported_vs_local_and_conflict_debounce(setup):
    res, tree, dev, base = setup
    a, b = tree("first"), tree("second")
    touch(a, "one\n")
    first = commit(a)
    cmd(b, "merge", "--ff-only", first)
    touch(b, "second\n")
    commit(b)
    monitor = Monitor()
    tasks, _ = wt.scan_tasks(res)
    t = next(t for t in tasks if t.branch == "second")
    assert [c["kind"] for c in t.commits] == ["本树提交", "引入"]
    monitor.check(tasks, res, now=1)
    assert not t.level
    touch(a, "different\n")
    tasks, _ = wt.scan_tasks(res)
    monitor.check(tasks, res, now=10)
    assert tasks[0].comparisons[0]["note"] and not tasks[0].level
    monitor.check(tasks, res, now=71)
    assert all(t.level == 4 for t in tasks)
    assert changes(*wt.diff_sources(tasks[0], "peer", res, tasks[1])) == {"skills/demo/app.py": "修改"}
    touch(a, "second\n")
    tasks, _ = wt.scan_tasks(res)
    monitor.check(tasks, res, force=True, now=72)
    assert not tasks[0].level
    assert cmd(dev, "rev-parse", "main") == base and not cmd(dev, "status", "--porcelain")


def test_merge_and_function():
    f = b"def foo():\n    a = 1\n    b = 2\n    return a+b\n"
    a, b = f.replace(b"1", b"3"), f.replace(b"a+b", b"a-b")
    assert risk("x.py", f, a, b) == (2, "foo")
    assert risk("x.py", f, a, f.replace(b"1", b"4"))[0] == 3
    from tree_conflicts import simulate

    assert not simulate({"x": f}, {"x": a}, {"x": b})
    assert simulate({"x": f}, {}, {"x": b}) == {"x"}


def test_register_archival_and_no_false_positive(setup, monkeypatch):
    res, tree, dev, base = setup
    a = tree("task")
    wt.register(
        [
            "--register",
            str(a),
            "--title",
            "楼板",
            "--goal",
            "补齐配筋",
            "--base",
            base,
            "--skill",
            "demo",
        ]
    )
    tasks, h = wt.scan_tasks(res)
    assert not h and tasks[0].name == "楼板"
    assert tasks[0].scope == ["demo"]
    wt.annotate(dev, tasks[0], {"alias": "板筋", "star": True})
    wt.register(["--register", str(a), "--pr", "44"])
    assert wt.scan_tasks(res)[0][0].name == "板筋"
    with pytest.raises(ValueError):
        wt.register(["--register", str(dev), "--title", "禁止主工作区"])
    monkeypatch.setattr(res.repos[0], "err", "暂时无法读取")
    with pytest.raises(ValueError):
        wt.scan_tasks(res)
    monkeypatch.setattr(res.repos[0], "err", "")
    assert not wt.scan_tasks(res)[1]
    cmd(dev, "worktree", "remove", str(a))
    tasks, h = wt.scan_tasks(res)
    assert not tasks and h[0].meta["pr"] == 44 and "待核实" in h[0].state
    assert h[0].name == "板筋" and not h[0].disk
    assert len(wt.scan_tasks(res)[1]) == 1


def test_pr_status_and_unreachable_main(setup):
    res, tree, dev, base = setup
    a = tree("topic")
    touch(a, "task\n")
    h = commit(a)
    res.pulls.update(items=[dict(num=12, sha=h, state="open", conflict="有冲突", branch="topic")])
    t = wt.scan_tasks(res)[0][0]
    assert t.state == "PR 需处理" and t.commits[0]["prnum"] == 12
    assert t.commits[0]["pushed"] == "已推送" and not t.remote["merged"]
    res.prerror = "断网"
    t = wt.scan_tasks(res)[0][0]
    assert not t.remote.get("pr") and t.remote["pushed"] == "待核实"
    res.prerror = ""
    touch(dev, "task\n")
    cmd(dev, "commit", "-a", "-m", "squash")
    merged = cmd(dev, "rev-parse", "HEAD")
    res.main = snapshot(dev, merged)
    res.pulls.update(
        ref=merged,
        items=[],
        closed=[dict(num=12, sha=h, state="closed", merged="now", merge_sha=merged, branch="topic")],
    )
    t = wt.scan_tasks(res)[0][0]
    assert t.remote["merged"] and t.commits[0]["main"] == "PR 已合入"
    touch(a, "more\n")
    assert wt.scan_tasks(res)[0][0].state == "合并后有修改"


def test_gui(app, setup):
    res, tree, dev, base = setup
    a = tree("test")
    install(a, key="only-in-tree")
    touch(a, "snapshot\n")
    commit(a)
    touch(a, "pending\n")
    tasks, h = wt.scan_tasks(res)
    w = Window(False)
    visible(w)
    w.update_data(res)
    w.board.apply(res, tasks, h)
    assert w.grid.model().rowCount() == 2
    w.detail(next(r for r in w.grid.model().rows if r.key == "only-in-tree"), 5)
    assert w.pages.currentIndex() == 1
    assert w.board.pages[0].table.topLevelItemCount() == 1
    d = TaskDialog(w.board, tasks[0])
    visible(d)
    d.tab(1)
    assert d.log.count() == 1
    d.tab(2)
    assert d.pending_view.list.count() == 1
    d.tab(3)
    assert d.mode.count() == 5
    d.mode.setCurrentIndex(4)
    assert d.compare_view.list.count() == 1
    d.tab(4)
    d.go_skill()
    assert w.pages.currentIndex() == 0
    QThreadPool.globalInstance().waitForDone(3000)
    app.processEvents()
    w.quitapp()
