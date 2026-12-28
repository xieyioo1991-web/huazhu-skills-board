"""Exercise temporary Git repositories and real Qt views. No user data or network."""

import json
import subprocess
import sys

import pytest
from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtTest import QTest

import upstream
import worktrees as wt
from dashboard import Window
from engine import changes, scan
from test_board import cmd, commit, install, snapshot
from test_board import pair as pair
from test_ui import app as app
from test_ui import visible, wait_for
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


def advance(res, dev):
    h = cmd(dev, "rev-parse", "main")
    res.main = snapshot(dev, h)
    res.pulls.update(ref=h, branches={"main": h})


def test_history_after_main_sync_via_command_line(app, setup, monkeypatch):
    res, tree, dev, base = setup
    a = tree("sync")
    monkeypatch.setenv("HZS_DATA", str(wt.HOME))

    def register(*args):
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(wt.Path(__file__).with_name("dashboard.py")),
                "--register",
                str(a),
                *args,
            ],
            check=True,
            timeout=30,
        )

    register("--title", "登记任务", "--base", base)
    touch(dev, "upstream\n")
    commit(dev)
    cmd(a, "merge", "--ff-only", "main")
    advance(res, dev)
    t = wt.scan_tasks(res)[0][0]
    assert t.commits[0]["merged"] and not t.remote["merged"]
    assert t.state == "仅引入提交"
    register("--outcome", "已放弃")
    cmd(dev, "worktree", "remove", str(a))
    w = Window(False)
    visible(w)
    w.update_data(res)
    w.board.apply(res, *wt.scan_tasks(res))
    w.page(2)
    history = w.board.pages[1]
    assert [x.text() for x in history.metrics] == ["1", "0", "1", "0"]
    item = history.table.topLevelItem(0).data(0, Qt.UserRole)
    assert (item.name, item.state) == ("登记任务", "已放弃")
    w.quitapp()


def test_cross_base_manual_button_and_automatic_check(app, setup):
    res, tree, dev, _ = setup
    old = tree("old")
    touch(old, "topic\n")
    commit(old)
    touch(dev, "main\n")
    commit(dev)
    advance(res, dev)
    later = old.parent / "later"
    cmd(dev, "worktree", "add", "-b", "later", str(later), "main")
    install(later, key="second")
    commit(later)
    w = Window(False)
    visible(w)
    w.update_data(res)
    w.page(1)
    page = w.board.pages[0]
    w.board.request()
    wait_for(lambda: not w.board.running, timeout=15000)
    assert page.metrics[3].text() == "1"
    assert all(t.level == 4 for t in w.board.tasks)
    assert set(w.board.tasks[0].comparisons[0]["paths"]) == {"skills/demo/app.py"}
    # A changed working file normally triggers a 60 s delay. The button must bypass it.
    touch(later, "topic\n")
    QTest.mouseClick(page.check, Qt.LeftButton)
    wait_for(lambda: not w.board.running, timeout=15000)
    assert page.metrics[3].text() == "0" and not w.board.error
    touch(later, "another change\n")
    QTest.mouseClick(page.check, Qt.LeftButton)
    wait_for(lambda: not w.board.running, timeout=15000)
    assert page.metrics[3].text() == "1" and all(t.level == 4 for t in w.board.tasks)
    w.quitapp()


def test_identity_persists_for_one_git_registration_only(setup):
    res, tree, dev, base = setup
    a = tree("topic")
    wt.register(["--register", str(a), "--title", "任务 A", "--base", base, "--pr", "25"])
    first = wt.scan_tasks(res)[0][0]
    wt.annotate(dev, first, {"alias": "板筋任务", "star": True})
    for args in [
        ("branch", "-m", "renamed"),
        ("switch", "--detach"),
        ("switch", "renamed"),
        ("reflog", "expire", "--all", "--expire=now"),
    ]:
        cmd(a, *args)
        active, history = wt.scan_tasks(res)
        assert not history and len(active) == 1 and active[0].id == first.id
        assert (active[0].name, active[0].meta["pr"], active[0].base) == ("板筋任务", 25, base)
    wt.register(["--register", str(a), "--outcome", "已放弃"])
    cmd(dev, "worktree", "remove", str(a))
    # Recreate the exact same path, branch and HEAD between two polls.
    cmd(dev, "worktree", "add", str(a), "renamed")
    active, history = wt.scan_tasks(res)
    assert active[0].id != first.id and not active[0].meta
    assert [(t.id, t.state) for t in history] == [(first.id, "已放弃")]
    assert len(wt.records(dev)) == 2


def test_upgrade_legacy_record_and_keep_manual_outcome(setup):
    res, tree, dev, base = setup
    a = tree("feature")
    touch(a, "implemented\n")
    commit(a)
    t = wt.scan_tasks(res)[0][0]
    old_id = wt.fingerprint([wt.task_id(dev, a, "feature"), t.birth, base])[:28]
    old = wt.summary(t)
    old.pop("instance")
    with wt.closing(wt.connection()) as db, db:
        db.execute(
            "UPDATE tasks SET id=?,snapshot=?,metadata=? WHERE id=?",
            (old_id, json.dumps(old), json.dumps({"title": "旧版任务"}), t.id),
        )
    cmd(a, "branch", "-m", "renamed")
    t = wt.scan_tasks(res)[0][0]
    assert t.id == old_id and t.name == "旧版任务" and t.instance
    cmd(dev, "merge", "--ff-only", "renamed")
    advance(res, dev)
    t = wt.scan_tasks(res)[0][0]
    assert t.remote["merged"]
    wt.register(["--register", str(a), "--outcome", "已放弃"])
    cmd(dev, "worktree", "remove", str(a))
    archived = wt.scan_tasks(res)[1][0]
    assert archived.state == "已放弃" and archived.issues
    assert wt.records(dev)[old_id][0]["outcome"] == "已放弃"


def test_mode_index_and_historical_sparse_diff(setup):
    res, tree, dev, base = setup
    a = tree("mode")
    key = "skills/demo/app.py"
    cmd(a, "update-index", "--chmod=+x", key)
    t = wt.scan_tasks(res)[0][0]
    assert t.dirty == 1 and t.staged[key] == "文件模式"
    assert "100644 → 100755" in wt.text_diff(t, key, t.tracked, t.index)
    cmd(a, "commit", "-m", "executable")
    touch(a, "sparse change\n")
    commit(a)
    cmd(a, "sparse-checkout", "set", "skills/unrelated")
    t = wt.scan_tasks(res)[0][0]
    assert not (a / key).exists()
    assert key in wt.commit_changes(t, t.commits[-1])[2]
    text = wt.text_diff(t, key, *wt.diff_sources(t, "base"))
    assert "+sparse change" in text and "100644 → 100755" in text


def test_clean_conversion_preserves_bytes_and_rejects_stale_snapshot(setup):
    from tree_conflicts import merge_bytes

    res, tree, dev, base = setup
    a = tree("windows")
    key = "skills/demo/sample.ps1"
    k2 = "skills/demo/raw.ps1"
    (a / "skills/.gitattributes").write_bytes(b"*.ps1 text eol=crlf\nraw.ps1 -text\n")
    for k in (key, k2):
        (a / k).write_bytes(b"one\r\ntwo\r\n")
    commit(a)
    for k in (key, k2):
        (a / k).write_bytes(b"three\r\ntwo\r\n")
    t = wt.scan_tasks(res)[0][0]
    assert merge_bytes(t, key) == b"three\ntwo\n"
    assert merge_bytes(t, k2) == b"three\r\ntwo\r\n"
    assert t.disk[key] == t.disk[k2]
    cmd(a, "add", key)
    t = wt.scan_tasks(res)[0][0]
    (a / key).write_bytes(b"four\r\ntwo\r\n")
    assert "+three" in wt.text_diff(t, key, t.tracked, t.index)
    t = wt.scan_tasks(res)[0][0]
    assert "+four" in wt.text_diff(t, key, t.index, t.disk)
    (a / key).write_bytes(b"five\r\ntwo\r\n")
    assert "刷新" in wt.text_diff(t, key, t.index, t.disk)


def test_newly_available_ancestry_rechecked(setup, monkeypatch):
    res, tree, dev, base = setup
    a = tree("found")
    touch(a, "implemented\n")
    commit(a)
    cmd(dev, "merge", "--no-ff", "-m", "merged", "found")
    advance(res, dev)
    original = wt.git

    def missing(path, *args, **kw):
        if "merge-base" in args and res.main["sha"] in args:
            return None
        return original(path, *args, **kw)

    with monkeypatch.context() as m:
        m.setattr(wt, "git", missing)
        assert not wt.scan_tasks(res)[0][0].remote["merged"]
    task = wt.scan_tasks(res)[0][0]
    assert task.remote["merged"] and task.commits[0]["merged"]
