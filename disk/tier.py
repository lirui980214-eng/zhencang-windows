"""定档与保护判定：三档（primary / optional / keep）+ 保护名单。

硬规则（照项目方法重写，不是照抄别人的代码）：
1. 命中保护名单一律 keep，用户白名单优先。
2. 用户自己的文件（大文件、大文件夹）最高只能 optional，永远不进 primary。
3. 版本库（.git / .svn / .hg）一律 keep。
"""

import os
from pathlib import Path

from .scan import expand

_CATEGORY = {
    "temp": "系统", "crashdumps": "系统",
    "chrome-cache": "浏览器", "edge-cache": "浏览器",
    "gradle-cache": "开发工具", "npm-cache": "开发工具", "pip-cache": "开发工具",
    "playwright-browsers": "开发工具",
    "jianying-cache": "应用缓存", "everything-index": "应用缓存",
}


def _resolved(raw):
    p = expand(raw)
    try:
        return p.resolve()
    except OSError:
        return p


def _exempt(path, rules):
    """规则里的 exempt：允许穿过受保护的上一层（例如 Microsoft 整体保护，但 Edge 缓存放行）。"""
    rp = os.path.normcase(str(path))
    for raw in rules.get("exempt", []):
        ep = os.path.normcase(str(_resolved(raw)))
        if rp == ep or rp.startswith(ep + os.sep):
            return True
    return False


def is_protected(path, rules, extra=None):
    p = _resolved(path)
    rp = os.path.normcase(str(p))

    for raw in (extra or []):
        ep = os.path.normcase(str(_resolved(raw)))
        if ep and (rp == ep or rp.startswith(ep + os.sep)):
            return True

    if _exempt(p, rules):
        return False

    for raw in rules.get("protected", []):
        prot = _resolved(raw)
        np_ = os.path.normcase(str(prot))
        if rp == np_ or rp.startswith(np_ + os.sep):      # 自己就在受保护区里
            return True
        if np_.startswith(rp + os.sep):                   # 要删的东西里装着受保护区
            return True
    return False


def category(item):
    if item["kind"] in ("large-file", "large-dir"):
        return "用户文件"
    return _CATEGORY.get(item.get("ruleId") or "", "应用缓存")


def decide_all(items, rules, extra_protect=None):
    """给每项补 tier / protected / title / category，返回按档位归好的统计。"""
    for it in items:
        prot = is_protected(it["path"], rules, extra_protect)
        it["protected"] = prot
        if prot:
            it["tier"] = "keep"
            it["why"] = "在保护名单里，永远不会被清理。"
        else:
            tier = it.get("defaultTier") or "optional"
            if it["kind"] in ("large-file", "large-dir") and tier == "primary":
                tier = "optional"                        # 用户文件不许进首要清理
            if it["kind"] == "large-dir":
                name = Path(it["path"]).name
                if name in (".git", ".svn", ".hg") or (Path(it["path"]) / ".git").exists():
                    tier = "keep"
                    it["why"] = "版本库/项目仓库，删了会丢历史记录。"
            it["tier"] = tier
        it["category"] = category(it)

    counts = {"primary": 0, "optional": 0, "keep": 0}
    reclaim = 0
    for it in items:
        counts[it["tier"]] = counts.get(it["tier"], 0) + 1
        if it["tier"] in ("primary", "optional") and not it.get("protected"):
            reclaim += it["sizeBytes"]
    return {"counts": counts, "reclaim": reclaim}
