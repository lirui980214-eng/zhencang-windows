"""装什么才扫什么：不靠预置规则，直接去已装软件自己的数据目录里找缓存。

思路：软件的数据目录一定落在 %LOCALAPPDATA% / %APPDATA% 的一级目录下，
Chromium / Firefox / Electron 系的应用缓存又都叫 Cache / cache2 / GPUCache /
Code Cache 这些固定名字。所以按「一级目录 + 深度 4 内缓存语义子目录 + 体积门槛」
就能自动认出没写进规则库的软件缓存，新装一个软件也不用补规则。

只负责挑出来，定档与保护判定交给 tier.py，删除仍走 gate.py 的五道闸。
"""

import os
import re
import time

MB = 1024 * 1024

# Chromium / Firefox / Electron 系的缓存目录名
CACHE_DIR_NAMES = re.compile(
    r"^(cache|caches|cache2|cache_data|cacheddata|cached_data|gpucache|"
    r"code cache|shader cache|grshader cache|cachestorage)$", re.I)

# 这些一级目录不是「软件自己的数据目录」，扫进去没意义或本身危险
SKIP_ROOTS = {
    "application data", "history", "temp", "packages", "programs",
    "connecteddevicesplatform", "placeholdertilelogofolder", "publishers",
    "toastnotificationmanagercompat", "package cache", "cef", "d3dscache",
    "crashdumps", "temporary internet files", "appdata",
}


def _norm(path):
    return os.path.normcase(str(path))


def _covered(path, others):
    """path 与已有候选项是否重叠（相同、或在其中、或包含它）。"""
    n = _norm(path)
    for o in others:
        q = _norm(o)
        if n == q or n.startswith(q + os.sep) or q.startswith(n + os.sep):
            return True
    return False


def _size(path, cap=8 * 1024 ** 3):
    total = 0
    for cur, _dirs, files in os.walk(path, onerror=lambda e: None):
        if total > cap:
            return total
        for f in files:
            try:
                total += os.lstat(os.path.join(cur, f)).st_size
            except OSError:
                pass
    return total


def _roots(roots=None):
    """优先用调用方给的真实用户目录：客户端会把 LOCALAPPDATA 重定向到自己的隔离目录。"""
    if roots:
        return [r for r in roots if r and os.path.isdir(r)]
    out = []
    for var in ("LOCALAPPDATA", "APPDATA"):
        base = os.environ.get(var)
        if base and os.path.isdir(base):
            out.append(base)
    return out


def find(minMB=100, max_depth=4, limit=12, budget=45.0, protect=(), skip=(), roots=None):
    """返回 [{name, path, sizeMB, root, depth}]，按体积降序，最多 limit 条。

    protect / skip 里的路径与已有候选项重叠时直接跳过，避免重复列出、
    也避免把保护名单里的东西当缓存。
    """
    deadline = time.time() + budget
    found = []
    skip = list(skip)
    protect = list(protect)

    for base in _roots(roots):
        for root in os.scandir(base):
            if time.time() > deadline:
                break
            try:
                if not root.is_dir() or root.name.startswith("."):
                    continue
            except OSError:
                continue
            if root.name.lower() in SKIP_ROOTS or _covered(root.path, protect):
                continue
            stack = [(root.path, 0)]
            while stack:
                if time.time() > deadline:
                    break
                cur, depth = stack.pop()
                if depth >= max_depth:
                    continue
                try:
                    entries = list(os.scandir(cur))
                except OSError:
                    continue
                for e in entries:
                    try:
                        if not e.is_dir():
                            continue
                    except OSError:
                        continue
                    if CACHE_DIR_NAMES.match(e.name):
                        if _covered(e.path, protect) or _covered(e.path, skip):
                            continue
                        size = _size(e.path)
                        if size >= minMB * MB:
                            found.append({"root": root.name, "name": root.name + " 缓存",
                                          "path": e.path, "depth": depth + 1,
                                          "sizeMB": round(size / MB, 1)})
                    else:
                        stack.append((e.path, depth + 1))

    found.sort(key=lambda r: -r["sizeMB"])
    return found[:limit]
