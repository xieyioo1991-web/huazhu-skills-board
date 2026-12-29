import re, time, json, hashlib, concurrent.futures as cf, difflib
from dataclasses import dataclass, field
from upstream import GitHub, Unavailable, load, save, gitsha, identify, project_id
from versions import label
from local import (
    Side, discover, repo_scan, partition, scan_side, missing, git, resolve, retain_workspace_history,
    RETIRED_PATHS,
)

NOTICES = {
    "tree_conflict": ("工作树之间出现冲突", True),
    "devcode": ("开发端文件变化", False),
    "devver": ("开发端版本变化", False),
    "opened": ("新增待合并 PR", True),
    "failure": ("PR 检查失败", True),
    "conflict": ("PR 出现冲突", True),
    "merged": ("PR 已合并", True),
    "official": ("main 正式内容更新", True),
    "behind": ("运行端待更新", True),
    "unexpected": ("运行端文件异常或被移除", True),
    "network": ("GitHub 连接失败", False),
}


def defaults():
    c = load("settings.json", {}) or {}
    return dict(
        {"roots": discover(), "minutes": 5, "float": True, "top": True, "fold": False, "pos": None},
        **c,
    ) | {"notice": {k: c.get("notice", {}).get(k, b) for k, (_, b) in NOTICES.items()}}


def changes(left, right):
    return {
        k: ("新增" if k not in left else "删除" if k not in right else "修改")
        for k in sorted(left.keys() | right.keys())
        if left.get(k) != right.get(k)
    }


def fingerprint(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def older(a, b):
    for fmt in (r"(\d{8})-(\d{6})", r"(\d{4})[.-](\d+)[.-](\d+)\.(\d+)", r"[vV]?(\d+)\.(\d+)\.(\d+)"):
        x = re.fullmatch(fmt, a)
        y = re.fullmatch(fmt, b)
        if x and y:
            return tuple(map(int, x.groups())) < tuple(map(int, y.groups()))
    return False


@dataclass
class Row:
    key: str
    remote: Side
    sides: list
    prs: list
    shared: bool = False

    @property
    def main(self):
        return self.remote.mode == "official"

    @property
    def here(self):
        return any(s.present for s in self.sides)

    @property
    def attention(self):
        return (
            self.shared
            or any(s.mode not in ("ok", "empty") for s in self.sides)
            or any(p["checks"] == "失败" or p["conflict"] == "有冲突" for p in self.prs)
        )

    @property
    def title(self):
        return label(self.key)

    @property
    def extra(self):
        return "/" in self.key


@dataclass
class Result:
    repos: list
    rows: list
    main: dict
    pulls: dict
    error: str = ""
    prerror: str = ""
    checked: float = field(default_factory=time.time)
    shared: bool = False


def classify(side, gh, base, role, remote_known):
    if side.errors:
        return "unknown", "读取待核实"
    if not side.present:
        if side.reason == "目录不可用":
            return "unknown", side.reason
        return ("error" if side.reason == "应有目录缺失" else "empty"), side.reason
    if side.ver in ("缺少入口", "无效版号"):
        # The inventory is readable. Keep the file list available for diagnosis.
        return "error", side.ver
    if not remote_known:
        return "unknown", "无法核实"
    if gh.mode != "official":
        return "local", "本机独有"
    if base is not None:
        side.comparison = (
            ("本机有变化" if side.files != base else "本机无变化")
            + "  ·  "
            + ("main 有变化" if gh.files != base else "main 无变化")
        )
    if side.files == gh.files:
        if side.pending:
            return "unknown", "历史待核实"
        if gh.ver == "读取失败":
            return "unknown", "正式版号待核实"
        return "ok", "与 main 一致"
    if side.ver == gh.ver and side.ver not in ("未独立标版", "未标版", "读取失败", "—"):
        return "samever", "同版有差异"
    if side.historical:
        return "behind", "版本较旧" if role and older(side.ver, gh.ver) else "历史版本"
    if base is not None:
        if side.files == base:
            if not role:
                return "behind", "main 领先"
            return "behind", "版本较旧" if older(side.ver, gh.ver) else "待更新"
        if gh.files == base:
            return ("altered", "本地有变动") if role else ("ahead", "本机有更新")
        if not role:
            return "both", "双方有变化"
        # An older label cannot rule out additional on-machine edits.
        return "altered", "双方有变化"
    if role and older(side.ver, gh.ver):
        return "behind", "版本较旧"
    if not role and older(side.ver, gh.ver) and side.gitdiff == 0:
        return "behind", "版本较旧"
    return ("altered", "内容有差异") if role else ("different", "内容不同")


def historical(repo, main, n, side, cache, keys):
    if not repo.head or not side.files or not main:
        return ""
    key = (repo.root, main, n, fingerprint(side.files))
    if key in cache:
        return cache[key]
    # Look up the entry blob in the first-parent history, then prove the entire file set.
    path = "skills/" + n
    mh = side.files.get("SKILL.md", "")
    if not mh:
        return ""
    raw = (
        git(
            repo.root.parent,
            "--no-replace-objects",
            "log",
            "--first-parent",
            "--format=@%H",
            "--no-renames",
            "--raw",
            "--no-abbrev",
            "-120",
            main,
            "--",
            path + "/SKILL.md",
        )
        or ""
    )
    sha = ""
    match = ""
    for l in raw.splitlines():
        if l.startswith("@"):
            sha = l[1:]
        if l.startswith(":") and l.split()[3] == mh and sha:
            data = git(repo.root.parent, "--no-replace-objects", "ls-tree", "-r", "-z", sha, "--", path, raw=True)
            if not data:
                continue
            hist = {}
            for entry in data.decode("utf8", "replace").split("\0"):
                if entry:
                    k, p = entry.split("\t", 1)
                    hist[p[7:]] = k.split()[-1]
            if partition(hist, keys)[n] == side.files:
                match = sha
                break
    if match:
        cache[key] = match
    return match


def remote_side(n, m, parts):
    if n not in m.get("versions", {}):
        return Side(reason="main 未收录")
    v, s = m["versions"][n]
    return Side(
        files={k: x[0] for k, x in parts[n].items()},
        size={k: x[1] for k, x in parts[n].items()},
        ver=v,
        source=s,
        mode="official",
    )


def scan(roots, m, pulls, cache=None, full=True, errors=("", ""), history=None):
    cache = {} if cache is None else cache
    history = {} if history is None else history
    with cf.ThreadPoolExecutor(2) as ex:
        tasks = [ex.submit(repo_scan, r, i, m) for i, r in enumerate(roots)]
        (dev, dk), (run, rk) = [j.result() for j in tasks]
    keys = set(m.get("versions", {})) | dk | rk
    repos = [dev, run]
    for item in pulls.get("items", []):
        keys.update(item["versions"])
    mainparts = partition(m.get("files", {}), keys)
    heads = [partition(r.headfiles, keys) if r.headfiles is not None else {} for r in repos]
    bases = [partition(r.basefiles, keys) if r.basefiles is not None else {} for r in repos]
    rows = []
    shared = bool(dev.root and dev.root == run.root)
    for n in sorted(keys):
        gh = remote_side(n, m, mainparts)
        sides = []
        for i, repo in enumerate(repos):
            if n not in (dk, rk)[i]:
                reason = missing(repo, n, i)
                if (
                    reason in ("未安装", "未检出")
                    and gh.mode == "official"
                    and "SKILL.md" in heads[i].get(n, {})
                    and (n.split("/")[0] in repo.sparse or repo.head == m.get("sha"))
                ):
                    reason = "应有目录缺失"
                s = Side(reason=reason)
            else:
                try:
                    p = (repo.root / n).resolve(strict=True)
                    s = scan_side(p, n, gh.files, heads[i].get(n), keys, cache, full)
                    if i == 1 and n in RETIRED_PATHS and gh.mode == "official" and not s.errors:
                        retain_workspace_history(s, gh.files, repo, m.get("sha") or "", history, full, n)
                except (OSError, RuntimeError) as e:
                    s = Side(errors=[str(e)])
                if not s.errors and s.files != gh.files and gh.files and s.files != bases[i].get(n):
                    s.historical = m.get("past", {}).get(n, {}).get(
                        fingerprint(s.files), ""
                    ) or historical(repo, repo.anchor, n, s, history, keys)
            s.mode, s.reason = classify(s, gh, bases[i].get(n), i, bool(m))
            if errors[0] and s.mode != "empty":
                s.mode, s.reason = "unknown", "离线待核实"
            elif repo.incomplete and s.mode not in ("empty", "error") and not (
                s.present and gh.files and not s.errors and
                any(s.files.get(k) != h for k, h in gh.files.items())
            ):
                s.mode, s.reason = "unknown", "Git 待核实"
            sides.append(s)
        rows.append(Row(n, gh, sides, [p for p in pulls.get("items", []) if n in p["versions"]]))
    groupids = [set(), set()]
    paths = [set(), set()]
    for row in rows:
        for i, s in enumerate(row.sides):
            if s.present:
                groupids[i].update(s.ids)
                paths[i].add(s.path)
    for row in rows:
        row.shared = any(
            s.present and (s.path in paths[1 - i] or not s.ids.isdisjoint(groupids[1 - i]))
            for i, s in enumerate(row.sides)
        )

    def priority(row):
        return (0 if row.attention else 1 if row.here else 2 if row.prs else 3, row.key)

    rows.sort(key=priority)
    if len(cache) > 50000:
        cache.clear()
    return Result(repos, rows, m, pulls, *errors, shared=shared or any(r.shared for r in rows))


def remote_snapshot(source):
    """The remote inputs of an Engine or a completed local Result."""
    return source.main, source.pulls, source.error, source.prerror


class Engine:
    def __init__(self):
        self.main = load("main.json", {}) or {}
        self.pulls = load("prs.json", {}) or {}
        self.error = "尚未联网核实"
        self.prerror = "正在等待检查"
        self.cache = {}
        self.history = {}

    def get_main(self, roots):
        if not identify(roots):
            raise Unavailable("未识别华筑仓库，请检查 origin 或在本机设置 HZS_REPOSITORY。")
        gh = GitHub()
        main = gh.with_lineage(gh.main(self.main, roots), roots)
        if self.main and self.main["sha"] != main["sha"]:
            past = {k: dict(v) for k, v in self.main.get("past", {}).items()}
            for n, files in partition(self.main["files"], self.main["versions"]).items():
                fp = fingerprint({k: v[0] for k, v in files.items()})
                prev = past.setdefault(n, {})
                prev[fp] = self.main["sha"]
                if len(prev) > 50:
                    prev.pop(next(iter(prev)))
            main["past"] = past
        save("main.json", main)
        return main

    def get_pr(self, main):
        gh = GitHub()
        prs = gh.pulls(main, self.pulls)
        save("prs.json", prs)
        return prs

    def relations(self, main, roots):
        known = dict(main.get("relations", {}))
        gh = None
        for i, root in enumerate(roots):
            try:
                p = resolve(root, i).parent
                if not (p / ".git").exists():
                    continue
                if not project_id(git(p, "remote", "get-url", "origin") or ""):
                    continue
                h = git(p, "rev-parse", "--verify", "HEAD")
                if not h or h == main["sha"] or h in known or git(p, "merge-base", h, main["sha"]):
                    continue
                # Only query a commit that is already on a known remote branch.
                upstream = git(p, "rev-parse", "--verify", "refs/remotes/origin/main")
                if not upstream:
                    continue
                base = git(p, "merge-base", h, upstream)
                if not base:
                    continue
                gh = gh or GitHub()
                diff = gh.api("compare/" + base + "..." + main["sha"] + "?per_page=1")
                if base == h:
                    known[h] = (
                        diff["merge_base_commit"]["sha"],
                        f"独有 {diff['behind_by']} · 落后 {diff['ahead_by']} 个提交",
                    )
            except Exception:
                continue
        return known

    def run(self, roots, full, snapshot=None):
        m, prs, err, pe = snapshot or remote_snapshot(self)
        return scan(roots, m, prs, self.cache, full, (err, pe), self.history)


def events(res, last):
    now = dict(last or {})
    found = []

    def push(k, x):
        found.append((k, x))

    failed = bool(res.error or res.prerror)
    if failed and not now.get("failed", False):
        push("network", res.error or res.prerror)
    now["failed"] = failed
    if not res.prerror:
        ps = res.pulls
        status = {str(p["num"]): [p["sha"], p["checks"], p["conflict"]] for p in ps.get("items", [])}
        if "pr" in now:
            for k, (sha, check, conf) in status.items():
                old = now["pr"].get(k)
                if not old:
                    push("opened", f"PR #{k} 已创建")
                if check == "失败" and (not old or old[:2] != [sha, check]):
                    push("failure", f"PR #{k} 检查失败")
                if conf == "有冲突" and (not old or old[2] != "有冲突"):
                    push("conflict", f"PR #{k} 有合并冲突")
            for k, d in ps.get("merged", {}).items():
                if k not in now.get("merged", {}) and (k in now["pr"] or d > now.get("last_merge", "")):
                    push("merged", f"PR #{k} 已合并")
        now["pr"] = status
        now["merged"] = ps.get("merged", {})
        now["last_merge"] = max([now.get("last_merge", "")] + list(now["merged"].values()))
    if res.error or not res.main:
        return now, found
    new = {}
    before = now.get("skills", {})
    for r in res.rows:
        s, t = r.sides
        current = [
            fingerprint(s.files),
            s.ver,
            fingerprint(r.remote.files),
            fingerprint(t.files),
            t.mode,
            t.present,
        ]
        old = before.get(r.key)
        if old and (s.mode == "unknown" or res.repos[0].err):
            current[:2] = old[:2]
        if old and (t.mode == "unknown" or res.repos[1].err):
            current[3:] = old[3:]
        if old:
            if current[1] != old[1]:
                push("devver", r.title + " 开发版本变化")
            elif current[0] != old[0]:
                push("devcode", r.title + " 开发内容变化")
            if old[2] != current[2]:
                push("official", r.title + " 正式内容已更新")
        elif before and r.main:
            push("official", r.title + " 已加入 main")
        if t.mode != "unknown" and not res.repos[1].err:
            if t.mode == "behind" and (not old or old[2:5] != current[2:5]):
                push("behind", r.title + " 运行端待更新")
            if (
                t.mode in ("samever", "altered", "error")
                and (not old or old[3] != current[3] or old[4] != t.mode)
            ) or (old and old[5] and not t.present):
                push("unexpected", r.title + " 运行端文件变化，请核对")
        new[r.key] = current
    now["skills"] = new
    return now, found


def read_for_compare(src, k, repo=None):
    if k not in src.files:
        return b""
    if src.size.get(k, 0) > 2_000_000:
        raise ValueError("文件超过 2 MB，仅显示文件指纹和大小。")
    if src.path is not None:
        p = src.path / k
        if not p.resolve(strict=True).is_relative_to(src.path):
            raise ValueError("文件路径已变化，请刷新。")
        b = p.read_bytes()
    else:
        if src.mode == "head" and k not in src.size:
            raise ValueError("本地 Git 缺少该文件对象，仅显示文件指纹。")
        b = (
            git(repo.root.parent, "cat-file", "blob", src.files[k], raw=True)
            if repo and repo.root and repo.head
            else None
        )
        if b is None:
            if src.mode == "head":
                raise ValueError("本地 Git 文件对象不可读，仅显示文件指纹和大小。")
            b = GitHub().blob(src.files[k])
    if gitsha(b) != src.files[k]:
        raise ValueError("文件在核对后发生变化，请刷新。")
    return b


def diff_text(left, right, k, repo=None):
    if left.mode == "head" and k in left.files and repo and repo.root:
        size = git(repo.root.parent, "cat-file", "-s", left.files[k])
        if size and size.isdigit():
            left.size[k] = int(size)

    def metadata(title, s):
        if k not in s.files:
            return title + "    不存在"
        size = f"{s.size[k]:,} 字节" if k in s.size else "大小未知"
        return f"{title}    {size}    {s.files[k]}"

    meta = "\n".join(metadata(title, s) for title, s in zip(("原文件", "目标文件"), (left, right)))
    if k.lower().endswith(
        (
            ".dwg",
            ".dwt",
            ".png",
            ".pdf",
            ".jpg",
            ".jpeg",
            ".zip",
            ".exe",
            ".dll",
            ".arx",
            ".ttf",
            ".shx",
            ".xlsx",
            ".docx",
            ".7z",
            ".ctb",
            ".pyd",
            ".whl",
        )
    ):
        return "二进制资源，按字节核对。\n\n" + meta

    def decode(b):
        if b.startswith((b"\xff\xfe", b"\xfe\xff")):
            return b.decode("utf16")
        if b"\x00" not in b:
            for enc in ("utf8", "gb18030"):
                try:
                    return b.decode(enc)
                except UnicodeError:
                    pass
        raise ValueError("二进制或不支持的文本编码。")

    try:
        a, b = (decode(read_for_compare(s, k, repo)) for s in (left, right))
    except (ValueError, Unavailable, OSError) as e:
        return str(e) + "\n\n" + meta
    if a.splitlines() == b.splitlines():
        return (
            "两边都是空文件或文件未创建。\n\n" + meta
            if not a and not b
            else "文本行相同，换行符、编码或文件结尾不同。\n\n" + meta
        )
    lines = difflib.unified_diff(
        a.splitlines(),
        b.splitlines(),
        fromfile="原文件 / " + k,
        tofile="目标文件 / " + k,
        lineterm="",
        n=3,
    )
    return "\n".join(lines)
