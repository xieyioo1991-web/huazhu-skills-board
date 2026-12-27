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
    assert r.rows[0].sides[1].mode == "error" and r.repos[1].err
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
    m = snapshot(p)
    j = q / "skills" / key
    for k in range(24):
        x = j / ("cad_pool" if k < 6 else "work") / (str(k) + ".py")
        x.parent.mkdir(exist_ok=True)
        x.write_bytes(b"preserved")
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
    assert t.mode == "behind" and t.historical == second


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
