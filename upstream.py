"""Read-only GitHub API for the fixed Huazhu repository. No local git fetch."""

import base64, concurrent.futures as cf, hashlib, json, os, re, shutil, subprocess, time, threading, http.client as client
from pathlib import Path
import urllib.request as http
from urllib.error import HTTPError
from urllib.parse import quote

# The monitored project is fixed. Keep the private account and machine paths out of builds.
TARGET = "fb7dbc74a84bc8558c677cb14d1a3bd35e265a412d6f35dd93dd051fb6445a2b"
_bound = ""


def project_id(value):
    # Accept only an exact GitHub origin or an explicit owner/name pair. Never
    # propagate the URL's user information, arbitrary hosts, or query params.
    raw = value.strip().lower().removesuffix("/").removesuffix(".git")
    m = re.fullmatch(
        r"(?:(?:https://(?:[^/@\s]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/))?"
        r"([a-z0-9-]+/[a-z0-9_.-]+)",
        raw,
    )
    if m and hashlib.sha256(m[1].encode()).hexdigest() == TARGET:
        return m[1]
    return ""


def project():
    return _bound or project_id(os.getenv("HZS_REPOSITORY", ""))


def project_url():
    return "https://github.com/" + project() if project() else ""


def identify(roots):
    from local import git, resolve

    global _bound
    if project():
        return project()
    for i, raw in enumerate(roots):
        try:
            repo = resolve(raw, i).parent
            if (repo / ".git").exists():
                slug = project_id(git(repo, "remote", "get-url", "origin") or "")
                if slug:
                    _bound = slug
                    return slug
        except (ValueError, RuntimeError, OSError):
            continue
    return ""


CREATE = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HOME = Path(
    os.getenv("HZS_DATA")
    or Path(os.getenv("LOCALAPPDATA") or os.getenv("TEMP") or ".") / "HuazhuSkillsBoard"
)


def load(name, fallback=None):
    try:
        return json.loads((HOME / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def save(name, data):
    HOME.mkdir(parents=True, exist_ok=True)
    final = HOME / name
    tmp = final.with_suffix(f".{os.getpid()}.{threading.get_ident()}.new")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
    os.replace(tmp, final)


def gitsha(b):
    return hashlib.sha1(b"blob " + str(len(b)).encode() + b"\0" + b).hexdigest()


def safe_path(s):
    return (
        s
        and not re.search(r"[\\:\x00-\x1f]", s)
        and all(k and k not in (".", "..") for k in s.split("/"))
    )


def identity():
    for k in ("GH_TOKEN", "GITHUB_TOKEN"):
        if os.getenv(k):
            return os.environ[k].strip()
    exe = shutil.which("gh") or str(
        Path(os.getenv("ProgramFiles", "C:/Program Files")) / "GitHub CLI/gh.exe"
    )
    try:
        return (
            subprocess.check_output(
                [exe, "auth", "token", "--hostname", "github.com"],
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=CREATE,
                timeout=8,
            )
            .decode()
            .strip()
        )
    except (OSError, subprocess.SubprocessError):
        return ""


class Unavailable(Exception):
    pass


class NoRedirect(http.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


class GitHub:
    def __init__(self):
        self.token = identity()

    def api(self, path):
        if not self.token:
            raise Unavailable("未登录。请在终端运行 gh auth login，或设置 GH_TOKEN")
        if not project():
            raise Unavailable("请在设置中选择华筑 Git 仓库，或配置 HZS_REPOSITORY 后重新启动")
        req = http.Request(
            "https://api.github.com/repos/" + project() + "/" + path,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.github+json",
                "User-Agent": "HuazhuSkillsBoard/1.1.1",
            },
        )
        for i in range(2):
            try:
                with http.build_opener(NoRedirect()).open(req, timeout=13) as r:
                    return json.load(r)
            except HTTPError as e:
                reasons = {
                    401: "GitHub 登录已失效",
                    403: "没有读取权限或已达到接口限额",
                    404: "仓库或对象不可读，请检查 GitHub 账号权限",
                    429: "GitHub 请求达到限额",
                }
                if e.code < 500 or i:
                    raise Unavailable(
                        reasons.get(e.code, "GitHub 请求失败") + " (HTTP %s)" % e.code
                    ) from None
            except (OSError, ValueError, TimeoutError, client.HTTPException):
                if i:
                    raise Unavailable("无法连接 GitHub，请检查网络和代理") from None
            time.sleep(0.35)

    def blob(self, sha):
        if not re.fullmatch("[0-9a-f]{40}", sha):
            raise Unavailable("文件指纹无效")
        obj = self.api("git/blobs/" + sha)
        raw = base64.b64decode(obj["content"])
        if gitsha(raw) != sha:
            raise Unavailable("远端文件校验失败")
        return raw

    def paged(self, path):
        for page in range(1, 32):
            sep = "&" if "?" in path else "?"
            items = self.api(path + sep + f"per_page=100&page={page}")
            yield from items
            if len(items) < 100:
                return
        raise Unavailable("列表不完整")

    def main(self, prev=None, roots=()):
        from versions import manifests, version
        from local import resolve, git

        ref = self.api("git/ref/heads/main")
        sha = ref["object"]["sha"]
        if prev and prev.get("sha") == sha and prev.get("schema") == 3 and not prev.get("errors"):
            return dict(prev, checked=time.time())
        ref = self.api("git/commits/" + sha)
        tree = self.api("git/trees/" + ref["tree"]["sha"] + "?recursive=1")
        if tree["truncated"]:
            raise Unavailable("GitHub 文件清单不完整，暂不判断一致性")
        files = {}
        for e in tree["tree"]:
            p = e["path"]
            if not p.startswith("skills/") or e["type"] == "tree":
                continue
            if not safe_path(p) or e["type"] != "blob":
                raise Unavailable("发现无法核实的远端路径")
            files[p[7:]] = (e["sha"], e.get("size", 0))
        names = manifests(files)
        if not names:
            raise Unavailable("未取得技能清单")
        versions = {}
        errors = []
        dirs = []
        for i, r in enumerate(roots):
            try:
                root = resolve(r, i)
                if (root.parent / ".git").exists():
                    dirs.append(root.parent)
            except (OSError, RuntimeError, ValueError):
                pass

        def read(n):
            if (
                prev
                and prev.get("schema") == 3
                and n in prev.get("versions", {})
                and n not in prev.get("errors", [])
                and all(
                    prev["files"].get(n + "/" + path, [None])[0] == files.get(n + "/" + path, [None])[0]
                    for path in ("SKILL.md", "runtime/current.json", "VERSION", "runtime/version.json")
                )
            ):
                return prev["versions"][n]

            def get(k):
                x = files.get(n + "/" + k)
                if not x:
                    return b""
                for root in dirs:
                    b = git(root, "cat-file", "blob", x[0], raw=True)
                    if b and gitsha(b) == x[0]:
                        return b
                return self.blob(x[0])

            return version(n, get)

        with cf.ThreadPoolExecutor(6) as pool:
            jobs = {pool.submit(read, n): n for n in names}
            for f, n in jobs.items():
                try:
                    versions[n] = f.result()
                except Exception:
                    errors.append(n)
                    versions[n] = ["读取失败", "下次联网重试"]
        snapshot = dict(
            schema=3,
            sha=sha,
            date=ref["committer"]["date"],
            title=ref["message"].splitlines()[0],
            versions=versions,
            files=files,
            errors=errors,
            checked=time.time(),
        )
        return snapshot

    def with_lineage(self, snapshot, roots):
        """Read immutable parent links from GitHub only when local history lags.

        The commits endpoint also returns side branches. Follow parents[0]
        from this exact main SHA, never trust result order or an arbitrary
        local ref. No git objects or refs are downloaded into either repo.
        """
        from local import history_anchor, resolve

        tip = snapshot["sha"]
        lineage = snapshot.get("lineage") or [tip]
        if not isinstance(lineage, list) or lineage[0] != tip or not all(
            isinstance(s, str) and re.fullmatch("[0-9a-f]{40}", s) for s in lineage
        ):
            lineage = [tip]
        chain = list(lineage)
        repos = []
        for role, raw in enumerate(roots):
            try:
                root = resolve(raw, role).parent
                if (root / ".git").exists() and not history_anchor(root, snapshot):
                    repos.append(root)
            except (ValueError, RuntimeError, OSError):
                continue
        if not repos:
            return snapshot
        # Bound the cost of a cold refresh. A partial chain can be extended on
        # the next refresh without treating missing evidence as a mismatch.
        for _ in range(3):
            if len(chain) >= 1000:
                break
            try:
                rows = self.api(f"commits?sha={chain[-1]}&per_page=100")
                parents = {c["sha"]: c["parents"][0]["sha"] for c in rows if c["parents"]}
            except (Unavailable, KeyError, TypeError, IndexError, ValueError):
                break
            start = len(chain)
            while chain[-1] in parents:
                parent = parents[chain[-1]]
                if not isinstance(parent, str) or not re.fullmatch("[0-9a-f]{40}", parent) or parent in chain:
                    break
                chain.append(parent)
            if len(chain) == start or all(
                history_anchor(root, {"sha": tip, "lineage": chain}) for root in repos
            ):
                break
        return dict(snapshot, lineage=chain)

    def checks(self, sha):
        try:
            runs = self.api(f"commits/{sha}/check-runs?per_page=100")
            s = self.api(f"commits/{sha}/status?per_page=100")
            reasons = [(r.get("conclusion") or "pending") for r in runs["check_runs"]]
            if s["total_count"]:
                reasons.append(s["state"])
            if any(
                x
                in (
                    "failure",
                    "cancelled",
                    "timed_out",
                    "action_required",
                    "startup_failure",
                    "error",
                    "stale",
                )
                for x in reasons
            ):
                return "失败"
            if runs["total_count"] > len(runs["check_runs"]):
                return "未完全核实"
            if not reasons:
                return "无检查"
            return "通过" if all(x in ("success", "neutral", "skipped") for x in reasons) else "进行中"
        except Exception:
            return "未知"

    def pr_commits(self, meta, tip, prev):
        """Read only GitHub's PR commits. Never send local object IDs."""
        count = meta.get("commits")
        head = meta["head"]["sha"]
        base = meta.get("base") or {}
        if base.get("ref") != "main" or base.get("sha") != tip or not count or count > 250:
            return []
        if prev and prev.get("sha") == head and prev.get("commit_base") == tip:
            cached = prev.get("commit_shas", [])
            if len(cached) == count and cached[-1] == head:
                return cached
        try:
            ids = [c["sha"] for c in self.paged(f"pulls/{meta['number']}/commits")]
            if (
                len(ids) == count == len(set(ids))
                and ids[-1] == head
                and tip not in ids
                and all(re.fullmatch("[0-9a-f]{40}", h) for h in ids)
            ):
                return ids
        except (Unavailable, KeyError, TypeError):
            pass  # The local commit graph may still prove membership.
        return []

    def pr(self, item, main, prev):
        from versions import version, manifests

        num = item["number"]
        head = item["head"]["sha"]
        meta = self.api(f"pulls/{num}")
        if meta["head"]["sha"] != head or meta["state"] != "open":
            raise Unavailable("PR 正在变化，请刷新")
        conflict = {True: "无冲突", False: "有冲突", None: "待判定"}[meta.get("mergeable")]
        if prev and prev.get("sha") == head and prev.get("complete"):
            versions = prev["versions"]
            complete = True
        else:
            changed = list(self.paged(f"pulls/{num}/files"))
            if len(changed) != meta["changed_files"]:
                raise Unavailable("PR 文件列表不完整")
            paths = [
                e[k][7:]
                for e in changed
                for k in ("filename", "previous_filename")
                if e.get(k, "").startswith("skills/")
            ]
            keys = set(manifests(paths)) | set(main["versions"])
            names = set()
            for p in paths:
                if "/" not in p:
                    continue
                names.add(
                    max((n for n in keys if p.startswith(n + "/")), key=len, default=p.split("/")[0])
                )
            versions = {}
            complete = True
            for name in sorted(names):

                def get(k):
                    path = "skills/" + name + "/" + k
                    x = next((e for e in changed if e["filename"] == path), None)
                    if x and x["status"] == "removed":
                        return b""
                    if k != "SKILL.md" and not x and (name + "/" + k) not in main["files"]:
                        return b""
                    data = self.api("contents/" + quote(path) + "?ref=" + head)
                    return (
                        base64.b64decode(data["content"])
                        if data["encoding"] == "base64"
                        else self.blob(data["sha"])
                    )

                try:
                    if any(
                        e["filename"] == "skills/" + name + "/SKILL.md" and e["status"] == "removed"
                        for e in changed
                    ):
                        versions[name] = "移除技能"
                    else:
                        versions[name] = version(name, get)[0]
                except Exception:
                    versions[name] = "未知"
                    complete = False
        branch = (
            item["head"].get("ref", "")
            if project_id((item["head"].get("repo") or {}).get("full_name", ""))
            else ""
        )
        commits = self.pr_commits(meta, main["sha"], prev) if branch else []
        return dict(
            num=num,
            branch=branch,
            commit_base=main["sha"],
            commit_shas=commits,
            state="open",
            title=item["title"],
            sha=head,
            versions=versions,
            checks=self.checks(head),
            conflict=conflict,
            draft=item.get("draft", False),
            complete=complete,
        )

    def pulls(self, main, previous):
        items = list(self.paged("pulls?state=open&base=main"))
        old = {p["num"]: p for p in previous.get("items", [])}
        with cf.ThreadPoolExecutor(5) as ex:
            recent = ex.submit(
                self.api, "pulls?state=closed&base=main&sort=updated&direction=desc&per_page=50"
            )
            jobs = [ex.submit(self.pr, item, main, old.get(item["number"])) for item in items]
            results = [job.result() for job in jobs]
        # Also detect PRs merged between two polls.
        closed = recent.result()
        merged = {str(c["number"]): c["merged_at"] for c in closed if c.get("merged_at")}
        for num in old.keys() - {p["num"] for p in results}:
            if str(num) not in merged:
                m = self.api(f"pulls/{num}")
                if m.get("merged_at"):
                    merged[str(num)] = m["merged_at"]
        history = {p["num"]: p for p in previous.get("closed", [])}
        for p in closed:
            h = p.get("head") or {}
            history[p["number"]] = dict(
                num=p["number"],
                state="closed",
                merged=p.get("merged_at"),
                merge_sha=p.get("merge_commit_sha"),
                title=p.get("title", ""),
                sha=h.get("sha", ""),
                branch=h.get("ref", "")
                if project_id((h.get("repo") or {}).get("full_name", ""))
                else "",
                versions=next(
                    (
                        v["versions"]
                        for v in (old.get(p["number"]), history.get(p["number"]))
                        if v and v.get("sha") == h.get("sha")
                    ),
                    {},
                ),
            )
        try:
            branches = {b["name"]: b["commit"]["sha"] for b in self.paged("branches")}
        except Exception:
            branches = None
        return dict(
            items=results,
            merged=merged,
            checked=time.time(),
            ref=main["sha"],
            closed=sorted(history.values(), key=lambda v: -v["num"]),
            branches=branches,
        )
