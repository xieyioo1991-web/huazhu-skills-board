"""Read-only Git worktree inventory. Personal annotations are kept outside repositories."""

from __future__ import annotations

import concurrent.futures as cf
import json
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from engine import changes, diff_text, fingerprint
from local import Repo, Side, git, history_anchor
from upstream import HOME, gitsha, safe_path
from versions import label, version

OID = re.compile(r"[0-9a-f]{40}")


def run(root, *args, raw=False, data=None):
    out = git(root, "--no-replace-objects", *args, raw=raw, data=data)
    if out is None:
        raise ValueError("Git 无法读取 " + args[0] + "，请检查本地对象和目录是否完整")
    return out


def split0(raw):
    return [s.decode("utf8", "surrogateescape") for s in raw.split(b"\0") if s]


def skill(path):
    parts = path.split("/")
    if len(parts) < 3 or parts[0] != "skills":
        return ""
    return "/".join(parts[1:4]) if len(parts) > 4 and parts[2] == "extensions" else parts[1]


def worklist(root):
    """Only worktrees registered in the selected dev repo. Never search sibling directories."""
    records = run(root, "worktree", "list", "--porcelain", "-z", raw=True)
    if not records.startswith(b"worktree "):
        raise ValueError("Git 工作树清单不完整")
    out = []
    for chunk in records.rstrip(b"\0").split(b"\0\0")[1:]:
        info = {k.split(" ", 1)[0]: k.partition(" ")[2] for k in split0(chunk)}
        if not info.get("worktree"):
            raise ValueError("工作树路径未知")
        info["branch"] = info.get("branch", "").removeprefix("refs/heads/")
        out.append(info)
    return out


def task_id(root, path, branch):
    return fingerprint([str(root.resolve()).casefold(), str(path.resolve()).casefold(), branch])[:28]


def reflog(path, ref):
    raw = git(path, "reflog", "show", "--date=unix", "--format=%H|%gD|%gs", ref) or ""
    return [
        (m[1], int(m[2]), m[3])
        for m in re.finditer(r"(?m)^([a-f0-9]{40})\|[^\n]*?@\{(\d+)\}\|(.*)$", raw)
    ]


def creation(path, branch):
    log = reflog(path, "HEAD")
    birth = log[-1] if log and not log[-1][2] else None
    branchlog = reflog(path, "refs/heads/" + branch) if branch else []
    init = branchlog[-1] if branchlog and branchlog[-1][2].startswith("branch: Created from ") else None
    if birth:
        return birth[0], birth[1], log
    if init and any(sha == init[0] and when == init[1] for sha, when, _ in log):
        return init[0], init[1], log
    return "", 0, log


@lru_cache(maxsize=128)
def inventory(root, sha):
    if not OID.fullmatch(sha):
        raise ValueError("未核实提交")
    files = {}
    for line in split0(run(root, "ls-tree", "-r", "-z", sha, raw=True)):
        meta, _, name = line.partition("\t")
        mode, kind, oid = meta.split()
        files[name] = oid
    return files


def read_disk(path, k):
    if not safe_path(k):
        raise ValueError("路径不安全")
    p = path / k
    if not p.resolve(strict=True).is_relative_to(path.resolve()) or p.is_symlink() or not p.is_file():
        raise ValueError("链接或非常规文件未读取")
    return p.read_bytes()


def blob(t, k, oid):
    if not oid:
        return b""
    if t.disk.get(k) == oid:
        try:
            b = read_disk(t.path, k)
            if gitsha(b) == oid:
                return b
        except (OSError, ValueError):
            pass
    return run(t.path, "cat-file", "blob", oid, raw=True)


def commit_changes(t, c):
    before = inventory(t.path, c["parent"]) if c["parent"] else {}
    after = inventory(t.path, c["sha"])
    return before, after, changes(before, after)


def commits_since(path, base, head, log):
    if not base or base == head:
        return []
    mine = {
        sha
        for sha, _, action in log
        if action.startswith(("commit", "cherry-pick", "rebase (pick)", "rebase (finish)"))
    }
    imported = {sha for sha, _, action in log if "Fast-forward" in action}
    items = []
    for line in run(
        path, "log", "--topo-order", "--format=%H%x09%P%x09%ct%x09%an%x09%s", base + ".." + head
    ).splitlines():
        h, par, dt, author, title = line.split("\t", 4)
        kind = (
            "合并"
            if " " in par
            else "本树提交"
            if h in mine
            else "引入"
            if h in imported
            else "关联提交"
        )
        items.append(
            dict(sha=h, parent=par.split(" ")[0], time=int(dt), author=author, title=title, kind=kind)
        )
    return items


@dataclass
class Task:
    id: str
    path: Path
    branch: str
    head: str
    base: str = ""
    birth: int = 0
    updated: int = 0
    base_source: str = ""
    scope: list = field(default_factory=list)
    commits: list = field(default_factory=list)
    previous: dict = field(default_factory=dict)
    tracked: dict = field(default_factory=dict)
    index: dict = field(default_factory=dict)
    disk: dict = field(default_factory=dict)
    staged: dict = field(default_factory=dict)
    unstaged: dict = field(default_factory=dict)
    new: dict = field(default_factory=dict)
    delta: dict = field(default_factory=dict)
    versions: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)
    inferred: str = ""
    evidence: str = ""
    notes: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    comparisons: list = field(default_factory=list)
    remote: dict = field(default_factory=dict)
    behind: str = "待核实"
    locked: bool = False
    archived: bool = False

    @property
    def name(self):
        return (
            self.meta.get("alias")
            or self.meta.get("title")
            or self.meta.get("ai")
            or self.inferred
            or self.path.name
        )

    @property
    def source(self):
        return (
            "手动命名"
            if self.meta.get("alias")
            else "任务登记"
            if self.meta.get("title")
            else "AI 推断"
            if self.meta.get("ai")
            else self.evidence
        )

    @property
    def dirty(self):
        return len(self.staged.keys() | self.unstaged.keys() | self.new.keys())

    @property
    def short(self):
        return "、".join(label(s) for s in self.scope) or "未归类"

    @property
    def own(self):
        return sum(c["kind"] == "本树提交" for c in self.commits)

    @property
    def level(self):
        return max((x["level"] for x in self.comparisons), default=0)

    @property
    def state(self):
        pr = self.remote.get("pr", {})
        if self.archived:
            return self.meta.get("outcome", "已移除 · 待核实")
        if self.issues:
            return "待核实"
        if self.remote.get("merged") and self.commits:
            if self.dirty:
                return "合并后有修改"
            return "已合并 · 待核查清理"
        if pr.get("state") == "open":
            if pr.get("conflict") == "有冲突" or pr.get("checks") == "失败":
                return "PR 需处理"
            if not self.remote.get("prnum"):
                return "PR 与本树有差异"
            return "PR 待合并"
        if pr.get("merged") and self.commits:
            return "PR 已合并 · 本树待核实"
        if pr.get("state") == "closed":
            return "PR 已关闭"
        if self.dirty:
            return "有未提交修改"
        if self.remote.get("pushed") == "已推送":
            return "已推送"
        if self.commits:
            return "已提交 · 未推送" if self.remote.get("pushed") == "未推送" else "已提交"
        return "暂无改动" if self.base else "基线待核实"


def detect_name(t):
    """Titles are hints. Keep the provenance, never infer task ownership from the branch name."""
    title = ""
    for k in sorted(t.delta):
        if k.endswith("/SKILL.md") and k in t.disk and (k in t.staged or k in t.unstaged or not t.own):
            try:
                text = read_disk(t.path, k)[:28000].decode("utf8", "replace")
            except (OSError, ValueError):
                continue
            v = t.versions.get(skill(k))
            if v and v not in ("未标版", "未独立标版"):
                for line in text.splitlines():
                    if not line.startswith(v):
                        continue
                    detail = line[len(v) :].lstrip(" 版：:·-").strip()
                    if len(detail) > 6:
                        title = detail.split("。")[0]
                        t.notes.append(detail[:420])
                        break
            if title:
                break
    first = next((c for c in t.commits if c["kind"] == "本树提交"), None)
    if not title and first:
        title = re.sub(r"^(?:\w+\([^)]+\)|[^：:]{1,40})[：:]\s*", "", first["title"])
        title = re.sub(r"\s+\d+\.\d+\.\d+$", "", title)
        t.evidence = "提交说明"
    elif title:
        t.evidence = "版本说明"
    if not title:
        pr = t.remote.get("pr") or {}
        title = pr.get("title", "")
        if title:
            t.evidence = "PR 标题"
    filenames = [
        Path(k).stem
        for k in t.delta
        if k.endswith((".py", ".cs", ".ps1", ".js", ".cpp")) and not Path(k).stem.startswith("test_")
    ]
    if not title:
        title = "、".join(sorted(set(filenames))[:3]) or t.branch.partition("/")[2] or t.path.name
        t.evidence = "本机推断"
    if len(title) > 35 and "“" in title:
        words = re.findall("“([^”]{2,16})”", title)
        if words:
            title = "、".join(dict.fromkeys(words))
    if len(title) > 32 and t.evidence == "版本说明":
        title = re.split("[，；。]", title)[0] or title
    t.inferred = title[:110]


def diff_sources(t, kind, res=None, other=None):
    """Full snapshots, limited to this task's skill scope. Files outside skills are opt-in by change."""
    if kind == "base":
        if not t.base:
            raise ValueError("无法证明创建基线，请在任务登记中提供创建提交。")
        return t.previous, t.disk
    if kind == "head":
        return t.tracked, t.disk
    if kind == "peer":
        if not other or other.issues:
            raise ValueError("对方工作树不可读")
        left = other.disk
    elif kind == "github":
        if not res.main or res.error:
            raise ValueError("线上快照待核实，请联网刷新后再试")
        left = {"skills/" + k: v[0] for k, v in res.main["files"].items()}
    elif kind == "dev":
        if res.repos[0].err:
            raise ValueError("开发目录不可读")
        left = {}
        for row in res.rows:
            side = row.sides[0]
            if side.errors and row.key in t.scope:
                raise ValueError("开发目录有文件读取异常")
            if side.present:
                left.update({"skills/" + row.key + "/" + k: h for k, h in side.worktree_files.items()})
        if any(s not in {r.key for r in res.rows if r.sides[0].present} for s in t.scope):
            raise ValueError("该技能在开发主目录中未检出，不能逐文件比较")
    else:
        raise ValueError("未知基准")

    def pick(files):
        return {
            p: h
            for p, h in files.items()
            if skill(p) in t.scope or (not skill(p) and p in t.delta and kind == "peer")
        }

    return pick(left), pick(t.disk)


def text_diff(t, k, a, b, res=None, kind="", other=None):
    # Only server-owned blob IDs may be requested from the server.
    def src(files, isleft):
        oid = files.get(k)
        if not oid:
            return Side(mode="head")
        path = None
        if isleft and kind == "dev":
            path = res.repos[0].root.parent
        elif isleft and kind == "peer":
            path = other.path
        elif (not isleft and t.disk.get(k) == oid) or (isleft and kind == "disk"):
            path = t.path
        size = {}
        if path:
            try:
                size[k] = (path / k).stat().st_size
            except OSError:
                pass
        elif isleft and kind == "github":
            size[k] = res.main["files"][k[7:]][1]
        else:
            n = git(t.path, "cat-file", "-s", oid)
            if n and n.isdigit():
                size[k] = int(n)
        return Side(
            path=path,
            files={k: oid},
            size=size,
            mode="official" if isleft and kind == "github" else "head",
        )

    return diff_text(src(a, True), src(b, False), k, Repo(root=t.path / "skills", head=t.head))


def connection():
    HOME.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(HOME / "tasks.db", timeout=6)
    db.execute(
        "CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, repo TEXT, metadata TEXT, snapshot TEXT, removed INTEGER DEFAULT 0)"
    )
    return db


def repo_key(root):
    return fingerprint(str(root.resolve()).casefold())


def annotate(root, t, fields):
    # Readers, the GUI and the command line can overlap. Update only edited fields.
    with closing(connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT metadata FROM tasks WHERE id=?", (t.id,)).fetchone()
        meta = (json.loads(row[0]) if row else {}) | fields
        db.execute(
            """INSERT INTO tasks(id,repo,metadata,snapshot) VALUES(?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET metadata=excluded.metadata""",
            (t.id, repo_key(root), json.dumps(meta), json.dumps(summary(t))),
        )
        t.meta = meta


def summary(t):
    return dict(
        path=str(t.path),
        branch=t.branch,
        head=t.head,
        birth=t.birth,
        updated=t.updated,
        inferred=t.inferred,
        evidence=t.evidence,
        scope=t.scope,
        versions=t.versions,
        base=t.base,
        base_source=t.base_source,
        remote=t.remote,
        commits=t.commits,
    )


def records(root):
    with closing(connection()) as db:
        return {
            key: (json.loads(meta), json.loads(item), removed)
            for key, meta, item, removed in db.execute(
                "SELECT id,metadata,snapshot,removed FROM tasks WHERE repo=?", (repo_key(root),)
            )
        }


def register(argv):
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("--register", type=Path, required=True)
    for name in ("title", "goal", "base", "outcome"):
        p.add_argument("--" + name)
    p.add_argument("--pr", type=int)
    p.add_argument("--skill", action="append")
    args = p.parse_args(argv)
    path = args.register.resolve(strict=True)
    root = Path(run(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent.resolve()
    info = next((i for i in worklist(root) if Path(i["worktree"]).resolve() == path), None)
    if not info:
        raise ValueError("仅支持登记开发仓库的附属工作树")
    t = identity(root, info)
    fields = {k: v for k, v in vars(args).items() if k != "register" and v is not None}
    if args.skill and any(
        not re.fullmatch(r"[\w.-]+(?:/extensions/[\w.-]+)?", s) or not safe_path(s) for s in args.skill
    ):
        raise ValueError("请填写技能目录名")
    t.meta = records(root).get(t.id, ({},))[0] | fields
    t.scope = sorted(set(t.meta.get("skill", [])))
    if args.base:
        if (
            not OID.fullmatch(args.base)
            or (t.base and t.base != args.base)
            or git(path, "cat-file", "-t", args.base) != "commit"
        ):
            raise ValueError("登记的创建基线无法确认")
    if args.pr is not None and args.pr < 1:
        raise ValueError("PR 编号无效")
    if args.outcome and args.outcome not in ("已合并", "已放弃", "待核实"):
        raise ValueError("未知任务结论")
    if not t.base and args.base:
        t.base = args.base
    if not t.base:
        t.base_source = ""
    # A short-lived task may disappear between two dashboard scans.
    if t.base and (args.pr or args.outcome):
        t.commits = commits_since(path, t.base, t.head, t._log)
        inspect_files(t)
        detect_name(t)
    t.updated = int(time.time())
    annotate(root, t, fields)
    if args.pr or args.outcome:
        with closing(connection()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = json.loads(
                db.execute("SELECT snapshot FROM tasks WHERE id=?", (t.id,)).fetchone()[0]
            )
            if t.head == prior.get("head"):
                t.remote = prior.get("remote", {})
                if prior.get("commits"):
                    t.commits = prior["commits"]
            db.execute("UPDATE tasks SET snapshot=? WHERE id=?", (json.dumps(summary(t)), t.id))
    return 0


def identity(root, info):
    path = Path(info["worktree"]).resolve()
    branch = info["branch"]
    t = Task(task_id(root, path, branch), path, branch, info.get("HEAD", ""), locked="locked" in info)
    if "prunable" in info or not (path / ".git").is_file():
        t.issues.append("目录不可用，Git 仍保留登记")
        return t
    if (
        Path(run(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
        != (root / ".git").resolve()
    ):
        raise ValueError("目录已指向另一仓库")
    t.base, t.birth, log = creation(path, branch)
    t.base_source = "创建记录" if t.base else ""
    t._log = log
    if t.birth:
        t.id = fingerprint([t.id, t.birth, t.base])[:28]
    return t


def inspect_files(t):
    status = split0(
        run(t.path, "status", "--porcelain=v1", "--no-renames", "--untracked-files=all", "-z", raw=True)
    )
    t.tracked = inventory(t.path, t.head)
    t.previous = inventory(t.path, t.base) if t.base else t.tracked
    t.index = t.tracked.copy()
    if any(line[0] not in " ?" for line in status):
        t.index = {}
        for item in split0(run(t.path, "ls-files", "--stage", "-z", raw=True)):
            meta, _, k = item.partition("\t")
            mode, oid, stage = meta.split()
            if stage != "0":
                if "存在未解决的 Git 冲突" not in t.issues:
                    t.issues.append("存在未解决的 Git 冲突")
            else:
                t.index[k] = oid
    t.disk = t.index.copy()
    for row in status:
        x, y, k = row[0], row[1], row[3:]
        if not safe_path(k):
            t.issues.append("存在不可读路径")
            continue
        try:
            p = t.path / k
            if y == "D" or x == "D" and y == " ":
                t.disk.pop(k, None)
            else:
                t.updated = max(t.updated, int(p.stat().st_mtime))
                if y != " ":
                    t.disk[k] = gitsha(read_disk(t.path, k))
                    if x == "?":
                        t.new[k] = "新增"
        except (OSError, ValueError):
            t.issues.append("读取异常 · " + k)
    t.staged = changes(t.tracked, t.index)
    t.unstaged = {k: v for k, v in changes(t.index, t.disk).items() if k not in t.new}
    t.delta = changes(t.previous, t.disk)
    paths = set(t.new) | set(t.unstaged) | set(t.staged)
    for c in t.commits:
        if c["kind"] == "本树提交":
            paths.update(commit_changes(t, c)[2])
    if not paths:
        paths.update(t.delta)
    t.scope = sorted({skill(k) for k in paths if skill(k)} | set(t.meta.get("skill", [])))
    for n in t.scope:

        def get(rel):
            k = "skills/" + n + "/" + rel
            return blob(t, k, t.disk.get(k))

        try:
            t.versions[n] = version(n, get)[0]
        except (OSError, ValueError):
            t.versions[n] = "待核实"
    if not t.issues and run(t.path, "rev-parse", "HEAD") != t.head:
        raise ValueError("扫描期间 HEAD 变化，请刷新")


@lru_cache(maxsize=4096)
def ancestor(path, h, tip):
    if not h or not tip or not OID.fullmatch(h) or not OID.fullmatch(tip):
        return None
    if h == tip:
        return True
    m = git(path, "--no-replace-objects", "merge-base", h, tip)
    return m == h if m else None


def publication(t, res):
    main = res.main or {}
    tip = main.get("sha") if not res.error else ""
    pulls = res.pulls or {}
    ok = not res.prerror and not res.error and bool(tip) and pulls.get("ref") == tip
    if tip:
        n = git(
            t.path, "--no-replace-objects", "rev-list", "--left-right", "--count", t.head + "..." + tip
        )
        if n:
            a, b = n.split()
            t.behind = f"领先 {a}  ·  落后 {b}"
        else:
            anchor = history_anchor(t.path, main)
            if anchor and ancestor(t.path, anchor, t.head):
                gap = main.get("lineage", [tip]).index(anchor)
                t.behind = f"主干新增 {gap} 次 · 领先待核实"
    prs = (pulls.get("items", []) + pulls.get("closed", [])) if ok else []

    def match(p):
        return (t.commits and p.get("sha") == t.head) or (
            t.branch
            and p.get("branch") == t.branch
            and (p.get("state") == "open" or any(c["sha"] == p.get("sha") for c in t.commits))
        )

    pr = next((p for p in prs if t.meta.get("pr") == p["num"]), None) or next(
        (p for p in prs if match(p)), {}
    )
    if pr:
        t.remote["pr"] = pr
    branches = pulls.get("branches") if ok else None
    deployed = {r.key: r.sides[1] for r in res.rows}

    def status(h):
        inpr = ancestor(t.path, h, pr.get("sha"))
        direct = bool(tip and h in main.get("lineage", [])) or ancestor(t.path, h, tip)
        merged = direct or (
            pr.get("merged")
            and inpr
            and (
                pr.get("merge_sha") in main.get("lineage", [])
                or ancestor(t.path, pr.get("merge_sha"), tip)
            )
        )
        published = ancestor(t.path, h, branches.get(t.branch)) if branches else None
        pushed = "待核实"
        if inpr or merged or published:
            pushed = "已推送"
        elif t.branch and branches is not None and (t.branch not in branches or published is False):
            pushed = "未推送"
        return dict(
            pushed=pushed,
            prnum=pr.get("num") if inpr else None,
            merged=bool(merged),
            main="已入主干"
            if direct
            else "PR 已合入"
            if merged
            else "未见合入"
            if direct is False
            else "待核实",
        )

    t.remote.update(status(t.head))
    if not t.commits:
        t.remote.update(merged=False, pushed="尚无任务提交" if t.base else "待核实")
    t.remote["verified"] = ok
    for c in t.commits:
        c.update(status(c["sha"]))
        c["run"] = "待核实"
        if c["kind"] == "合并":
            c["run"] = "合并记录"
            continue
        _, files, changed = commit_changes(t, c)
        check = [k for k in changed if skill(k)]
        if not check:
            c["run"] = "无技能文件"
            continue
        if all(
            skill(k) in deployed and deployed[skill(k)].present and not deployed[skill(k)].errors
            for k in check
        ):

            def same(k):
                s = skill(k)
                return deployed[s].worktree_files.get(k[len(s) + 8 :]) == files.get(k)

            c["run"] = "运行内容一致" if all(map(same, check)) else "运行内容不同"
        elif all(skill(k) not in deployed or not deployed[skill(k)].present for k in check):
            c["run"] = "运行未检出"


def inspect(root, info, saved, res):
    try:
        t = identity(root, info)
        if t.issues:
            old = next(
                (
                    k
                    for k, (_, v, rem) in saved.items()
                    if v["path"] == str(t.path) and v["branch"] == t.branch and not rem
                ),
                None,
            )
            if old:
                t.id = old
            return t
        t.meta = saved.get(t.id, ({},))[0]
        if not t.base and t.meta.get("base"):
            t.base = t.meta["base"]
            t.base_source = "任务登记"
        t.updated = t._log[0][1] if t._log else t.birth
        t.commits = commits_since(t.path, t.base, t.head, t._log)
        inspect_files(t)
        publication(t, res)
        detect_name(t)
    except (ValueError, OSError, RuntimeError) as exc:
        if "t" not in locals():
            path = Path(info["worktree"])
            t = Task(task_id(root, path, info["branch"]), path, info["branch"], info.get("HEAD", ""))
        t.issues.append(str(exc))
    return t


def released(root, t, res):
    """Only use evidence from the actual merged commit for the release version."""
    pr = t.remote.get("pr", {})
    h = pr.get("merge_sha")
    if not pr.get("merged") or not h or t.remote.get("released") or not OID.fullmatch(h):
        return
    out = {}
    if res.main and h == res.main.get("sha"):
        out = {n: res.main["versions"][n][0] for n in t.scope if n in res.main["versions"]}
    else:
        try:
            files = inventory(root, h)
            for name in t.scope:

                def get(k):
                    oid = files.get("skills/" + name + "/" + k)
                    return run(root, "cat-file", "blob", oid, raw=True) if oid else b""

                v = version(name, get)[0]
                if v != "缺少入口":
                    out[name] = v
        except ValueError:
            pass
    if out:
        t.remote["released"] = out


def remember(root, tasks, saved, res):
    seen = {t.id for t in tasks}
    complete = not any(t.issues for t in tasks)
    history = []
    with closing(connection()) as db, db:
        for t in tasks:
            if t.issues:
                continue
            released(root, t, res)
            data = summary(t)
            old = saved.get(t.id, ({}, {}))[1]
            if (
                not t.remote.get("verified")
                and old.get("remote", {}).get("pr")
                and t.head == old.get("head")
            ):
                data["remote"] = old["remote"]
            if data == old and not saved[t.id][2]:
                continue
            db.execute(
                """INSERT INTO tasks(id,repo,metadata,snapshot) VALUES(?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET snapshot=excluded.snapshot,removed=0""",
                (t.id, repo_key(root), "{}", json.dumps(data)),
            )
        for key, (meta, s, stamp) in saved.items():
            if key in seen:
                continue
            if not stamp:
                if not complete:
                    continue
                stamp = int(time.time())
                db.execute("UPDATE tasks SET removed=? WHERE id=?", (stamp, key))
            t = Task(
                key,
                **(s | dict(path=Path(s["path"]), remote=s.get("remote", {}).copy())),
                meta=meta,
                archived=True,
            )
            t.removed = stamp
            pr = t.remote.get("pr", {})
            num = meta.get("pr") or pr.get("num")
            if not res.prerror and num:
                current = next(
                    (p for p in (res.pulls or {}).get("closed", []) if p["num"] == num), None
                )
                if current and current != pr:
                    t.remote["pr"] = pr = current
            released(root, t, res)
            if summary(t) != s:
                db.execute("UPDATE tasks SET snapshot=? WHERE id=?", (json.dumps(summary(t)), key))
            if t.remote.get("merged") or (pr.get("merged") and pr.get("sha") == t.head):
                t.meta["outcome"] = "已合并"
            history.append(t)
    return sorted(history, key=lambda t: (not t.meta.get("star"), -t.removed))


def scan_tasks(res):
    repo = res.repos[0]
    if not repo.root or repo.err:
        raise ValueError("请先检查开发目录")
    root = repo.root.parent
    if not (root / ".git").exists():
        raise ValueError("开发端是普通目录，无法列出 Git 工作树")
    listing = worklist(root)
    saved = records(root)
    with cf.ThreadPoolExecutor(4) as pool:
        tasks = list(pool.map(lambda i: inspect(root, i, saved, res), listing))
    hist = remember(root, tasks, saved, res)
    return sorted(tasks, key=lambda t: (not t.meta.get("star"), -t.updated, t.id)), hist
