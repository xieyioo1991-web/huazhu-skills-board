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


def opened(n, path, **extra):
    return (
        dict(
            num=n,
            branch=path.name,
            sha=cmd(path, "rev-parse", "HEAD"),
            state="open",
            checks="通过",
            conflict="无冲突",
            title=f"Task {n}",
        )
        | extra
    )


def by_branch(res):
    return {t.branch: t for t in wt.scan_tasks(res)[0]}


def stacked(setup):
    res, tree, dev, base = setup
    a, b = tree("original"), tree("combined")
    touch(a, "original\n")
    first = commit(a)
    (a / "skills/demo/from-a").write_bytes(b"other")
    commit(a)
    (dev / "skills/demo/main-only").write_bytes(b"main")
    commit(dev)
    advance(res, dev)
    cmd(a, "merge", "--no-ff", "-m", "sync", "main")
    cmd(b, "merge", "--ff-only", "original")
    touch(b, "combined\n")
    commit(b)
    res.pulls.update(items=[opened(27, b)])
    return res, a, b, first


def test_carried_by_pr_uses_all_parents_and_excludes_main(setup):
    res, a, b, first = stacked(setup)
    tasks = by_branch(res)
    original, combined = tasks["original"], tasks["combined"]
    assert original.state == "已被其他任务包含"
    assert not original.remote.get("pr") and not original.meta.get("pr")
    assert original.remote["pushed"] == "已推送" and not original.remote["merged"]
    assert original.own == 2
    assert combined.state == "PR 待合并" and combined.remote["prnum"] == 27
    covered = {c["sha"] for c in original.commits if c.get("prnum") == 27}
    assert len(covered) == 3 and first in covered and original.head in covered
    assert res.main["sha"] not in covered
    assert all(c["pushed"] == "已推送" for c in original.commits)
    touch(a, "new change\n")
    dirty = by_branch(res)["original"]
    assert dirty.state == "有未提交修改" and dirty.dirty == 1
    commit(a)
    later = by_branch(res)["original"]
    assert later.state == "部分提交已被包含" and later.remote["pushed"] == "未推送"
    assert later.commits[0]["prnum"] is None and later.commits[1]["prnum"] == 27
    assert not wt.records(setup[2])[later.id][0].get("pr")


def test_same_version_and_shared_history_are_not_coverage(setup):
    res, tree, dev, base = setup
    a, b, c = tree("original"), tree("other"), tree("imported")
    touch(a, "same\n")
    h = commit(a)
    touch(b, "same\n")
    cmd(b, "commit", "-am", "different commit")
    cmd(c, "merge", "--ff-only", h)
    res.pulls.update(items=[opened(8, b)])
    t = by_branch(res)["original"]
    assert not t.related and t.state == "已提交 · 未推送"
    cmd(b, "merge", "--no-ff", "-m", "include as second parent", h)
    res.pulls.update(items=[opened(8, b)])
    ts = by_branch(res)
    assert ts["original"].state == "已被其他任务包含"
    assert not ts["imported"].related and ts["imported"].state == "仅引入提交"
    cmd(dev, "merge", "--ff-only", h)
    advance(res, dev)
    assert not by_branch(res)["original"].related


def test_direct_priority_multiple_prs_and_invalidated_snapshots(setup):
    res, a, b, first = stacked(setup)
    carrier = opened(27, b)
    same_tip = opened(12, a, branch="another")
    res.pulls["items"] = [carrier, same_tip]
    t = by_branch(res)["original"]
    assert t.state == "已被其他任务包含" and {p["num"] for p in t.related} == {12, 27}
    res.pulls["items"].append(opened(99, a))
    t = by_branch(res)["original"]
    assert t.state == "PR 待合并" and t.remote["prnum"] == 99
    assert t.commits[0]["prnum"] == 99
    res.pulls["items"] = [carrier]
    for field, value in [("prerror", "offline"), ("error", "offline")]:
        setattr(res, field, value)
        t = by_branch(res)["original"]
        assert not t.related and t.remote["pushed"] == "待核实"
        setattr(res, field, "")
    res.pulls["ref"] = "0" * 40
    assert not by_branch(res)["original"].related
    res.pulls["ref"] = res.main["sha"]
    assert by_branch(res)["original"].related
    res.pulls.update(items=[], closed=[carrier | {"state": "closed"}])
    t = by_branch(res)["original"]
    assert not t.related and not t.remote.get("pr") and not t.remote["merged"]


def test_remote_proof_cache_and_unknown_objects(setup, monkeypatch):
    res, tree, dev, base = setup
    a = tree("local")
    touch(a, "local content\n")
    local = commit(a)
    tip = "a" * 40
    gh = upstream.GitHub.__new__(upstream.GitHub)
    item = dict(
        number=28,
        state="open",
        title="other task",
        commits=2,
        head=dict(sha=tip, ref="upstream", repo=dict(full_name="example/demo")),
        base=dict(sha=base, ref="main"),
        changed_files=0,
    )
    monkeypatch.setattr(upstream, "project_id", lambda name: name)
    monkeypatch.setattr(gh, "checks", lambda h: "通过")
    monkeypatch.setattr(gh, "api", lambda path: item)
    calls = []

    def paged(path):
        calls.append(path)
        return [dict(sha=local), dict(sha=tip)]

    monkeypatch.setattr(gh, "paged", paged)
    old = dict(sha=tip, versions={}, complete=True)
    pr = gh.pr(item, res.main, old)
    assert calls == ["pulls/28/commits"]
    assert gh.pr(item, res.main, pr) == pr and len(calls) == 1
    res.pulls.update(items=[pr])
    t = by_branch(res)["local"]
    assert t.state == "已被其他任务包含" and t.commits[0]["prnum"] == 28
    assert "commit_shas" not in t.display_pr
    for invalid in ({"commit_base": local}, {"sha": "b" * 40}, {"commit_shas": []}):
        res.pulls.update(items=[pr | invalid])
        t = by_branch(res)["local"]
        assert not t.related and t.remote["pushed"] == "待核实"

    def offline(path):
        raise upstream.Unavailable("offline")

    monkeypatch.setattr(gh, "paged", offline)
    assert not gh.pr(item, res.main, old)["commit_shas"]
    monkeypatch.setattr(gh, "paged", lambda path: [{"sha": local}])
    assert not gh.pr(item, res.main, old)["commit_shas"]
    monkeypatch.setattr(gh, "paged", lambda path: [{"sha": local}, {"sha": "b" * 40}])
    assert not gh.pr(item, res.main, old)["commit_shas"]
    res.pulls.update(items=[pr | {"branch": ""}])
    assert not by_branch(res)["local"].related
    res.pulls.update(items=[pr])
    assert by_branch(res)["local"].state == "已被其他任务包含"


def test_carrier_replaced_and_removed_does_not_register_or_archive_as_merged(setup):
    res, a, b, first = stacked(setup)
    t = by_branch(res)["original"]
    assert t.related and not t.remote.get("pr")
    # The other branch still has a PR, but no longer contains this task.
    prior = res.pulls["items"][0]
    res.pulls.update(items=[prior | {"sha": res.main["sha"]}])
    t = by_branch(res)["original"]
    assert not t.related and t.remote["pushed"] == "未推送"
    res.pulls.update(items=[prior])
    assert by_branch(res)["original"].related
    cmd(setup[2], "worktree", "remove", str(a))
    history = wt.scan_tasks(res)[1]
    assert len(history) == 1 and not history[0].related and not history[0].meta.get("pr")
    assert history[0].state == "已移除 · 待核实"


def test_gui_pr_coverage_and_filters(app, setup, monkeypatch):
    from PySide6.QtWidgets import QPushButton, QPlainTextEdit
    import workspace_ui as ui

    res, a, b, first = stacked(setup)
    tasks, history = wt.scan_tasks(res)
    w = Window(False)
    visible(w)
    w.update_data(res)
    w.board.apply(res, tasks, history)
    w.page(1)
    page = w.board.pages[0]
    assert page.metrics[2].text() == "1"
    page.search.setText("#27")
    page.filter.setCurrentIndex(4)
    assert page.table.topLevelItemCount() == 2
    assert {page.table.topLevelItem(i).text(3) for i in range(2)} == {"PR  #27", "随 PR #27 待合并"}
    page.filter.setCurrentIndex(3)
    assert page.table.topLevelItemCount() == 0
    page.filter.setCurrentIndex(0)
    visited = []
    monkeypatch.setattr(ui, "openurl", visited.append)
    monkeypatch.setattr(ui, "project_url", lambda: "https://example.invalid/demo")
    t = next(t for t in tasks if t.branch == "original")
    d = TaskDialog(w.board, t)
    visible(d)
    next(b for b in d.findChildren(QPushButton) if b.text() == "随 PR #27 待合并").click()
    assert visited == ["https://example.invalid/demo/pull/27"]
    assert any(
        t.head[:8] in text.toPlainText() and "combined" in text.toPlainText()
        for text in d.findChildren(QPlainTextEdit)
    )
    d.tab(1)
    assert sum("随 PR #27" in d.log.item(i).text() for i in range(d.log.count())) == 3
    d.close()
    res.pulls["items"].append(opened(31, a, branch="next", checks="失败"))
    w.board.apply(res, *wt.scan_tasks(res))
    assert page.metrics[2].text() == "2"
    page.search.setText("#31")
    assert page.table.topLevelItemCount() == 1
    t = page.table.topLevelItem(0).data(0, Qt.UserRole)
    d = TaskDialog(w.board, t)
    visible(d)
    menu = next(b.menu() for b in d.findChildren(QPushButton) if b.text().startswith("查看 PR"))
    assert len(menu.actions()) == 2
    menu.actions()[1].trigger()
    assert visited[-1].endswith("/31")
    d.close()
    QThreadPool.globalInstance().waitForDone(3000)
    app.processEvents()
    w.quitapp()


@pytest.mark.parametrize("advance_main", [False, True])
def test_refresh_keeps_pr_links_until_new_snapshot_arrives(app, setup, monkeypatch, advance_main):
    from threading import Event

    res, original, combined, _ = stacked(setup)
    dev = setup[2]
    res.pulls["items"][0].update(versions={})
    res.pulls["checked"] = res.main["checked"]
    w = Window(False)
    w.cfg["roots"] = [str(r.root.parent) for r in res.repos]
    w.cfg["notice"] = {}
    w.auto = True
    visible(w)
    w.page(1)
    page = w.board.pages[0]
    page.filter.setCurrentIndex(4)
    page.search.setText("#27")
    waiting, release = Event(), Event()

    def delayed(main):
        waiting.set()
        assert release.wait(30)
        return dict(res.pulls, items=[], ref=main["sha"])

    def idle():
        return not w.busy and not w.board.running

    monkeypatch.setattr(w.engine, "get_main", lambda roots: snapshot(dev, cmd(dev, "rev-parse", "main")))
    monkeypatch.setattr(w.engine, "relations", lambda *args: {})
    monkeypatch.setattr(w.engine, "get_pr", delayed)
    monkeypatch.setattr("dashboard.save", lambda *args: None)
    w.engine.main, w.engine.pulls = res.main, res.pulls
    w.engine.error = w.engine.prerror = ""
    try:
        w.local(False)
        wait_for(idle, 15000)
        assert page.metrics[2].text() == "1" and page.table.topLevelItemCount() == 2
        if advance_main:
            touch(dev, "new main\n")
            commit(dev)
            w.last_remote = -1e9
            w.poll()
        else:
            w.refreshbtn.click()
        wait_for(lambda: waiting.is_set() and idle(), 15000)
        touch(combined, "local change during refresh\n")
        w.poll()
        wait_for(idle, 15000)
        assert w.net and page.metrics[1].text() == "1"
        assert page.metrics[2].text() == "1" and page.table.topLevelItemCount() == 2
        assert {page.table.topLevelItem(i).text(3) for i in range(2)} == {"PR  #27", "随 PR #27 待合并"}
        assert next(t for t in w.board.tasks if t.path == original).state == "已被其他任务包含"
        assert "上次" in page.status.text() and w.res.main["sha"] == res.main["sha"]
        release.set()
        wait_for(lambda: not w.net and idle(), 15000)
        assert page.metrics[2].text() == "0" and page.table.topLevelItemCount() == 0
        assert (w.board.res.main["sha"] != res.main["sha"]) == advance_main
        assert not w.board.res.prerror and not w.board.error
    finally:
        release.set()
        wait_for(lambda: not w.net and idle(), 15000)
        w.quitapp()


def test_cached_links_are_only_a_preview_until_verification(app, setup, monkeypatch):
    from threading import Event

    res, _, _, _ = stacked(setup)
    res.pulls["items"][0].update(versions={})
    res.pulls["checked"] = res.main["checked"]
    upstream.save("main.json", res.main)
    upstream.save("prs.json", res.pulls)
    ready, release = Event(), Event()

    def offline(main):
        ready.set()
        assert release.wait(30)
        raise upstream.Unavailable("offline")

    w = Window(False)
    w.auto = True
    w.cfg.update(roots=[str(r.root.parent) for r in res.repos], notice={})
    visible(w)
    w.page(1)
    page = w.board.pages[0]
    monkeypatch.setattr(w.engine, "get_main", lambda roots: res.main)
    monkeypatch.setattr(w.engine, "relations", lambda *args: {})
    monkeypatch.setattr(w.engine, "get_pr", offline)
    monkeypatch.setattr("dashboard.save", lambda *args: None)

    def idle():
        return not w.busy and not w.board.running

    try:
        w.start()
        wait_for(lambda: ready.is_set() and idle(), 15000)
        page.search.setText("#27")
        assert page.table.topLevelItemCount() == 2
        assert "上次随 PR #27" in {page.table.topLevelItem(i).text(3) for i in range(2)}
        assert "缓存" in page.status.text() and page.metrics[2].text() == "1"
        release.set()
        wait_for(lambda: not w.net and idle(), 15000)
        assert "待核实" in w.connection.text() and "缓存" in page.status.text()
        assert page.table.topLevelItemCount() == 2
        for t in w.board.tasks:
            assert not t.open_prs and not t.remote.get("verified")
            assert not t.remote.get("merged") and t.remote["pushed"] == "待核实"
        for meta, saved, _ in wt.records(setup[2]).values():
            assert "pr" not in meta and "pr" not in saved["remote"] and "cached_prs" not in saved
        # Mismatched cache must not carry a PR to the wrong main.
        w.engine.pulls = dict(res.pulls, ref="0" * 40)
        w.poll()
        wait_for(idle, 15000)
        assert page.metrics[2].text() == "—" and page.table.topLevelItemCount() == 0
        # A successful manual refresh restores verified links.
        monkeypatch.setattr(w.engine, "get_pr", lambda main: res.pulls)
        w.refresh(True)
        wait_for(lambda: not w.net and idle(), 15000)
        assert page.metrics[2].text() == "1" and page.table.topLevelItemCount() == 2
        assert all(t.open_prs for t in w.board.tasks)
        assert "缓存" not in page.status.text()
    finally:
        release.set()
        wait_for(lambda: not w.net and idle(), 15000)
        w.quitapp()


def test_superseded_worktree_scan_cannot_replace_fresh_pr_results(app, setup, monkeypatch):
    from dataclasses import replace

    res, _, _, _ = stacked(setup)
    older = replace(res, pulls=dict(res.pulls, items=[]))
    w = Window(False)
    visible(w)
    w.update_data(res)
    w.board.apply(res, *wt.scan_tasks(res))
    page = w.board.pages[0]
    pending = []
    monkeypatch.setattr("workspace_ui.async_do", lambda owner, work, done: pending.append((work, done)))
    w.update_data(older)
    w.board.request()
    work, done = pending.pop()
    previous = work()
    w.update_data(res)
    w.board.request()
    done(previous, None)
    assert w.board.running and page.metrics[2].text() == "1"
    work, done = pending.pop()
    done(work(), None)
    assert not w.board.running and not pending
    assert page.metrics[2].text() == "1" and w.board.res is res
    w.quitapp()
