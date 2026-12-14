"""只读扫描：已知缓存（规则库）+ 大文件 + 大文件夹 → 候选清单。

不删除任何东西。每一路都带超时预算，超时的那一路把 limited 标出来，
前端提示「这一类没扫完，结果可能不全」，绝不假装扫完整了。
"""

import glob
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import discover

MB = 1024 * 1024

# 每一路的时间预算（秒）。机械盘上的大目录靠这个兜底。
BUDGET = {"known": 60, "discover": 45, "large-file": 120, "large-dir": 180}


def _user_env(name):
    """进程环境里没有的变量，去用户环境变量（注册表 HKCU\\Environment）找。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return os.path.expandvars(str(winreg.QueryValueEx(k, name)[0]))
    except (OSError, ImportError):
        return ""


# 客户端会把 LOCALAPPDATA / APPDATA / TEMP 重定向到自己的 anime-home 隔离目录，
# 直接读进程环境会把整条已知缓存规则指到不存在的路径（页面上表现为「只扫出两条」）。
# 这几个语义固定的变量按用户主目录还原成真实路径，其余变量照常读环境、缺失再查注册表。
_HOME_VARS = {
    "LOCALAPPDATA": ("AppData", "Local"),
    "APPDATA": ("AppData", "Roaming"),
    "TEMP": ("AppData", "Local", "Temp"),
    "TMP": ("AppData", "Local", "Temp"),
}


def expand(raw):
    """展开 %VAR% 与 ~，统一成绝对路径。"""
    home = os.path.expanduser("~")

    def repl(m):
        key = m.group(1).upper()
        if key in _HOME_VARS:
            return os.path.join(home, *_HOME_VARS[key])
        if key == "USERPROFILE":
            return home
        return os.environ.get(m.group(1)) or _user_env(m.group(1)) or m.group(0)

    s = re.sub(r"%([^%]+)%", repl, os.path.expanduser(str(raw)))
    return Path(os.path.expandvars(s)).absolute()


def expand_many(raw):
    """一条规则路径可能带通配（Firefox 每个配置文件一份），展开成多条。"""
    p = str(expand(raw))
    if "*" in p or "?" in p:
        return [Path(x) for x in glob.glob(p)] or [Path(p)]
    return [Path(p)]


def _walk_size(root, deadline):
    total, limited = 0, False
    stack = [str(root)]
    while stack:
        if time.time() > deadline:
            return total, True
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        limited = True
        except OSError:
            limited = True
    return total, limited


def du(path, deadline):
    p = Path(path)
    if p.is_file():
        try:
            return p.stat().st_size, False
        except OSError:
            return 0, True
    return _walk_size(p, deadline)


def last_used(path):
    """目录取第一层子项里最新的修改时间（够快也够准）；文件取访问与修改里较晚的。"""
    p = Path(path)
    try:
        mt = p.stat().st_mtime
        at = p.stat().st_atime
    except OSError:
        return None
    if p.is_dir():
        try:
            for child in list(os.scandir(p))[:300]:
                try:
                    mt = max(mt, child.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    pass
        except OSError:
            pass
        return mt
    return max(mt, at)


def _dir_sizes(root, depth, deadline):
    """root 下深度 ≤ depth 的每个目录占用。返回 None = 超时。"""
    sizes = {}
    for cur, _dirs, files in os.walk(root, onerror=lambda e: None):
        if time.time() > deadline:
            return None
        rel = Path(cur).relative_to(root)
        n = 0
        for f in files:
            try:
                n += os.lstat(os.path.join(cur, f)).st_size
            except OSError:
                pass
        parts = rel.parts
        for k in range(0, min(len(parts), depth) + 1):
            key = str(root.joinpath(*parts[:k]))
            sizes[key] = sizes.get(key, 0) + n
    return [(v, k) for k, v in sizes.items()]


def _inside(path, parents):
    rp = os.path.normcase(os.path.realpath(str(path)))
    for par in parents:
        pp = os.path.normcase(os.path.realpath(str(par)))
        if rp == pp or rp.startswith(pp + os.sep):
            return True
    return False


def running_apps():
    """正在运行的进程名集合。取不到就返回空集，宁可少提示也不要误拦。"""
    try:
        import subprocess
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True,
                             text=True, timeout=20, creationflags=0x08000000).stdout
        names = set()
        for line in out.splitlines():
            if line.startswith('"'):
                names.add(line.split('","')[0].strip('"').lower())
        return names
    except Exception:
        return set()


def scan(rules, progress=None, cancelled=None, extra_protect=None, drive=None):
    """跑完返回 {scannedAt, freeBytes, totalBytes, items, limited[]}。

    drive 只决定容量与阈值看哪块盘（"C"/"D"…），扫描范围仍按规则库与常用目录走，
    不会为了换一块盘就去遍历整盘根目录。
    """

    def say(msg, pct=None):
        if progress:
            progress(msg, pct)

    def stop():
        return bool(cancelled and cancelled())

    extra_protect = list(extra_protect or [])
    procs = running_apps()
    items, seen = [], set()
    limited_flags = []

    def add(item):
        key = os.path.normcase(os.path.realpath(item["path"]))
        if key in seen:
            return
        seen.add(key)
        items.append(item)

    # ---------- 1) 知识库里的已知缓存 ----------
    say("扫描已知缓存目录…", 2)
    known = []
    report = []
    for rule in rules.get("rules", []):
        for pat in rule.get("paths", []):
            for p in expand_many(pat):
                ok = p.exists()
                report.append({"id": rule["id"], "name": rule["name"], "raw": pat,
                               "path": str(p), "exists": ok, "sizeMB": None, "hit": False,
                               "minMB": rule.get("minMB", 0)})
                if ok:
                    known.append((rule, p))
    if known:
        with ThreadPoolExecutor(6) as pool:
            sizes = list(pool.map(lambda rp: du(rp[1], time.time() + BUDGET["known"] / 3), known))
        for (rule, path), (size, limited) in zip(known, sizes):
            row = next((r for r in report if r["path"] == str(path)), None)
            if row:
                row["sizeMB"] = round(size / MB, 1)
            if limited:
                limited_flags.append(rule["name"])
            if size < rule.get("minMB", 50) * MB:
                continue
            if row:
                row["hit"] = True
            apps = [a for a in rule.get("apps", []) if a.lower() in procs]
            add({
                "path": str(path), "sizeBytes": size, "kind": "known-cache",
                "ruleId": rule["id"], "name": rule["name"], "mode": rule.get("mode", "contents"),
                "defaultTier": rule.get("tier", "primary"), "rebuild": rule.get("rebuild", True),
                "why": rule.get("why", ""), "appsRunning": apps,
                "lastUsed": last_used(path), "scanLimited": limited,
            })
    if stop():
        return _finish(items, limited_flags, rules, report, drive)
    say("扫描已知缓存目录… 完成", 12)

    # ---------- 1.5) 装什么才扫什么：已装软件自己的数据目录里找缓存 ----------
    say("按已装软件找缓存…", 13)
    try:
        protect = [str(expand(x)) for x in rules.get("protected", [])]
        found = discover.find(
            minMB=50, protect=protect + [str(expand(x)) for x in extra_protect],
            skip=[i["path"] for i in items], budget=BUDGET["discover"],
            roots=[str(expand("%LOCALAPPDATA%")), str(expand("%APPDATA%"))])
        for f in found:
            add({"path": f["path"], "sizeBytes": int(f["sizeMB"] * MB), "kind": "known-cache",
                 "ruleId": "__discover", "name": f["name"], "mode": "contents",
                 "defaultTier": "optional", "rebuild": True,
                 "why": "由「已装软件自动发现」找到的缓存：删掉后下次使用会自动重建；"
                        "程序正在运行时，被占用的文件会跳过。",
                 "appsRunning": [], "lastUsed": last_used(f["path"]), "scanLimited": False})
            report.append({"id": "__discover", "name": "已装软件自动发现", "software": f["name"],
                           "raw": "「装什么才扫什么」", "path": f["path"], "exists": True,
                           "sizeMB": f["sizeMB"], "hit": True, "minMB": 0})
    except Exception:
        pass
    say("按已装软件找缓存… 完成", 14)

    # ---------- 2) 常用目录里的大文件 ----------
    ls = rules.get("largeScan", {})
    excl = [expand(x) for x in ls.get("excludeUnder", [])]
    roots = [expand(x) for x in ls.get("dirRoots", [])]
    roots = [r for r in roots if r.is_dir()]
    say("查找大文件…", 15)
    deadline = time.time() + BUDGET["large-file"]
    big_files, cut = [], False
    for base in roots:
        if stop():
            break
        for cur, dirs, files in os.walk(base, onerror=lambda e: None):
            if time.time() > deadline:
                cut = True
                break
            dirs[:] = [d for d in dirs if not d.startswith(".") and _inside(os.path.join(cur, d), excl) is False]
            for f in files:
                p = os.path.join(cur, f)
                try:
                    if os.lstat(p).st_size > ls.get("fileMinMB", 500) * MB:
                        big_files.append(p)
                except OSError:
                    pass
        if cut:
            break
    for p in big_files:
        if _inside(p, excl):
            continue
        try:
            size = os.stat(p).st_size
        except OSError:
            continue
        add({"path": p, "sizeBytes": size, "kind": "large-file", "name": Path(p).name, "mode": "whole",
             "defaultTier": "optional", "rebuild": False, "why": "你自己的文件，删了就找不回来，确认不再需要再动。",
             "appsRunning": [], "lastUsed": last_used(p), "scanLimited": False})
    if cut:
        limited_flags.append("大文件")
    if stop():
        return _finish(items, limited_flags, rules, report, drive)
    say("查找大文件… 完成", 35)

    # ---------- 3) 常用目录里的大文件夹 ----------
    say("统计大文件夹…", 38)
    deadline = time.time() + BUDGET["large-dir"]
    for root in roots:
        if stop():
            break
        rows = _dir_sizes(root, ls.get("dirDepth", 2), deadline)
        if rows is None:
            limited_flags.append("大文件夹")
            break
        big = [(s, pth) for s, pth in rows if s >= ls.get("dirMinMB", 1024) * MB and Path(pth) != root]
        big.sort(key=lambda r: -len(r[1]))          # 保留最深的一层，父子不重复
        chosen = []
        for s, pth in big:
            if any(c.startswith(pth + os.sep) for _, c in chosen):
                continue
            chosen.append((s, pth))
        for s, pth in chosen:
            if _inside(pth, excl):
                continue
            add({"path": pth, "sizeBytes": s, "kind": "large-dir", "name": Path(pth).name, "mode": "whole",
                 "defaultTier": "optional", "rebuild": False, "why": "整个文件夹都在这里，删了就找不回来。",
                 "appsRunning": [], "lastUsed": last_used(pth), "scanLimited": False})
    say("统计大文件夹… 完成", 62)

    return _finish(items, limited_flags, rules, report, drive)


def _finish(items, limited_flags, rules, report, drive=None):
    # 大文件夹若已经包含着别的候选项，就不再整体列出：避免重复计算，也避免把项目文件夹当清理目标
    paths = [os.path.normcase(os.path.realpath(x["path"])) for x in items]
    keep = []
    for x, rp in zip(items, paths):
        if x["kind"] == "large-dir" and any(o != rp and o.startswith(rp + os.sep) for o in paths):
            continue
        keep.append(x)
    for x in keep:
        if x["kind"] == "large-dir":
            name = Path(x["path"]).name
            if name in (".git", ".svn", ".hg") or (Path(x["path"]) / ".git").exists():
                x["defaultTier"] = "keep"
                x["why"] = "版本库/项目仓库，删了会丢历史记录。"

    keep.sort(key=lambda x: -x["sizeBytes"])
    for i, it in enumerate(keep, 1):
        it["id"] = "d%03d" % i
        it["mtimeAtScan"] = (lambda p: (os.stat(p).st_mtime if os.path.exists(p) else None))(it["path"])
        it["drive"] = _drive_of(it["path"])

    free, total = _disk_status(drive)
    return {"scannedAt": time.time(), "freeBytes": free, "totalBytes": total,
            "thresholdGB": rules.get("thresholdGB", 15),
            "drive": (drive or (os.environ.get("SystemDrive", "C:")[:1])).upper()[:1],
            "items": keep, "limited": limited_flags, "ruleReport": report}


def _drive_of(path):
    """按路径首字母认盘；UNC 之类的认不出来就返回空，不硬猜。"""
    try:
        p = os.path.splitdrive(str(path))[0]
        return p[:1].upper() if p else ""
    except Exception:
        return ""


def _disk_status(drive=None):
    import shutil
    letter = (drive or os.environ.get("SystemDrive", "C:"))[:1].upper()
    try:
        u = shutil.disk_usage(letter + ":\\")
        return u.free, u.total
    except OSError:
        return 0, 0
