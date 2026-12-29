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


class GitFiles(dict):
    """Object IDs with per-path mode and provenance, including projected sparse files."""

    def __init__(self, source=None):
        super().__init__(source or {})
        self.modes = getattr(source, "modes", {}).copy()
        self.on_disk = getattr(source, "on_disk", set()).copy()

    def copy(self):
        return GitFiles(self)

    def select(self, keys):
        out = GitFiles({k: self[k] for k in keys})
        out.modes = {k: self.modes[k] for k in keys if k in self.modes}
        out.on_disk = self.on_disk.intersection(keys)
        return out


def mode_diff(left, right, k):
    a = getattr(left, "modes", {}).get(k)
    b = getattr(right, "modes", {}).get(k)
    if k in left and k in right and a and b and a != b:
        return f"Git 文件模式    {a} → {b}"
    return ""


def file_changes(left, right):
    out = changes(left, right)
    if isinstance(left, GitFiles) and isinstance(right, GitFiles):
        for k in left.modes.keys() & right.modes.keys():
            if left.modes[k] != right.modes[k] and k in left and k in right:
                out[k] = "修改 · 文件模式" if k in out else "文件模式"
    return dict(sorted(out.items()))


@lru_cache(maxsize=128)
def inventory(root, sha):
    if not OID.fullmatch(sha):
        raise ValueError("未核实提交")
    files = GitFiles()
    for line in split0(run(root, "ls-tree", "-r", "-z", sha, raw=True)):
        meta, _, name = line.partition("\t")
        mode, kind, oid = meta.split()
        files[name] = oid
        files.modes[name] = mode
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
    return before, after, file_changes(before, after)


def commits_since(path, base, head, log):
    if not base or base == head:
        return []
    mine = {
        sha for sha, _, action in log if action.startswith(("commit", "cherry-pick", "rebase (pick)"))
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
    # Rebuild indirect links from the current PR snapshot, never from registration or history.
    related: list = field(default_factory=list)
    cached_prs: list = field(default_factory=list)  # Display only, never in summary() or open_prs.
    behind: str = "待核实"
    locked: bool = False
    archived: bool = False
    instance: str = ""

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
    def open_prs(self):
        direct = self.remote.get("pr", {})
        return ([direct] if direct.get("state") == "open" else []) + self.related

    @property
    def display_pr(self):
        opened = self.open_prs or self.cached_prs
        return opened[0] if opened else self.remote.get("pr", {})

    @property
    def task_evidence(self):
        """An imported HEAD can be in main even though this task has never been published."""
        pr = self.remote.get("pr", {})
        bound = pr.get("num") is not None and (
            self.meta.get("pr") == pr["num"] or (self.branch and self.branch == pr.get("branch"))
        )
        return bool(self.own or (bound and pr.get("sha") == self.head and self.commits))

    @property
    def level(self):
        return max((x["level"] for x in self.comparisons), default=0)

    @property
    def state(self):
        pr = self.remote.get("pr", {})
        if self.archived:
            return self.meta.get("outcome") or (
                "已合并" if self.remote.get("archived_merged") else "已移除 · 待核实"
            )
        if self.issues:
            return "待核实"
        if self.remote.get("merged") and self.task_evidence:
            if self.dirty:
                return "合并后有修改"
            return "已合并 · 待核查清理"
        if pr.get("state") == "open":
            if pr.get("conflict") == "有冲突" or pr.get("checks") == "失败":
                return "PR 需处理"
            if not self.remote.get("prnum"):
                return "PR 与本树有差异"
            return "PR 待合并"
        if self.related:
            if self.dirty:
                return "有未提交修改"
            return "已被其他任务包含" if self.related[0]["full"] else "部分提交已被包含"
        if pr.get("merged") and self.task_evidence:
            return "PR 已合并 · 本树待核实"
        if pr.get("state") == "closed":
            return "PR 已关闭"
        if self.dirty:
            return "有未提交修改"
        if self.commits and not self.task_evidence:
            return "仅引入提交" if all(c["kind"] == "引入" for c in self.commits) else "提交归属待核实"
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
        keys = [
            p
            for p in files
            if skill(p) in t.scope or (not skill(p) and p in t.delta and kind == "peer")
        ]
        return files.select(keys) if isinstance(files, GitFiles) else {k: files[k] for k in keys}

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
        elif k in getattr(files, "on_disk", ()):
            path = other.path if isleft and kind == "peer" else t.path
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

    mode = mode_diff(a, b, k)
    if mode and a.get(k) == b.get(k):
        return mode + "\n\n文件内容未变。"
    diff = diff_text(src(a, True), src(b, False), k, Repo(root=t.path / "skills", head=t.head))
    return mode + "\n\n" + diff if mode else diff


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
        instance=t.instance,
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
    saved = records(root)
    t = identity(root, info, saved)
    if t.issues:
        raise ValueError(t.issues[0])
    fields = {k: v for k, v in vars(args).items() if k != "register" and v is not None}
    if args.skill and any(
        not re.fullmatch(r"[\w.-]+(?:/extensions/[\w.-]+)?", s) or not safe_path(s) for s in args.skill
    ):
        raise ValueError("请填写技能目录名")
    t.meta = t.meta | fields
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
        read_commits(t, saved)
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


def worktree_instance(admin):
    """The Git administrative directory survives a branch rename, detach, and reflog expiry."""
    stat = admin.stat()
    born = getattr(stat, "st_birthtime_ns", None)
    # On systems without birth time, the gitdir pointer is created by 'worktree add'.
    if born is None:
        born = (admin / "gitdir").stat().st_mtime_ns
    return fingerprint([admin.name, stat.st_dev, stat.st_ino, born])


def identity(root, info, saved):
    path = Path(info["worktree"]).resolve()
    branch = info["branch"]
    t = Task(task_id(root, path, branch), path, branch, info.get("HEAD", ""), locked="locked" in info)
    existing = [(key, data) for key, (_, data, removed) in saved.items() if not removed]
    at_path = [(key, data) for key, data in existing if Path(data["path"]) == path]
    if "prunable" in info or not (path / ".git").is_file():
        if len(at_path) == 1:
            t.id = at_path[0][0]
            t.meta = saved[t.id][0]
        t.issues.append("目录不可用，Git 仍保留登记")
        return t
    common, admin = run(
        path, "rev-parse", "--path-format=absolute", "--git-common-dir", "--git-dir"
    ).splitlines()
    if Path(common).resolve() != (root / ".git").resolve():
        raise ValueError("目录已指向另一仓库")
    t.instance = worktree_instance(Path(admin))
    t.base, t.birth, log = creation(path, branch)
    t.base_source = "创建记录" if t.base else ""
    t._log = log
    matches = [(key, data) for key, data in existing if data.get("instance") == t.instance]
    if not matches:
        # Upgrade pre-instance snapshots in place only if their creation evidence agrees.
        matches = [
            (key, data)
            for key, data in at_path
            if not data.get("instance")
            and (
                (t.birth and t.birth == data.get("birth") and t.base == data.get("base"))
                or (not t.birth and t.head == data.get("head") and t.branch == data.get("branch"))
            )
        ]
    if len(matches) > 1:
        raise ValueError("有多条工作树登记记录，归属待核实")
    if matches:
        t.id, prior = matches[0]
        t.meta = saved[t.id][0]
        t.birth = prior.get("birth") or t.birth
        if t.meta.get("base"):
            t.base, t.base_source = t.meta["base"], "任务登记"
        elif prior.get("base"):
            t.base, t.base_source = prior["base"], prior.get("base_source") or "已记录的基线"
    else:
        t.id = fingerprint([repo_key(root), t.instance])[:28]
        while t.id in saved:
            t.id = fingerprint([t.id, saved[t.id][2]])[:28]
    return t


def read_commits(t, saved):
    t.commits = commits_since(t.path, t.base, t.head, t._log)
    prior = saved.get(t.id, ({}, {}))[1]
    kinds = {c["sha"]: c["kind"] for c in prior.get("commits", [])}
    for c in t.commits:
        if c["kind"] == "关联提交" and c["sha"] in kinds:
            c["kind"] = kinds[c["sha"]]


def inspect_files(t):
    status = split0(
        run(t.path, "status", "--porcelain=v1", "--no-renames", "--untracked-files=all", "-z", raw=True)
    )
    t.tracked = inventory(t.path, t.head)
    t.previous = inventory(t.path, t.base) if t.base else t.tracked
    t.index = t.tracked.copy()
    if any(line[0] not in " ?" for line in status):
        t.index = GitFiles()
        for item in split0(run(t.path, "ls-files", "--stage", "-z", raw=True)):
            meta, _, k = item.partition("\t")
            mode, oid, stage = meta.split()
            if stage != "0":
                if "存在未解决的 Git 冲突" not in t.issues:
                    t.issues.append("存在未解决的 Git 冲突")
            else:
                t.index[k] = oid
                t.index.modes[k] = mode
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
                # A staged blob may be deliberately absent from a sparse checkout.
                if y != " " or p.is_file():
                    t.updated = max(t.updated, int(p.stat().st_mtime))
                if y != " ":
                    t.disk[k] = gitsha(read_disk(t.path, k))
                    t.disk.on_disk.add(k)
                    if x == "?":
                        t.new[k] = "新增"
        except (OSError, ValueError):
            t.issues.append("读取异常 · " + k)
    t.staged = file_changes(t.tracked, t.index)
    t.unstaged = {k: v for k, v in changes(t.index, t.disk).items() if k not in t.new}
    t.delta = file_changes(t.previous, t.disk)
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


def ancestor(path, h, tip):
    if not h or not tip or not OID.fullmatch(h) or not OID.fullmatch(tip):
        return None
    if h == tip:
        return True
    m = git(path, "--no-replace-objects", "merge-base", h, tip)
    return m == h if m else None


def matching_pulls(res):
    tip = (res.main or {}).get("sha")
    return bool(tip and (res.pulls or {}).get("ref") == tip)


def verified_pulls(res):
    return matching_pulls(res) and not res.error and not res.prerror


def cached_pulls(res):
    """A matching offline snapshot can supply hints, never publication evidence."""
    return bool(
        (res.error or res.prerror)
        and matching_pulls(res)
        and isinstance(res.pulls.get("checked"), (int, float))
        and 0 < res.pulls["checked"] <= time.time()
        and isinstance(res.pulls.get("items"), list)
    )


def pr_memberships(root, res):
    """One set per open PR per scan. Exclude shared main history, including merged parents."""
    if not (verified_pulls(res) or cached_pulls(res)):
        return {}
    tip = res.main["sha"]
    members = {}
    shallow = None
    for pr in res.pulls.get("items", []):
        head = pr.get("sha", "")
        if pr.get("state") != "open" or not pr.get("branch") or not OID.fullmatch(head):
            continue
        commits = pr.get("commit_shas", [])
        if (
            pr.get("commit_base") == tip
            and commits
            and commits[-1] == head
            and tip not in commits
            and all(OID.fullmatch(s) for s in commits)
        ):
            members[pr["num"]] = set(commits)
            continue
        # Older caches have no commit list. A shallow boundary cannot exclude all shared history.
        if shallow is None:
            shallow = git(root, "rev-parse", "--is-shallow-repository") != "false"
        if shallow or not OID.fullmatch(tip):
            continue
        raw = git(root, "--no-replace-objects", "rev-list", tip + ".." + head)
        if raw is not None:
            members[pr["num"]] = set(raw.splitlines())
    return members


def pr_summary(pr):
    return {k: v for k, v in pr.items() if k not in ("commit_shas", "commit_base")}


def publication(t, res, members=None):
    # Limit ancestry memoization to this snapshot. A fetch may make missing objects readable.
    contains = lru_cache(maxsize=4096)(ancestor)
    main = res.main or {}
    tip = main.get("sha") if not res.error else ""
    pulls = res.pulls or {}
    ok = verified_pulls(res)
    if members is None:
        members = pr_memberships(t.path, res)
    t.remote = {}
    if tip:
        n = git(
            t.path, "--no-replace-objects", "rev-list", "--left-right", "--count", t.head + "..." + tip
        )
        if n:
            a, b = n.split()
            t.behind = f"领先 {a}  ·  落后 {b}"
        else:
            anchor = history_anchor(t.path, main)
            if anchor and contains(t.path, anchor, t.head):
                gap = main.get("lineage", [tip]).index(anchor)
                t.behind = f"主干新增 {gap} 次 · 领先待核实"
    preview = cached_pulls(res)
    opened = pulls.get("items", []) if ok or preview else []
    prs = opened + (pulls.get("closed", []) if ok else [])

    def match(p):
        return (
            t.branch
            and p.get("branch") == t.branch
            and (p.get("state") == "open" or any(c["sha"] == p.get("sha") for c in t.commits))
        )

    pr = next((p for p in prs if t.meta.get("pr") == p["num"]), None) or next(
        (p for p in prs if match(p)), {}
    )
    pr = pr_summary(pr)
    own = {c["sha"] for c in t.commits if c["kind"] == "本树提交"}
    related = []
    pending = False
    for p in opened:
        if not own or p.get("state") != "open" or not p.get("branch") or p["num"] == pr.get("num"):
            continue
        ids = members.get(p["num"])
        if ids is None:
            pending = True
            continue
        hits = own & ids
        if hits:
            related.append(dict(pr_summary(p), full=t.head in ids, matched=len(hits)))
    related.sort(key=lambda p: (not p["full"], p["num"]))
    t.cached_prs = ([pr] if pr else []) + related if preview else []
    t.related = related if ok else []
    if not ok:
        pr = {}
    if pr:
        t.remote["pr"] = pr
    t.remote["coverage_pending"] = ok and pending
    branches = pulls.get("branches") if ok else None
    deployed = {r.key: r.sides[1] for r in res.rows}

    def status(h):
        inpr = (
            h in members[pr["num"]] if pr.get("num") in members else contains(t.path, h, pr.get("sha"))
        )
        via = [p["num"] for p in t.related if h in members[p["num"]]]
        direct = bool(tip and h in main.get("lineage", [])) or contains(t.path, h, tip)
        merged = direct or (
            pr.get("merged")
            and inpr
            and (
                pr.get("merge_sha") in main.get("lineage", [])
                or contains(t.path, pr.get("merge_sha"), tip)
            )
        )
        published = contains(t.path, h, branches.get(t.branch)) if branches else None
        pushed = "待核实"
        if inpr or merged or published or via:
            pushed = "已推送"
        elif (
            not pending
            and t.branch
            and branches is not None
            and (t.branch not in branches or published is False)
        ):
            pushed = "未推送"
        return dict(
            pushed=pushed,
            prnum=pr.get("num") if inpr else None,
            via=via,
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
    if not t.task_evidence:
        t.remote.update(merged=False, pushed="尚无任务提交" if t.base else "待核实")
    t.remote["verified"] = ok
    for c in t.commits:
        c.update(status(c["sha"]))
        if c["via"] and not c["prnum"]:
            c["prnum"] = c["via"][0]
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


def inspect(root, info, saved, res, members=None):
    try:
        t = identity(root, info, saved)
        if t.issues:
            return t
        t.updated = t._log[0][1] if t._log else t.birth
        read_commits(t, saved)
        inspect_files(t)
        publication(t, res, members)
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
    live_paths = {t.path: t.instance for t in tasks}
    complete = not any(t.issues for t in tasks)
    if complete and any(not rem and key not in seen for key, (_, _, rem) in saved.items()):
        # An overlapping worktree add/remove must not turn a stale inventory into an archive.
        complete = set(live_paths) == {Path(entry["worktree"]).resolve() for entry in worklist(root)}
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
                live = live_paths.get(Path(s["path"]))
                if live and (not s.get("instance") or s["instance"] == live):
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
            # Never turn an inference into a manual registration (including on later GUI edits).
            evidence = t.task_evidence and (
                t.remote.get("merged") or (pr.get("merged") and pr.get("sha") == t.head)
            )
            if evidence and t.meta.get("outcome") == "已放弃":
                t.issues.append("已放弃与合入证据不符，请复核。")
            t.remote["archived_merged"] = bool(evidence)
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
    members = pr_memberships(root, res) if listing else {}
    with cf.ThreadPoolExecutor(4) as pool:
        tasks = list(pool.map(lambda i: inspect(root, i, saved, res, members), listing))
    hist = remember(root, tasks, saved, res)
    return sorted(tasks, key=lambda t: (not t.meta.get("star"), -t.updated, t.id)), hist
