import os, subprocess, time
import pytest
from local import CREATE, resolve
from upstream import GitHub, gitsha, Unavailable
from versions import version, manifests
from engine import scan, changes, diff_text, events, NOTICES


def install(path, v="1.0.0", body="red\n", key="demo", extra=None):
    root = path / "skills" / key
    root.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_bytes(
        ('---\nname: demo\nmetadata:\n  version: "' + v + '"\n---\n').encode()
    )
    (root / "app.py").write_bytes(body.encode())
    for k, data in (extra or {}).items():
        target = root / k
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return root


def snapshot(p, sha="a" * 40):
    files = {
        k.relative_to(p / "skills").as_posix(): (gitsha(k.read_bytes()), k.stat().st_size)
        for k in (p / "skills").rglob("*")
        if k.is_file()
    }
    vers = {n: version(n, lambda k: (p / "skills" / n / k).read_bytes()) for n in manifests(files)}
    return {"sha": sha, "title": "test", "versions": vers, "files": files, "checked": time.time()}


def cmd(r, *args):
    return (
        subprocess.check_output(
            [
                "git",
                "-c",
                "core.autocrlf=false",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.hooksPath=NUL",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "user.name=LocalTest",
                "-C",
                str(r),
                *args,
            ],
            stderr=subprocess.PIPE,
        )
        .decode()
        .strip()
    )


def commit(r):
    cmd(r, "add", "skills")
    cmd(r, "commit", "-m", "snapshot")
    return cmd(r, "rev-parse", "HEAD")


@pytest.fixture
def pair(tmp_path):
    paths = [tmp_path / f for f in ("dev", "run")]
    for p in paths:
        install(p)
    return paths


def test_clean_and_versions(pair):
    m = snapshot(pair[0])
    r = scan(pair, m, {})
    assert r.rows[0].sides[0].mode == "ok"
    assert r.rows[0].sides[1].ver == "1.0.0"
    assert not r.shared and not r.rows[0].attention


def test_same_version_text_binary(pair):
    m = snapshot(pair[0])
    p = install(pair[1], body="green\n", extra={"temp.dwg": b"\xff\0"})
    row = scan(pair, m, {}).rows[0]
    a, b = row.sides
    assert b.mode == "samever" and a.mode == "ok"
    assert changes(a.files, b.files) == {"app.py": "修改", "temp.dwg": "新增"}
    text = diff_text(a, b, "app.py")
    assert "-red" in text and "+green" in text
    assert "二进制" in diff_text(a, b, "temp.dwg")
    assert changes(b.files, a.files)["temp.dwg"] == "删除"
    (p / "app.py").write_bytes(b"next\n")
    assert "刷新" in diff_text(a, b, "app.py")


def test_extra_and_nested(pair):
    for p in pair:
        install(p, key="demo/extensions/sub")
    m = snapshot(pair[1])
    install(pair[0], key="local")
    rows = {r.key: r for r in scan(pair, m, {}).rows}
    assert set(rows) == {"demo", "demo/extensions/sub", "local"}
    assert sum(len(row.remote.files) for row in rows.values()) == 4
    assert rows["local"].sides[0].reason == "本机独有"


def test_missing_or_bad(pair):
    r = scan([pair[0], pair[1] / "not-found"], snapshot(pair[0]), {})
    assert r.rows[0].sides[1].mode == "unknown" and r.repos[1].err
    assert r.rows[0].attention and not events(r, {})[1]
    r = scan(pair, {}, {})
    assert r.rows[0].sides[0].mode == "unknown"
    assert not events(r, {})[1]


def test_shared_hardlink(pair):
    assert scan([pair[0], pair[0] / "skills"], snapshot(pair[1]), {}).shared
    f = pair[1] / "skills/demo/app.py"
    f.unlink()
    os.link(pair[0] / "skills/demo/app.py", f)
    r = scan(pair, snapshot(pair[1]), {})
    assert r.shared and r.rows[0].shared


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_junction(tmp_path):
    p, q = tmp_path / "a", tmp_path / "b"
    s = install(p)
    (q / "skills").mkdir(parents=True)
    subprocess.check_output(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "New-Item -ItemType Junction -Path '"
            + str(q / "skills/demo")
            + "' -Target '"
            + str(s)
            + "' | Out-Null",
        ],
        creationflags=CREATE,
    )
    assert scan([p, q], snapshot(p), {}).shared


def test_v61_retained(tmp_path):
    p, q = tmp_path / "a", tmp_path / "b"
    key = "electrical-dwg"
    for path in (p, q):
        install(
            path,
            key=key,
            extra={"work/template.dwg": b"CAD", "runtime/version.json": b'{"version":"2026-12-26.1"}'},
        )
    cmd(q, "init", "-b", "main")
    j = q / "skills" / key
    for k in range(24):
        x = j / ("cad_pool" if k < 6 else "work") / (str(k) + ".py")
        x.parent.mkdir(exist_ok=True)
        x.write_bytes(b"preserved")
    commit(q)
    cmd(q, "rm", "--cached", "-r", "skills/electrical-dwg/cad_pool",
        *[f"skills/electrical-dwg/work/{i}.py" for i in range(6, 24)])
    cmd(q, "commit", "-m", "retire workspace")
    m = snapshot(p, cmd(q, "rev-parse", "HEAD"))
    (j / "cmdMngr.log").write_text("logs")
    (j / ".venv").mkdir()
    r = scan([p, q], m, {}).rows[0].sides[1]
    assert r.mode == "ok" and len(r.kept) == 24 and len(r.excluded) == 2
    (j / "work/template.dwg").write_bytes(b"altered")
    r = scan([p, q], m, {}).rows[0].sides[1]
    assert r.mode == "samever" and r.ver == "2026-12-26.1"


def test_live_rehash_and_external_config(pair):
    cache = {}
    m = snapshot(pair[0])
    r = scan(pair, m, {}, cache)
    assert not r.rows[0].attention
    p = pair[1] / "skills/demo/app.py"
    p.write_bytes(b"other")
    (p.parent / "runtime.local.json").write_bytes(b"{}")
    t = scan(pair, m, {}, cache, False).rows[0].sides[1]
    assert t.mode == "samever" and t.kept == ["runtime.local.json"]


def test_older_head_and_history(pair):
    dev, run = pair
    cmd(run, "init", "-b", "main")
    first = commit(run)
    install(run, "1.1.0", "later")
    second = commit(run)
    install(run, "1.2.0", "published")
    latest = commit(run)
    m = snapshot(run, latest)
    cmd(run, "checkout", "-b", "previous", first)
    install(run, "1.2.0", "published")

    def audit():
        before = cmd(run, "status", "--porcelain")
        index = (run / ".git/index").stat().st_mtime_ns
        r = scan(pair, m, {})
        assert (run / ".git/index").stat().st_mtime_ns == index
        assert cmd(run, "status", "--porcelain") == before
        return r

    r = audit()
    assert r.repos[1].head == first and r.rows[0].sides[1].mode == "ok"
    assert r.rows[0].sides[1].gitdiff == 2
    install(run, "1.1.0", "later")
    t = audit().rows[0].sides[1]
    assert t.mode == "behind" and t.reason == "版本较旧" and t.historical == second


def test_diverged_commits(pair):
    dev, run = pair
    cmd(dev, "init", "-b", "main")
    base = commit(dev)
    install(dev, "1.1.0", "github")
    head = commit(dev)
    m = snapshot(dev, head)
    cmd(dev, "checkout", "-b", "feature", base)
    assert scan(pair, m, {}).rows[0].sides[0].mode == "behind"
    install(dev, "1.2.0", "dev")
    commit(dev)
    assert scan(pair, m, {}).rows[0].sides[0].mode == "both"
    cmd(dev, "checkout", "main")
    install(dev, "1.3.0", "dev")
    r = scan(pair, m, {})
    assert r.rows[0].sides[0].mode == "ahead"
    assert r.rows[0].sides[1].mode == "behind"


def test_old_version_does_not_hide_independent_runtime_edit(pair):
    d, run = pair
    cmd(run, "init", "-b", "main")
    first = commit(run)
    install(run, "2.0.0", "github")
    m = snapshot(run, commit(run))
    cmd(run, "checkout", "--detach", first)
    assert scan(pair, m, {}).rows[0].sides[1].mode == "behind"
    put_file(run / "skills/demo", "app.py", b"independent")
    result = scan(pair, m, {})
    assert result.rows[0].sides[1].mode == "altered"
    assert [kind for kind, _ in events(result, {})[1]] == ["unexpected"]


def test_head_failure_does_not_hide_a_confirmed_official_change(pair, monkeypatch):
    cmd(pair[1], "init", "-b", "main")
    m = snapshot(pair[1], commit(pair[1]))
    monkeypatch.setattr("local.tree", lambda *unused: None)
    result = scan(pair, m, {})
    assert result.rows[0].sides[1].mode == "unknown" and not events(result, {})[1]
    put_file(pair[1] / "skills/demo", "app.py", b"independent")
    result = scan(pair, m, {})
    assert result.rows[0].sides[1].mode == "samever"
    assert [kind for kind, _ in events(result, {})[1]] == ["unexpected"]


def test_sparse_pr(pair):
    dev, run = pair
    cmd(dev, "init", "-b", "main")
    install(dev, key="two")
    h = commit(dev)
    m = snapshot(dev, h)
    cmd(dev, "sparse-checkout", "set", "skills/demo")
    r = scan(
        pair,
        m,
        {"items": [{"num": 3, "versions": {"two": "2.0.0"}, "checks": "通过", "conflict": "无冲突"}]},
    )
    two = next(x for x in r.rows if x.key == "two")
    assert [s.reason for s in two.sides] == ["稀疏未选", "未安装"]
    assert not two.attention


def test_notify(pair):
    m = snapshot(pair[0])
    ps = {"items": []}
    r = scan(pair, m, ps)
    state, items = events(r, None)
    assert items == []
    pr = {"num": 8, "versions": {"demo": "2"}, "sha": "x", "checks": "失败", "conflict": "有冲突"}
    r.pulls = {"items": [pr]}
    state, items = events(r, state)
    assert {x[0] for x in items} == {"opened", "failure", "conflict"}
    assert events(r, state)[1] == []
    install(pair[0], "1.1.0", "changed")
    m2 = snapshot(pair[0])
    r = scan(pair, m2, {"items": [], "merged": {"8": "2026-10-01"}})
    state, items = events(r, state)
    assert {x[0] for x in items} == {"devver", "merged", "official", "behind"}
    assert events(r, state)[1] == []
    assert [k for k, v in NOTICES.items() if not v[1]] == ["devcode", "devver", "network"]


def test_offline_reconnect(pair):
    m = snapshot(pair[0])
    res = scan(pair, m, {})
    s, _ = events(res, None)
    res.error = "offline"
    s, n = events(res, s)
    assert n == [("network", "offline")]
    assert not events(res, s)[1]
    res.error = ""
    s, n = events(res, s)
    assert not n
    install(pair[1], body="manual")
    res = scan(pair, m, {})
    s, n = events(res, s)
    assert n[0][0] == "unexpected" and not events(res, s)[1]


def test_root_resolution(tmp_path):
    d = tmp_path / "Dev"
    r = tmp_path / "Skills"
    for p in (r, d):
        install(p / "huazhu-website-skills")
        install(p / "test-copy", key="sample")
        assert resolve(p, 0) == (p / "huazhu-website-skills" / "skills").resolve()
    assert len(scan([d, r], {}, {}).rows) == 1


def test_public_profile_binds_only_expected_repository(monkeypatch, pair):
    import hashlib
    import upstream

    name = "example/test-tools"
    monkeypatch.setattr(upstream, "TARGET", hashlib.sha256(name.encode()).hexdigest())
    monkeypatch.setattr(upstream, "_bound", "")
    monkeypatch.delenv("HZS_REPOSITORY", raising=False)
    assert upstream.project_id("git@github.com:example/test-tools.git") == name
    assert upstream.project_id("https://person@github.com/example/test-tools.git") == name
    assert not upstream.project_id("https://github.com/other/test-tools.git")
    assert not upstream.project_id("https://github.com.example.org/example/test-tools.git")
    assert not upstream.project_id("https://github.com/example/test-tools?ref=other")
    assert not upstream.identify(pair)
    cmd(pair[0], "init", "-b", "main")
    cmd(pair[0], "remote", "add", "origin", "https://github.com/example/test-tools.git")
    assert upstream.identify(pair) == name
    assert upstream.project_url() == "https://github.com/" + name


def test_public_profile_empty_and_local_defaults(monkeypatch):
    from local import discover

    for key in ("HZS_DEV_ROOT", "HZS_RUN_ROOT"):
        monkeypatch.delenv(key, raising=False)
    assert discover() == ["", ""]
    monkeypatch.setenv("HZS_DEV_ROOT", "example-dev")
    monkeypatch.setenv("HZS_RUN_ROOT", "example-run")
    assert discover() == ["example-dev", "example-run"]


def test_gh_error():
    g = GitHub.__new__(GitHub)
    g.token = ""
    with pytest.raises(Unavailable):
        g.api("commits/main")
    g.api = lambda k: {
        "git/ref/heads/main": {"object": {"sha": "a"}},
        "git/commits/a": {"tree": {"sha": "b"}},
        "git/trees/b?recursive=1": {"truncated": True},
    }[k]
    with pytest.raises(Unavailable):
        g.main({})


def test_version_rule():
    raw = lambda k: b'{"version":"2026.12.25.1"}' if k == "runtime/current.json" else b"# title"
    assert version("architectural-elevation-workflow", raw)[0] == "2026.12.25.1"
    assert version("demo", lambda k: "审定于 2026-01-01".encode())[0] == "未标版"
    assert version("demo", lambda k: "本版本 20261126-203800".encode())[0] == "20261126-203800"


def test_expected_dir_missing(pair):
    d, r = pair
    cmd(r, "init", "-b", "main")
    install(r, key="two")
    h = commit(r)
    m = snapshot(r, h)
    only = r / "skills/demo"
    (only / "SKILL.md").unlink()
    (only / "app.py").unlink()
    only.rmdir()
    res = scan(pair, m, {})
    assert res.rows[0].key == "demo" and res.rows[0].sides[1].reason == "应有目录缺失"
    assert res.rows[0].attention and events(res, None)[1][0][0] == "unexpected"


def test_install_no_skill(tmp_path):
    d = tmp_path / "dev"
    q = tmp_path / "run"
    install(d)
    (q / "skills").mkdir(parents=True)
    r = scan([d, q], snapshot(d), {})
    assert not r.rows[0].attention and r.rows[0].sides[1].reason == "未安装"
    assert not events(r, None)[1]


def test_preserve_tracked_ignored_file(pair):
    for p in pair:
        install(p, extra={".cache/template.dwg": b"a", "data.local.json": b"b"})
    m = snapshot(pair[0])
    r = scan(pair, m, {})
    assert len(r.rows[0].sides[0].files) == 4
    (pair[0] / "skills/demo/.cache/template.dwg").write_bytes(b"tampered")
    assert scan(pair, m, {}).rows[0].sides[0].mode == "samever"


def test_offline_change_recheck(pair):
    m = snapshot(pair[0])
    res = scan(pair, m, {})
    s, _ = events(res, None)
    install(pair[1], body="blue\n")
    res = scan(pair, m, {}, errors=("no network", "unknown"))
    s, msg = events(res, s)
    assert [k for k, t in msg] == ["network"]
    res = scan(pair, m, {})
    s, msg = events(res, s)
    assert [k for k, t in msg] == ["unexpected"]


PLAN = "architectural-plan-automation"
ELECTRIC = "electrical-dwg"
FONT = "host/local-fonts/gbcbig.shx"
NATIVE = "runtime/cache/bin/native_ab1234567890"


def put_file(root, key, data=b"fixture"):
    p = root / key
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


@pytest.fixture
def installation(tmp_path):
    dev, run = tmp_path / "dev", tmp_path / "run"
    e = install(dev, key=ELECTRIC, extra={"runtime/version.json": b'{"version":"1.0.0"}'})
    for n in range(7):
        put_file(e, f"runtime/cache/templates/{n}.dwg")
    cmd(dev, "init", "-b", "main")
    previous = commit(dev)
    put_file(e, "runtime/version.json", b'{"version":"1.1.0"}')
    latest = commit(dev)
    m = snapshot(dev, latest)
    cmd(dev, "checkout", "--detach", previous)
    a = install(run, key=PLAN)
    fonts = ["gbcbig.shx", "hztxt.shx", "simplex.shx", "tssdeng.shx"]
    for font in fonts:
        put_file(a, "assets/fonts/" + font)
    official = snapshot(run)
    for k in ("files", "versions"):
        m[k].update(official[k])
    put_file(a, "host/machine.json", b"{}")
    for font in fonts:
        put_file(a, "host/local-fonts/" + font)
    for ext in (".dll", ".sha256"):
        put_file(e, NATIVE + ext)
    return [dev, run], m, a, e


def test_installed_files_and_real_edits(installation):
    roots, m, a, e = installation
    cache = {}

    def check(edited):
        for full in (False, True):
            result = scan(roots, m, {}, cache, full)
            rows = {r.key: r for r in result.rows}
            plan, elec = rows[PLAN].sides[1], rows[ELECTRIC].sides[0]
            assert plan.reason == ("同版有差异" if edited else "与 main 一致")
            assert elec.reason == ("双方有变化" if edited else "main 领先")
            assert rows[PLAN].attention == bool(edited) and rows[ELECTRIC].attention
            assert len(plan.kept) == 5 and len(elec.kept) == 2
            assert elec.gitdiff == len(edited)
            assert changes(rows[PLAN].remote.files, plan.files) == edited
            assert changes(rows[ELECTRIC].remote.files, elec.files) == edited | {
                "runtime/version.json": "修改"
            }
            assert bool(events(result, {})[1]) == bool(edited)

    check({})
    for p in [a / "SKILL.md", e / "SKILL.md"]:
        p.write_bytes(p.read_bytes() + b"actual edit\n")
    check({"SKILL.md": "修改"})


@pytest.mark.parametrize("deleted", [False, True])
def test_official_resources(installation, deleted):
    roots, m, a, e = installation
    files = [
        *sorted((a / "assets/fonts").glob("*.shx")),
        *sorted((e / "runtime/cache/templates").glob("*.dwg")),
    ]
    assert len(files) == 11
    for p in files:
        if deleted:
            p.unlink()
        else:
            p.write_bytes(b"changed")
    rows = {r.key: r for r in scan(roots, m, {}).rows}
    for key, root, role in [(PLAN, a, 1), (ELECTRIC, e, 0)]:
        row = rows[key]
        diff = changes(row.remote.files, row.sides[role].files)
        for p in files:
            if p.is_relative_to(root):
                assert diff[p.relative_to(root).as_posix()] == ("删除" if deleted else "修改")
        assert row.sides[role].mode == ("samever" if role else "both")


@pytest.mark.parametrize(
    "key,path", [(PLAN, FONT), (ELECTRIC, NATIVE + ".dll"), ("demo", ".cache/sub/x.log")]
)
def test_tracked_in_either_snapshot(tmp_path, key, path):
    dev, run = tmp_path / "dev", tmp_path / "run"
    extra = {"runtime/version.json": b'{"version":"1.0.0"}'} if key == ELECTRIC else {}
    d, t = [install(p, key=key, extra=extra) for p in (dev, run)]
    cmd(dev, "init", "-b", "main")
    tracked = put_file(d, path)
    first = commit(dev)
    tracked.unlink()
    latest = commit(dev)
    removed = snapshot(dev, latest)
    cmd(dev, "checkout", "--detach", first)
    original = snapshot(dev, first)
    for data, expected in [(b"fixture", 0), (b"edited", 1), (None, 1)]:
        for p in (d, t):
            if data is None:
                (p / path).unlink()
            else:
                put_file(p, path, data)
        local = scan([dev, run], removed, {}).rows[0].sides[0]
        assert local.gitdiff == expected and path not in local.kept
        assert (path in local.files) == (data is not None)
        official = scan([dev, run], original, {}).rows[0].sides[1]
        assert (official.mode == "samever") == bool(expected)


def test_nearby_paths_still_compared(installation):
    roots, m, a, e = installation
    for path in ["host/local-fonts/custom.shx", "host/local-fonts/sub/gbcbig.shx", NATIVE + ".dll"]:
        put_file(a, path)
    for path in [
        FONT,
        NATIVE + ".txt",
        "runtime/cache/bin/plugin.dll",
        "runtime/cache/bin/sub/native_a.sha256",
    ]:
        put_file(e, path)
    rows = {r.key: r for r in scan(roots, m, {}).rows}
    assert len(changes(rows[PLAN].remote.files, rows[PLAN].sides[1].files)) == 3
    assert rows[ELECTRIC].sides[0].gitdiff == 4


def test_nested_entry_removed(pair):
    key = "demo/extensions/sub"
    for p in pair:
        install(p, key=key)
    main = snapshot(pair[0])
    (pair[1] / "skills" / key / "SKILL.md").unlink()
    result = scan(pair, main, {})
    rows = {r.key: r for r in result.rows}
    nested = rows[key]
    assert nested.attention and nested.sides[1].mode == "error"
    assert changes(nested.remote.files, nested.sides[1].files) == {"SKILL.md": "删除"}
    assert not rows["demo"].attention
    assert [k for k, msg in events(result, {})[1]] == ["unexpected"]


def test_electrical_retained_from_old_head(tmp_path):
    dev, run = tmp_path / "dev", tmp_path / "run"
    for p in (dev, run):
        root = install(p, key=ELECTRIC, extra={"runtime/version.json": b'{"version":"2.0.0"}'})
    old = put_file(root, "cad_pool/old.py")
    cmd(run, "init", "-b", "main")
    previous = commit(run)
    old.unlink()
    m = snapshot(dev, commit(run))
    cmd(run, "checkout", "--detach", previous)
    for data, gitdiff, mode in [(b"fixture", 0, "ok"), (b"edit", 1, "samever"), (None, 1, "ok")]:
        if data is None:
            old.unlink()
        else:
            old.write_bytes(data)
        s = scan([dev, run], m, {}).rows[0].sides[1]
        assert s.mode == mode and s.gitdiff == gitdiff
        assert len(changes(s.headfiles, s.worktree_files)) == gitdiff
        assert ("cad_pool/old.py" in s.kept) == (gitdiff == 0)


@pytest.fixture
def retired_workspace(tmp_path):
    """Old runtime checkout, a newer published workspace, then removal on main."""
    dev, run = tmp_path / "dev", tmp_path / "run"
    release = {
        "runtime/version.json": b'{"version":"2.0.0"}',
        "runtime/cad-pool/pool.ps1": b"current\n",
    }
    install(dev, key=ELECTRIC, extra=release)
    root = install(run, key=ELECTRIC, extra=release)
    old = {
        "cad_pool/config.json": b'{"pool":1}\n',
        "cad_pool/pool.ps1": b"old\n",
        "cad_pool/test_pool.ps1": b"test\n",
        "work/legacy/submit.ps1": b"review\n",
    }
    cmd(run, "init", "-b", "main")
    for path, data in old.items():
        put_file(root, path, data)
    first = commit(run)
    published = old | {"cad_pool/config.json": b'{"pool":2}\n', "cad_pool/pool.ps1": b"new\n"}
    for path, data in published.items():
        put_file(root, path, data)
    middle = commit(run)
    for path in old:
        (root / path).unlink()
    main = snapshot(run, commit(run))
    cmd(run, "checkout", "--detach", first)
    for path, data in published.items():
        put_file(root, path, data.replace(b"\n", b"\r\n") if path.endswith(".ps1") else data)
    return [dev, run], main, root, published, middle


def test_retired_workspace_main_and_head(retired_workspace):
    roots, main, root, published, _ = retired_workspace
    cache, history = {}, {}
    raw = {path: gitsha((root / path).read_bytes()) for path in published}
    for full in (False, False, True):
        result = scan(roots, main, {}, cache, full, history=history)
        row = result.rows[0]
        s = row.sides[1]
        assert not row.attention and s.mode == "ok" and s.files == row.remote.files
        assert s.retained == raw and set(s.kept) == set(raw)
        assert s.gitdiff == 4
        assert changes(s.headfiles, s.worktree_files) == dict.fromkeys(raw, "修改")
        assert not events(result, {})[1]

    # A real edit, even if copied from another historical path, must still alert.
    put_file(root, "cad_pool/pool.ps1", b"test\r\n")
    put_file(root, "runtime/cad-pool/pool.ps1", b"current\r\n")
    put_file(root, "runtime/unknown.py", b"extra")
    (root / "app.py").unlink()
    for full in (False, True):
        result = scan(roots, main, {}, cache, full, history=history)
        row = result.rows[0]
        assert row.attention and row.sides[1].mode == "samever"
        assert changes(row.remote.files, row.sides[1].files) == {
            "cad_pool/pool.ps1": "新增",
            "runtime/cad-pool/pool.ps1": "修改",
            "runtime/unknown.py": "新增",
            "app.py": "删除",
        }
        assert [k for k, _ in events(result, {})[1]] == ["unexpected"]


def test_retired_workspace_requires_evidence(retired_workspace):
    roots, main, root, published, middle = retired_workspace
    cache, history = {}, {}

    def check(snapshot):
        return scan(roots, snapshot, {}, cache, False, history=history).rows[0].sides[1]

    assert check(main).mode == "ok"
    assert scan(roots[::-1], main, {}).rows[0].sides[0].mode == "samever"
    unknown = check(main | {"sha": "f" * 40})
    assert unknown.mode == "unknown" and unknown.pending
    assert not changes(unknown.files, {k.split("/", 1)[1]: v[0] for k, v in main["files"].items()})
    # The same paths become official again. No EOL exception applies.
    reinstated = {ELECTRIC + "/" + k: (gitsha(v), len(v)) for k, v in published.items()}
    tracked = check(main | {"sha": middle, "files": main["files"] | reinstated})
    assert tracked.mode == "samever" and not tracked.retained
    # A local-only commit must never be used as main history.
    put_file(root, "cad_pool/pool.ps1", b"local\n")
    cmd(roots[1], "checkout", "-b", "unmerged")
    commit(roots[1])
    cmd(roots[1], "checkout", "--detach", "HEAD^")
    put_file(root, "cad_pool/pool.ps1", b"local\n")
    assert "cad_pool/pool.ps1" in check(main).files


def test_retired_workspace_history_retry(retired_workspace, monkeypatch):
    import local

    roots, main, _, _, _ = retired_workspace
    original = local.git
    calls = []

    def flaky(root, *args, **kwargs):
        if "log" in args and "--first-parent" in args:
            calls.append(args)
            if len(calls) == 1:
                return None
        return original(root, *args, **kwargs)

    monkeypatch.setattr(local, "git", flaky)
    history = {}
    checks = [(False, 1, "unknown"), (False, 2, "ok"), (False, 2, "ok"), (True, 3, "ok")]
    for full, count, mode in checks:
        side = scan(roots, main, {}, full=full, history=history).rows[0].sides[1]
        assert side.mode == mode and len(calls) == count


@pytest.mark.parametrize(
    "name,path",
    [
        ("concrete-frame-dwg", "共用库/jws/config/local.json"),
        ("masonry-dwg", "04_梁标注避让/config/local.json"),
        ("concrete-frame-dwg", "outputs/example.dwg"),
        ("concrete-frame-dwg", "施工图/a.dwg"),
        ("architectural-stair-details", "drawing.dwl2"),
        ("water-legend", "acad.err"),
        ("water-legend", "a.bak"),
        (PLAN, "host/runs/session/preview.dwg"),
        (ELECTRIC, "jobs/example/status.json"),
        (ELECTRIC, "migration/baseline_snapshots/file"),
    ],
)
def test_package_specific_local_paths(pair, name, path):
    extra = {"VERSION": b"1.0.0", "runtime/version.json": b'{"version":"1.0.0"}'}
    for p in pair:
        root = install(p, key=name, extra=extra)
    m = snapshot(pair[0])
    put_file(root, path)
    put_file(pair[1] / "skills/demo", path)
    rows = {r.key: r for r in scan(pair, m, {}).rows}
    assert not rows[name].attention and rows["demo"].attention
    put_file(pair[0] / "skills" / name, path, b"official")
    rows = {r.key: r for r in scan(pair, snapshot(pair[0]), {}).rows}
    assert changes(rows[name].remote.files, rows[name].sides[1].files) == {path: "修改"}


def test_head_comparison_is_local_only(tmp_path, monkeypatch):
    from local import Side, Repo

    calls = []
    monkeypatch.setattr("engine.GitHub", lambda: pytest.fail("No remote fallback for local objects"))

    def local_git(*args, **kw):
        calls.append(args)
        return None

    monkeypatch.setattr("engine.git", local_git)
    left = Side(files={"text": "0" * 40}, mode="head")
    repo = Repo(root=tmp_path, head="1" * 40)
    assert "缺少" in diff_text(left, Side(), "text", repo)
    assert len(calls) == 1
    monkeypatch.setattr("engine.git", lambda *a, **kw: "2000001")
    assert "超过 2 MB" in diff_text(left, Side(), "text", repo)


def test_unrelated_update_cold_warm_restart(retired_workspace, monkeypatch):
    """Two main snapshots, with only the OTHER skill changing. No local Git update."""
    import json
    from engine import Engine
    roots, old, root, published, middle = retired_workspace
    newer = "f" * 40
    side = "b" * 40
    mock = GitHub.__new__(GitHub)
    network = []

    def api(path):
        network.append(path)
        assert path.startswith("commits?sha=" + newer)
        return [{"sha": newer, "parents": [{"sha": old["sha"]}, {"sha": side}]},
                {"sha": side, "parents": []}]

    mock.api = api
    # A genuine change to another skill in the same repository.
    install(roots[0], key="other")
    install(roots[1], key="other")
    put_file(roots[0] / "skills/other", "app.py", b"other-v2")
    new = snapshot(roots[0], newer)
    mock.main = lambda *args: new
    monkeypatch.setattr("engine.identify", lambda *_: True)
    monkeypatch.setattr("engine.GitHub", lambda: mock)
    monkeypatch.setattr("engine.save", lambda *_: None)
    agent = Engine()
    agent.main = old
    r = scan(roots, old, {})
    state, _ = events(r, None)
    updated = agent.get_main(roots)
    assert network and updated["lineage"] == [newer, old["sha"]]
    assert side not in updated["lineage"]
    for cache, hist in [({}, {}), ({}, {})]:
        for full in (False, False, True):
            m = json.loads(json.dumps(updated))
            result = scan(roots, m, {}, cache, full, history=hist)
            rows = {r.key: r for r in result.rows}
            t = rows[ELECTRIC].sides[1]
            assert not rows[ELECTRIC].attention and t.mode == "ok" and not t.pending
            assert set(t.retained) == set(published) and t.gitdiff == len(published)
            assert rows["other"].sides[1].mode == "samever"
            state, notice = events(result, state)
            assert not any("电气" in text for _, text in notice)


def test_missing_commit_does_not_hide_real_changes(retired_workspace):
    roots, m, root, published, middle = retired_workspace
    cmd(roots[1], "update-ref", "refs/remotes/origin/main", m["sha"])
    # Neither a ref name nor a chain left over from an earlier scan proves ancestry.
    unseen = m | {"sha": "f" * 40, "lineage": [m["sha"]]}
    pending = scan(roots, unseen, {})
    t = pending.rows[0].sides[1]
    assert t.mode == "unknown" and t.pending
    assert not events(pending, {})[1]
    assert not changes(pending.rows[0].remote.files, t.files)
    assert set(changes(t.headfiles, t.worktree_files)) == set(published)
    put_file(root, "runtime/cad-pool/pool.ps1", b"edited\n")
    changed = scan(roots, unseen, {})
    t = changed.rows[0].sides[1]
    assert t.mode == "samever" and t.pending
    assert changes(changed.rows[0].remote.files, t.files) == {"runtime/cad-pool/pool.ps1": "修改"}
    state, notices = events(changed, {})
    assert [n[0] for n in notices] == ["unexpected"]
    assert not events(scan(roots, m, {}), state)[1]


def test_new_executable_in_retired_path_not_silently_ignored(retired_workspace):
    roots, m, root, _, _ = retired_workspace
    for key in ("work/unknown.py", "cad_pool/another.ps1"):
        put_file(root, key)
    row = scan(roots, m, {}).rows[0]
    assert row.sides[1].mode == "samever"
    assert changes(row.remote.files, row.sides[1].files) == {
        "work/unknown.py": "新增", "cad_pool/another.ps1": "新增"}


def test_every_skill_static_release_and_real_changes(tmp_path):
    from versions import LABELS
    roots = [tmp_path / "dev", tmp_path / "run"]
    paths = [k if k != "pkpm-to-bimcraft" else "villa-frame-pkpm-modeling/extensions/" + k
             for k in LABELS]
    assert len(paths) >= 17
    for root in roots:
        for n in paths:
            install(root, key=n, extra={"assets/file.dwg": b"\x00test", "VERSION": b"1.0.0",
                    "runtime/version.json": b'{"version":"1.0.0"}',
                    "runtime/current.json": b'{"version":"1.0.0"}'})
    m = snapshot(roots[0])
    cache = {}
    for full in (True, False):
        result = scan(roots, m, {}, cache, full)
        assert len(result.rows) == len(paths)
        assert all(not x.attention and x.sides[1].mode == "ok" for x in result.rows)
    for edit in ("modify", "delete", "new"):
        for n in paths:
            path = roots[1] / "skills" / n
            if edit == "modify":
                put_file(path, "assets/file.dwg", b"different")
            elif edit == "delete":
                (path / "assets/file.dwg").unlink()
            else:
                put_file(path, "assets/file.dwg", b"\x00test")
                put_file(path, "runtime/added.py")
        for full in (False, True):
            result = scan(roots, m | {"sha": "e" * 40}, {}, cache, full)
            for row in result.rows:
                assert row.sides[0].mode == "ok"
                assert row.sides[1].mode == "samever" and row.attention, row.key
                assert len(changes(row.remote.files, row.sides[1].files)) == 1
            assert len(events(result, {})[1]) == len(paths)
    for n in paths:
        (roots[1] / "skills" / n / "runtime/added.py").unlink()
    assert all(not row.attention for row in scan(roots, m, {}, cache, False).rows)


def test_unavailable_evidence_no_unexpected(pair):
    main = snapshot(pair[0])
    install(pair[1], body="different")
    offline = scan(pair, main, {}, errors=("offline", ""))
    assert offline.rows[0].sides[1].mode == "unknown"
    assert not any(n == "unexpected" for n, _ in events(offline, None)[1])
    assert scan(pair, main, {}).rows[0].sides[1].mode == "samever"


def test_lineage_outage_then_resume_on_first_parent(retired_workspace):
    roots, old, _, published, _ = retired_workspace
    gh = GitHub.__new__(GitHub)
    tip, step = "f" * 40, "e" * 40
    new = old | {"sha": tip}
    # The second parent exists locally but cannot prove main history.
    responses = [
        [{"sha": "a" * 40, "parents": [{"sha": old["sha"]}]},
         {"sha": tip, "parents": [{"sha": step}, {"sha": old["sha"]}]}],
        None,
        [{"sha": step, "parents": [{"sha": old["sha"]}]}],
    ]
    calls = []

    def api(path):
        calls.append(path)
        response = responses.pop(0)
        if response is None:
            raise Unavailable("temporary failure")
        return response

    gh.api = api
    partial = gh.with_lineage(new, roots)
    assert partial["lineage"] == [tip, step]
    result = scan(roots, partial, {})
    assert result.rows[0].sides[1].mode == "unknown"
    state, notes = events(result, {})
    assert not notes
    done = gh.with_lineage(partial, roots)
    assert done["lineage"] == [tip, step, old["sha"]]
    assert gh.with_lineage(done, roots) == done and len(calls) == 3
    assert calls[1] == calls[2] and step in calls[1]
    result = scan(roots, done, {})
    side = result.rows[0].sides[1]
    assert side.mode == "ok" and set(side.retained) == set(published)
    assert not events(result, state)[1]


def test_shallow_negative_is_inconclusive_but_positive_still_counts(retired_workspace, monkeypatch):
    import local
    roots, m, root, published, _ = retired_workspace
    git = local.git
    monkeypatch.setattr(local, "git", lambda root, *args, **kw:
                        "true" if "--is-shallow-repository" in args else git(root, *args, **kw))
    put_file(root, "cad_pool/other.ps1")
    result = scan(roots, m, {})
    side = result.rows[0].sides[1]
    assert side.mode == "unknown" and set(side.retained) == set(published)
    assert set(side.pending) == {"cad_pool/other.ps1"}
    assert not events(result, {})[1]


def test_metadata_unavailable_and_true_changes(pair):
    m = snapshot(pair[0])
    m.update(errors=["demo"], versions={"demo": ["读取失败", "下次联网重试"]})
    res = scan(pair, m, {})
    assert [s.mode for s in res.rows[0].sides] == ["unknown", "unknown"]
    assert not events(res, None)[1]
    install(pair[1], body="real edit")
    res = scan(pair, m, {})
    assert res.rows[0].sides[1].mode == "altered"
    assert [k for k, _ in events(res, None)[1]] == ["unexpected"]


def test_all_skills_both_sides_equal_version_and_same_size(tmp_path):
    from versions import LABELS
    roots = [tmp_path / "dev", tmp_path / "run"]
    for root in roots:
        for name in LABELS:
            key = "villa-frame-pkpm-modeling/extensions/" + name if name == "pkpm-to-bimcraft" else name
            install(root, key=key, extra={"rules/template.bin": b"abc",
                    "runtime/current.json": b'{"version":"1"}', "runtime/version.json": b'{"version":"1"}',
                    "VERSION": b"1"})
    m = snapshot(roots[0])
    cache = {}
    pristine = scan(roots, m, {}, cache)
    assert len(pristine.rows) == len(LABELS)
    state, _ = events(pristine, {})
    for i, root in enumerate(roots):
        for row in pristine.rows:
            p = root / "skills" / row.key / "rules/template.bin"
            stat = p.stat()
            p.write_bytes(b"xyz")
            os.utime(p, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        result = scan(roots, m, {}, cache, True)
        for row in result.rows:
            assert row.sides[i].mode == "samever" and row.sides[1-i].mode == "ok"
            assert changes(row.remote.files, row.sides[i].files) == {"rules/template.bin": "修改"}
        next_state, notices = events(result, state)
        assert [k for k, _ in notices] == [("devcode", "unexpected")[i]] * len(LABELS)
        assert not events(result, next_state)[1]
        for row in pristine.rows:
            put_file(root / "skills" / row.key, "rules/template.bin", b"abc")
        assert all(not row.attention for row in scan(roots, m, {}, cache, True).rows)
