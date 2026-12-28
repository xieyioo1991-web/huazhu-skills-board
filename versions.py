import re, json

LABELS = {
    "shear-wall-dwg": "剪力墙出图",
    "concrete-frame-dwg": "框架出图",
    "masonry-dwg": "砌体出图",
    "pkpm-masonry-modeling": "砌体 PKPM 建模",
    "villa-frame-pkpm-modeling": "框架 PKPM 建模",
    "stair-drawing-conversion": "楼梯转换",
    "pkpm-to-bimcraft": "PKPM 转 BIMcraft",
    "architectural-annotation-rules": "建筑标注规则",
    "architectural-door-window": "建筑门窗",
    "architectural-elevation-workflow": "建筑立面",
    "architectural-plan-automation": "建筑平面",
    "architectural-section-automation": "建筑剖面",
    "architectural-stair-details": "建筑楼梯详图",
    "construction-drawing-review": "施工图校审",
    "electrical-dwg": "电气施工图",
    "huazhu-structural-detail": "结构大样",
    "stair-drawing-conversion-mac": "Mac 楼梯转换",
    "water-legend": "给排水施工图",
}


def label(n):
    key = n.split("/")[-1]
    return LABELS.get(key, key)


def manifests(paths):
    return sorted({p[:-9] for p in paths if re.fullmatch(r"[^/]+(?:/extensions/[^/]+)?/SKILL\.md", p)})


def version(name, get):
    raw = get("SKILL.md").decode("utf-8-sig", errors="replace")[:18000]
    if not raw:
        return ["缺少入口", "SKILL.md 未找到或为空"]
    special = {
        "architectural-elevation-workflow": "runtime/current.json",
        "electrical-dwg": "runtime/version.json",
        "water-legend": "VERSION",
        "architectural-stair-details": "VERSION",
    }
    if name in special:
        k = special[name]
        d = get(k)
        if d:
            try:
                value = d.decode("utf-8-sig").strip()
                if k.endswith(".json"):
                    value = str(json.loads(value)["version"])
                if re.fullmatch(r"[\w.+-]{1,70}", value):
                    return [value, k]
            except (ValueError, KeyError, TypeError):
                pass
            return ["无效版号", k]
    if raw.startswith("---"):
        fm = re.split(r"(?m)^---\s*$", raw, maxsplit=2)
        if len(fm) > 2:
            match = re.search(r"""(?m)^[ \t]*version:[ \t]*["']?([\w.+-]+)""", fm[1])
            if match:
                return [match[1], "SKILL.md · version"]
    patt = r"(?:本版本|华筑平面|当前规范执行版为|正式版本|当前版本|本机版本|独立版本|水施统一版本|## 电气)[\s*\x60（:：]{1,12}(20\d{2}[\d.\-]+(?:[a-z]+\-[a-z0-9]+)?)"
    match = re.search(patt, raw)
    if match:
        return [match[1], "SKILL.md · 正文"]
    return ["未独立标版" if "/" in name else "未标版", "按文件内容核验"]
