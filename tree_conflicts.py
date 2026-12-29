"""Compare divergent file edits. The only Git writes here target a fresh temporary repository."""

import ast
import difflib
import itertools
import os
import subprocess
import tempfile
import time

from engine import changes, fingerprint
from upstream import CREATE, gitsha
from worktrees import blob, inventory, read_disk, run, safe_path

LEVEL = ["无重叠", "共同文件", "同一函数", "行区间重叠", "Git 冲突"]


def simulate(base, a, b):
    """Run Git's three-way merge on the overlapping content, including uncommitted files."""
    with tempfile.TemporaryDirectory(prefix="hz-merge-") as scratch:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_ATTR_NOSYSTEM="1",
            GIT_AUTHOR_NAME="Board",
            GIT_AUTHOR_EMAIL="local@localhost",
            GIT_COMMITTER_NAME="Board",
            GIT_COMMITTER_EMAIL="local@localhost",
            HOME=scratch,
        )

        def git(*args, data=b"", merge=False):
            r = subprocess.run(
                ["git", "-c", "core.autocrlf=false", "-c", "core.hooksPath=" + os.devnull, *args],
                cwd=scratch,
                env=env,
                input=data,
                capture_output=True,
                timeout=20,
                creationflags=CREATE,
            )
            if r.returncode not in ((0, 1) if merge else (0,)):
                raise ValueError("无法完成 Git 模拟")
            if merge and r.returncode == 1 and not r.stdout.partition(b"\0")[2].split(b"\0", 1)[0]:
                raise ValueError("无法解析冲突路径")
            return r.stdout

        git("init", "--quiet", "--template=")

        def commit(files, parent=""):
            git("read-tree", "--empty")
            rows = []
            for k, buf in files.items():
                if not safe_path(k):
                    raise ValueError("路径异常")
                oid = git("hash-object", "-w", "--stdin", data=buf).strip()
                rows.append(b"100644 " + oid + b"\t" + k.encode() + b"\0")
            git("update-index", "-z", "--index-info", data=b"".join(rows))
            tree = git("write-tree").decode().strip()
            return (
                git("commit-tree", tree, *(["-p", parent] if parent else []), data=b"snapshot\n")
                .decode()
                .strip()
            )

        root = commit(base)
        out = git(
            "merge-tree",
            "--write-tree",
            "--name-only",
            "-z",
            commit(a, root),
            commit(b, root),
            merge=True,
        )
        files = out.partition(b"\0")[2].split(b"\0\0", 1)[0]
        return {k.decode() for k in files.split(b"\0") if k}


def risk(k, base, a, b):
    if not base or not a or not b or b"\0" in base or len(base) > 800000:
        return 1, ""

    def ranges(v):
        return [
            (i, j)
            for op, i, j, _, _ in difflib.SequenceMatcher(
                None, base.splitlines(), v.splitlines()
            ).get_opcodes()
            if op != "equal"
        ]

    left, right = ranges(a), ranges(b)
    if any((i == u or max(i, u) < min(j, v)) for i, j in left for u, v in right):
        return 3, ""
    if k.endswith(".py"):
        try:
            for fn in ast.walk(ast.parse(base.decode("utf-8-sig"))):
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and all(
                    any(i < fn.end_lineno and j >= fn.lineno for i, j in group)
                    for group in (left, right)
                ):
                    return 2, fn.name
        except (UnicodeError, SyntaxError, RecursionError, ValueError):
            pass
    return 1, ""


def merge_bytes(t, k):
    """Only normalize a working file when Git confirms exactly that clean conversion."""
    oid = t.disk.get(k)
    if not oid or (k not in t.unstaged and k not in t.new):
        return blob(t, k, oid)
    raw = read_disk(t.path, k)
    if gitsha(raw) != oid:
        raise ValueError("文件在核对后发生变化")
    if b"\r\n" not in raw:
        return raw
    # Do not run project-specific external clean filters in a read-only simulation.
    attr = run(t.path, "check-attr", "-z", "filter", "--", k, raw=True).split(b"\0")
    if len(attr) != 4 or attr[2] not in (b"unspecified", b"unset"):
        raise ValueError("自定义过滤器需要单独核实")
    expected = run(t.path, "hash-object", "--path=" + k, "--stdin", data=raw)
    if expected == oid:
        return raw
    lf = raw.replace(b"\r\n", b"\n")
    if gitsha(lf) == expected:
        return lf
    raise ValueError("无法验证 Git 文本转换")


def compare(a, b):
    if a.issues or b.issues:
        raise ValueError("目录未完成扫描")
    bases = run(a.path, "merge-base", "--all", a.head, b.head).splitlines()
    if len(bases) != 1:
        raise ValueError("共同基线不唯一")
    parent = inventory(a.path, bases[0])
    keys = sorted(changes(parent, a.disk).keys() & changes(parent, b.disk).keys())
    paths = [k for k in keys if a.disk.get(k) != b.disk.get(k)]
    detail = {}
    if paths:
        snapshots = [{}, {}, {}]
        pending = []
        for k in paths:
            try:
                buffers = [blob(a, k, parent.get(k)), merge_bytes(a, k), merge_bytes(b, k)]
                if any(len(x) > 4_000_000 for x in buffers):
                    raise ValueError("大文件")
                values = [
                    buf if k in source else None
                    for source, buf in zip((parent, a.disk, b.disk), buffers)
                ]
                if len(set(values)) < 3:
                    continue
                for dest, source, buf in zip(snapshots, (parent, a.disk, b.disk), buffers):
                    if k in source:
                        dest[k] = buf
                detail[k] = risk(k, *buffers)
            except (OSError, ValueError) as exc:
                pending.append((k, str(exc)))
        if detail:
            for k in simulate(*snapshots):
                detail[k] = (4, detail.get(k, (1, ""))[1])
        for k, reason in pending:
            detail[k] = (-1, reason)
    return dict(
        base=bases[0],
        paths=detail,
        level=max([0] + [r[0] for r in detail.values()]),
        note="部分文件待核实" if any(x[0] < 0 for x in detail.values()) else "",
    )


class Monitor:
    def __init__(self):
        self.cache = {}

    def check(self, tasks, res, force=False, now=None):
        now = time.monotonic() if now is None else now
        live = {}
        for t in tasks:
            t.comparisons = []
        for a, b in itertools.combinations(sorted(tasks, key=lambda x: x.id), 2):
            # Different creation bases can hide inherited changes. Compare against
            # the pair's actual merge base before filtering out unrelated peers.
            pair = a.id, b.id
            trigger = fingerprint(
                [
                    a.head,
                    b.head,
                    (res.main or {}).get("sha"),
                    a.remote.get("pr"),
                    b.remote.get("pr"),
                    a.related,
                    b.related,
                    a.issues,
                    b.issues,
                ]
            )
            dirty = fingerprint(
                [
                    {
                        k: (t.disk.get(k), k in t.unstaged or k in t.new)
                        for k in t.staged.keys() | t.unstaged.keys() | t.new.keys()
                    }
                    for t in (a, b)
                ]
            )
            prev = self.cache.get(pair)
            stamp = now
            result = None
            if prev and not force and prev[0] == trigger:
                if prev[1] == dirty:
                    stamp, result = prev[2], prev[3]
                if result is None and now - stamp < 60:
                    live[pair] = (trigger, dirty, stamp, None)
                    result = dict(level=0, note="等修改停止 60 秒后复核", paths={})
            if result is None:
                try:
                    result = compare(a, b)
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    result = dict(level=0, note="待核实 · " + str(exc), paths={})
            if pair not in live and not result["note"]:
                live[pair] = (trigger, dirty, stamp, result)
            if not result["note"] and not result["paths"] and not set(a.scope) & set(b.scope):
                continue
            for t, other in ((a, b), (b, a)):
                t.comparisons.append(dict(result, peer=other.id, title=other.name))
        self.cache = live
