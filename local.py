import hashlib, os, re, subprocess, shutil
from dataclasses import dataclass, field
from pathlib import Path
from upstream import CREATE, gitsha, project_id, safe_path
from versions import version, manifests

UNMANAGED = {
    "architectural-door-window",
    "architectural-section-automation",
    "architectural-stair-details",
    "huazhu-structural-detail",
    "stair-drawing-conversion-mac",
}


def discover():
    return [os.getenv("HZS_DEV_ROOT", ""), os.getenv("HZS_RUN_ROOT", "")]


def resolve(raw, role):
    raw = os.path.expandvars(str(raw).strip().strip('"'))
    if not raw:
        raise ValueError("请选择目录")
    p = Path(raw)
    if not p.is_absolute() or not p.is_dir():
        raise ValueError("目录不存在或不可访问")
    keys = (
        ["huazhu-website-skills-dev", "huazhu-website-skills"]
        if role == 0
        else ["huazhu-website-skills"]
    )
    if (p / "skills").is_dir() and (p / ".git").exists():
        dest = p / "skills"
    elif any((p / key / "skills").is_dir() for key in keys):
        dest = next(p / key / "skills" for key in keys if (p / key / "skills").is_dir())
    elif (p / "skills").is_dir():
        dest = p / "skills"
    elif p.name.lower() == "skills" or any(
        (d / "SKILL.md").is_file() for d in p.iterdir() if d.is_dir()
    ):
        dest = p
    else:
        raise ValueError("请选择仓库根目录或直接包含技能的目录")
    return dest.resolve(strict=True)


def git(root, *args, raw=False, data=None):
    env = dict(
        os.environ,
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_PAGER="cat",
    )
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
        env.pop(k, None)
    try:
        exe = shutil.which("git") or str(
            Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Git/cmd/git.exe"
        )
        b = subprocess.check_output(
            [
                exe,
                "--no-optional-locks",
                "--no-lazy-fetch",
                "-C",
                str(root),
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.untrackedCache=false",
                *args,
            ],
            timeout=15,
            creationflags=CREATE,
            env=env,
            stderr=subprocess.DEVNULL,
            **({"stdin": subprocess.DEVNULL} if data is None else {"input": data}),
        )
        return b if raw else b.decode("utf8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return None


def history_anchor(root, main):
    """Newest locally readable commit on the verified first-parent chain of this snapshot."""
    tip = main.get("sha", "")
    chain = main.get("lineage") or [tip]
    if not isinstance(chain, list) or chain[0] != tip:
        chain = [tip]
    if not all(isinstance(s, str) and re.fullmatch("[0-9a-f]{40}", s) for s in chain):
        return ""
    # Never use a local branch, a replace ref, or a cached origin/main as proof.
    data = ("\n".join(chain) + "\n").encode("ascii")
    raw = git(root, "--no-replace-objects", "cat-file", "--batch-check=%(objectname) %(objecttype)",
              data=data)
    if raw:
        for expected, line in zip(chain, raw.splitlines()):
            if line == expected + " commit":
                return expected
    return ""


def tree(root, ref):
    lines = git(root, "ls-tree", "-r", "-z", ref, "--", "skills", raw=True)
    if lines is None:
        return None
    files = {}
    for line in lines.split(b"\0"):
        if line:
            header, p = line.decode("utf8", "replace").split("\t", 1)
            if p.startswith("skills/") and safe_path(p):
                files[p[7:]] = header.split()[2]
    return files


def partition(files, names):
    groups = {n: {} for n in names}
    for k, v in files.items():
        parts = k.split("/")
        if len(parts) < 2:
            continue
        n = parts[0]
        if len(parts) >= 4 and parts[1] == "extensions" and "/".join(parts[:3]) in groups:
            n = "/".join(parts[:3])
        if n in groups:
            groups[n][k[len(n) + 1 :]] = v
    return groups


@dataclass
class Repo:
    root: Path = None
    branch: str = ""
    head: str = ""
    origin: str = ""
    remote: str = ""
    sparse: set = field(default_factory=set)
    headfiles: dict = None
    basefiles: dict = None
    base: str = ""
    counts: str = ""
    status: str = ""
    msg: str = ""
    err: str = ""
    staged: int = 0
    unstaged: int = 0
    untracked: int = 0
    anchor: str = ""
    incomplete: bool = False

    def gitinfo(self, sha, bases=None):
        root = self.root.parent
        if not (root / ".git").exists():
            self.status = "普通目录"
            return
        self.head = git(root, "rev-parse", "--verify", "HEAD") or ""
        if not self.head:
            self.status = "Git 信息不可读"
            return
        self.branch = git(root, "branch", "--show-current") or "分离 HEAD"
        self.origin = git(root, "rev-parse", "--verify", "refs/remotes/origin/main") or ""
        url = (git(root, "remote", "get-url", "origin") or "").lower().removesuffix(".git")
        self.remote = "华筑仓库" if project_id(url) else "来源待核"
        self.headfiles = tree(root, "HEAD")
        if git(root, "config", "--bool", "core.sparsecheckout") == "true":
            lines = git(root, "sparse-checkout", "list") or ""
            self.sparse = {k.split("/")[1] for k in lines.splitlines() if k.startswith("skills/")}
        raw = git(
            root,
            "status",
            "--porcelain=v1",
            "-z",
            "-uall",
            "--ignore-submodules=all",
            "--",
            "skills",
            raw=True,
        )
        if raw is not None:
            seq = iter(raw.split(b"\0"))
            for k in seq:
                if not k:
                    continue
                if k[:2] == b"??":
                    self.untracked += 1
                else:
                    if k[0] != 32:
                        self.staged += 1
                    if k[1] != 32:
                        self.unstaged += 1
                    if k[0] in (82, 67):
                        next(seq, None)
            total = self.staged + self.unstaged + self.untracked
            self.status = f"{total} 项变化" if total else "工作区干净"
        else:
            self.status = "状态未知"
        if sha and self.head == sha:
            self.counts = "与 main 同一提交"
            self.base = sha
            self.basefiles = self.headfiles
        elif sha:
            self.base = git(root, "merge-base", self.head, sha) or ""
            if not self.base and bases and self.head in bases:
                self.base, self.counts = bases[self.head]
                if self.base == sha:
                    self.basefiles = None
            if self.base:
                self.basefiles = self.headfiles if self.base == self.head else tree(root, self.base)
                counts = git(root, "rev-list", "--left-right", "--count", self.head + "..." + sha)
                if counts:
                    a, b = counts.split()
                    self.counts = f"独有 {a} · 落后 {b} 个提交"

    def summary(self):
        if self.err:
            return self.err
        text = [str(self.root), self.remote, self.status]
        if self.head:
            text += [
                f"分支 {self.branch}   HEAD {self.head}",
                f"origin/main {self.origin or '未读取'}",
                self.counts or "没有足够的本地记录核实提交关系",
                f"已暂存 {self.staged}  ·  未暂存 {self.unstaged}  ·  未跟踪 {self.untracked}",
            ]
        return "\n".join(x for x in text if x)


@dataclass
class Side:
    path: Path = None
    files: dict = field(default_factory=dict)
    size: dict = field(default_factory=dict)
    ids: set = field(default_factory=set)
    ver: str = "—"
    source: str = ""
    errors: list = field(default_factory=list)
    kept: list = field(default_factory=list)
    excluded: list = field(default_factory=list)
    reason: str = ""
    gitdiff: int = None
    mode: str = ""
    historical: str = ""
    comparison: str = ""
    headfiles: dict = None
    retained: dict = field(default_factory=dict)
    retained_sources: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    pending_reason: str = ""

    @property
    def worktree_files(self):
        return self.files | self.retained | self.pending

    @property
    def present(self):
        return self.path is not None

    def hint(self):
        return self.source + (" · " + str(len(self.files)) + " 个文件" if self.files else "")


def digest(p, cache, full):
    s = p.stat()
    if not p.is_file():
        raise OSError("非普通文件")
    key = (s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_dev, s.st_ino)
    old = cache.get(str(p))
    if not full and old and key == old[0]:
        return old
    h = hashlib.sha1(b"blob " + str(s.st_size).encode() + b"\0")
    size = 0
    with p.open("rb") as f:
        while block := f.read(1024 * 1024):
            size += len(block)
            h.update(block)
    after = p.stat()
    if size != s.st_size or s.st_mtime_ns != after.st_mtime_ns:
        raise OSError("扫描期间发生变化")
    cache[str(p)] = (key, h.hexdigest())
    return cache[str(p)]


PLAN_FONTS = {"gbcbig.shx", "hztxt.shx", "simplex.shx", "tssdeng.shx"}
LOCAL_CONFIG = {
    "concrete-frame-dwg": "共用库/jws/config/local.json",
    "masonry-dwg": "04_梁标注避让/config/local.json",
}
OUTPUT_DIRS = {
    "architectural-plan-automation": ("host/runs",),
    "concrete-frame-dwg": ("施工图", "outputs"),
    "electrical-dwg": ("output", "projects", "jobs", "runs", "migration/baseline_snapshots"),
}


# Only these deployment locations may carry retired release files. Paths in
# today's official inventory always take precedence, even in generated folders.
RETIRED_PATHS = {"electrical-dwg": ("cad_pool/", "work/")}


def retired_path(k, n):
    return k.lower().startswith(RETIRED_PATHS.get(n, ()))


def workspace_history(root, sha, cache, full, skill):
    """Return positive evidence separately from whether a negative is conclusive."""
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return {}, False
    key = ("retired-history", root, skill)
    cached = cache.get(key)
    if not full and cached and cached[0] == sha:
        return cached[1]
    cache.pop(key, None)
    prefix = "skills/" + skill + "/"
    raw = git(
        root, "--no-replace-objects", "log", "--first-parent", "--diff-merges=first-parent",
        "--no-renames", "--no-abbrev", "--raw", "-z", "--format=%H", "--root", sha,
        "--", *(prefix + path for path in RETIRED_PATHS[skill]), raw=True,
    )
    if raw is None:
        return {}, False
    versions = {}
    entries = iter(raw.split(b"\0"))
    commit = ""
    for item in entries:
        item = item.lstrip(b"\n")
        if not item:
            continue
        if re.fullmatch(b"[0-9a-f]{40}", item):
            commit = item.decode("ascii")
            continue
        # --no-renames gives exactly one NUL-delimited path per raw change.
        fields = item.split()
        if not commit or not item.startswith(b":") or len(fields) != 5:
            return {}, False
        path = next(entries, b"").decode("utf8", "surrogateescape")
        if not path or not re.fullmatch(b"[0-9a-f]{40}", fields[3]):
            return {}, False
        if fields[1] in (b"100644", b"100755") and path.startswith(prefix):
            versions.setdefault((path[len(prefix):], fields[3].decode("ascii")), commit)
    complete = git(root, "rev-parse", "--is-shallow-repository") == "false"
    if complete:
        cache[key] = sha, (versions, complete)
    return versions, complete


def retain_workspace_history(side, official, repo, sha, cache, full, skill):
    # Keep the raw blob for HEAD comparisons. Only the main inventory changes.
    candidates = {
        k
        for k in side.files
        if k not in official and retired_path(k, skill)
    }
    if not candidates:
        return
    versions, complete = workspace_history(repo.root.parent, repo.anchor, cache, full, skill)
    for k in sorted(candidates):
        h = side.files[k]
        match = versions.get((k, h))
        note = ""
        if not match and k.lower().endswith(".ps1") and side.size[k] <= 2_000_000:
            with (side.path / k).open("rb") as f:
                data = f.read(2_000_001)
            if gitsha(data) != h:
                raise OSError(k + " · 扫描期间发生变化")
            if b"\0" not in data and b"\r\n" in data:
                lf = gitsha(data.replace(b"\r\n", b"\n"))
                match = versions.get((k, lf))
                note = "，仅换行不同"
        if match:
            side.retained[k] = side.files.pop(k)
            side.kept.append(k)
            side.retained_sources[k] = "main 历史 " + match[:12] + note
        elif not complete or repo.anchor != sha:
            side.pending[k] = side.files.pop(k)
            side.pending_reason = "本机主线历史不足，暂时无法核实这些文件的来源。将自动重试。"


def skip(k, n):
    path = k.lower()
    parts = path.split("/")
    if any(
        s
        in {
            ".venv",
            "venv",
            ".runtime",
            ".cache",
            ".git",
            "__pycache__",
            ".pytest_cache",
            ".mypy_cache",
            ".ruff_cache",
            "node_modules",
            "logs",
            ".tox",
            "__pypackages__",
        }
        for s in parts
    ):
        return "exclude"
    if parts[-1].endswith((".pyo", ".pyc", ".log", ".tmp", ".swp")) or parts[-1] in (
        "thumbs.db",
        ".ds_store",
    ):
        return "exclude"
    if any(path == d or path.startswith(d + "/") for d in OUTPUT_DIRS.get(n, ())):
        return "exclude"
    if n in {"electrical-dwg", "water-legend", "architectural-stair-details"} and path.endswith(
        (".bak", ".dwl", ".dwl2")
    ):
        return "exclude"
    if n == "water-legend" and parts[-1] == "acad.err":
        return "exclude"
    if path in ("host/machine.json", "runtime.local.json", ".env", LOCAL_CONFIG.get(n)):
        return "keep"
    if parts[-1].endswith(".local.json"):
        return "keep"
    if n == "electrical-dwg":
        if path.startswith(("cad_pool/jobs/", "cad_pool/workers/")):
            return "exclude"
        if path in {
            "cad_pool/dispatcher.json", "cad_pool/state.json", "cad_pool/state-archive.jsonl",
            "cad_pool/bin/hiddencad.exe", "cad_pool/bin/cadpoolbridge.dll",
        }:
            return "keep"
    if n == "electrical-dwg" and re.fullmatch(
        r"runtime/cache/bin/native_[a-z0-9_-]+\.(dll|sha256)", path
    ):
        return "keep"
    if n == "architectural-plan-automation":
        if path.startswith(("host/fonts/", "host/local/")):
            return "keep"
        if parts[:-1] == ["host", "local-fonts"] and parts[-1] in PLAN_FONTS:
            return "keep"
    return ""


def scan_side(root, n, official, head, names, cache, full):
    side = Side(root, headfiles=head)
    tracked = official.keys() | (head or {}).keys()
    prefixes = {
        prefix
        for k in tracked
        for prefix in ["/".join(k.split("/")[:i]) for i in range(1, len(k.split("/")))]
    }

    def walk(p, pre=""):
        try:
            with os.scandir(p) as entries:
                for ent in entries:
                    k = pre + ent.name
                    if n + "/" + k in names:
                        continue
                    ign = "" if k in tracked or k in prefixes else skip(k, n)
                    if ign == "exclude":
                        side.excluded.append(k)
                        continue
                    f = Path(ent.path)
                    if ent.is_symlink() or f.is_junction():
                        side.errors.append(k + " · 内部链接未展开")
                        continue
                    if ent.is_dir(follow_symlinks=False):
                        walk(f, k + "/")
                        continue
                    if ign == "keep":
                        side.kept.append(k)
                        continue
                    try:
                        key, h = digest(f, cache, full)
                        side.files[k] = h
                        side.size[k] = key[0]
                        if key[-1]:
                            side.ids.add(key[-2:])
                    except OSError as e:
                        side.errors.append(k + " · " + str(e))
        except OSError as e:
            side.errors.append(str(e))

    walk(root)

    def reader(k):
        if k not in side.files:
            return b""
        if side.size[k] > 8 * 1024 * 1024:
            raise OSError("版本声明过大")
        return (root / k).read_bytes()

    try:
        side.ver, side.source = version(n, reader)
    except OSError as e:
        side.errors.append(str(e))
        side.ver = "读取失败"
    if head is not None and not side.errors:
        disk = side.worktree_files
        side.gitdiff = sum(disk.get(k) != head.get(k) for k in head.keys() | disk.keys())
    return side


def discover_skills(repo, known):
    root = repo.root
    result = set()
    for p in root.iterdir():
        if p.name.startswith("."):
            continue
        try:
            if (p / "SKILL.md").is_file() or (
                p.name in known and (p.is_dir() or p.is_symlink() or p.is_junction())
            ):
                result.add(p.name)
                if (p / "extensions").is_dir():
                    for e in (p / "extensions").iterdir():
                        key = p.name + "/extensions/" + e.name
                        if (e / "SKILL.md").is_file() or (key in known and e.is_dir()):
                            result.add(key)
        except OSError:
            if p.name in known:
                result.add(p.name)
    return result


def repo_scan(root, role, main):
    repo = Repo()
    try:
        repo.root = resolve(root, role)
        repo.gitinfo(main.get("sha"), main.get("relations"))
        if (repo.root.parent / ".git").exists():
            repo.incomplete = repo.headfiles is None
            repo.anchor = history_anchor(repo.root.parent, main)
        known = set(main.get("versions", {})) | set(manifests(repo.headfiles or {}))
        return repo, discover_skills(repo, known)
    except (OSError, ValueError, RuntimeError) as e:
        repo.err = str(e)
        return repo, set()


def missing(repo, n, role):
    if repo.err:
        return "目录不可用"
    if (
        role
        and repo.root.parent.name.lower() == "huazhu-website-skills"
        and repo.root.parent.parent.name.lower() == "skills"
        and n.split("/")[0] in UNMANAGED
    ):
        return "未受管"
    if repo.sparse and n.split("/")[0] not in repo.sparse:
        return "稀疏未选"
    return "未安装" if role else "未检出"
