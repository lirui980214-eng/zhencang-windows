"""腾空间配置与守护。

配置落盘在客户端数据目录的 disk_config.json：多盘阈值与开关、提醒频率、
提醒冷却、白名单。守护是一个后台线程，只按间隔读剩余空间——
不调模型、不读文件内容、不删东西。

界面上没有设置页：检查频率、提醒冷却按 FIXED_SETTINGS 固定，接口不再接受修改；
规则库与保护名单在 rules_win.json（26 条规则 / 28 项保护），由扫描与删除两处读取。
"""

import ctypes
import json
import os
import shutil
import threading
import time
from pathlib import Path

CHECK_KEEP_DAYS = 7
SCAN_KEEP = 10

# 固定设置：没有设置页，这两项也不再从配置文件里读
FIXED_SETTINGS = {"intervalMin": 30, "cooldownHours": 6}

_LK = threading.Lock()
_CFG = None
_PATH = None
_THREAD = None
_STOP = threading.Event()

_DEFAULT = {
    "version": 1,
    "guardOn": True,
    "alertCooldownAt": 0,
    "alert": None,                # {at, letter, free, thr, total} 待前端消费
    "drives": {},                 # "C": {"thresholdGB": 15, "monitor": true}
    "whitelist": [],
    "checks": [],
    "scans": [],
    "events": [],
    "lastCheckAt": 0,
    "lastScanAt": 0,
    "lastScanFree": 0,
    "totalFreed": 0,
}


# ---------------------------------------------------------------- 盘

_FIXED = (2, 3, 4)               # REMOVABLE / FIXED / REMOTE：移动硬盘也要能清


def _drive_type(letter):
    try:
        return int(ctypes.windll.kernel32.GetDriveTypeW(letter + ":\\"))
    except Exception:
        return 3


def list_drives():
    """枚举能读写的盘：字母、可用、总量、已用比。读不到的直接跳过，不猜。"""
    out = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = letter + ":\\"
        if not os.path.exists(root):
            continue
        t = _drive_type(letter)
        if t not in _FIXED:
            continue
        try:
            u = shutil.disk_usage(root)
        except OSError:
            continue
        if not u.total:
            continue
        out.append({"letter": letter, "root": root, "free": u.free,
                    "total": u.total, "used": u.total - u.free,
                    "pct": round((u.total - u.free) / u.total * 100)})
    return out


def default_threshold(total_bytes):
    """新盘默认：总容量的 10%，最多 20 GB，最少 3 GB。"""
    gb = total_bytes / (1024 ** 3) * 0.10
    return round(min(20.0, max(3.0, gb)), 1)


# ---------------------------------------------------------------- 配置

def init(data_dir):
    """由 build_router 调一次，定下配置文件位置。"""
    global _PATH, _CFG
    d = Path(data_dir or ".")
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        d = Path(".")
    _PATH = d / "disk_config.json"
    _CFG = _load()


def _load():
    base = dict(_DEFAULT)
    base["drives"] = {}
    base["checks"] = []
    base["scans"] = []
    if _PATH and _PATH.exists():
        try:
            raw = json.loads(_PATH.read_text(encoding="utf-8"))
            for k, v in raw.items():
                if k in base:
                    base[k] = v
        except (OSError, ValueError):
            pass                              # 配置坏了就用默认，不崩
    return base


def save():
    global _CFG
    if not _PATH or _CFG is None:
        return
    with _LK:
        snap = json.dumps(_CFG, ensure_ascii=False, indent=1)
    try:
        tmp = str(_PATH) + ".tmp"
        Path(tmp).write_text(snap, encoding="utf-8")
        os.replace(tmp, _PATH)
    except OSError:
        pass


def cfg():
    c = dict(_CFG or _DEFAULT)
    c.update(FIXED_SETTINGS)
    return c


def update(patch):
    """只接受认识的键，逐项做类型收敛，脏值一律不写。
    intervalMin / cooldownHours 已固定，传了也不改。"""
    global _CFG
    if _CFG is None:
        return cfg()
    with _LK:
        c = _CFG
        for k in ("guardOn",):
            if k in patch:
                c[k] = bool(patch[k])
        if "whitelist" in patch and isinstance(patch["whitelist"], list):
            c["whitelist"] = [str(x)[:260] for x in patch["whitelist"]][:200]
        if "drives" in patch and isinstance(patch["drives"], dict):
            cur = dict(c.get("drives") or {})
            for letter, v in list(patch["drives"].items())[:26]:
                L = str(letter).upper()[:1]
                if not L.isalpha() or not isinstance(v, dict):
                    continue
                row = dict(cur.get(L) or {})
                if "thresholdGB" in v:
                    try:
                        row["thresholdGB"] = round(max(0.5, min(500.0, float(v["thresholdGB"]))), 1)
                    except (TypeError, ValueError):
                        pass
                if "monitor" in v:
                    row["monitor"] = bool(v["monitor"])
                cur[L] = row
            c["drives"] = cur
        if "clearAlert" in patch:
            c["alert"] = None
        snap = dict(c)
        snap.update(FIXED_SETTINGS)
    save()
    return snap


def drive_cfg(letter, total=None):
    """取某盘的配置，没有就按默认容量算出建议阈值（不落盘，等用户确认）。"""
    c = cfg()
    row = (c.get("drives") or {}).get(str(letter).upper()) or {}
    thr = row.get("thresholdGB")
    if thr is None and total:
        thr = default_threshold(total)
    return {"thresholdGB": thr if thr is not None else 15.0,
            "monitor": row.get("monitor", True)}


def drives_view():
    """前端用的盘列表：容量 + 阈值 + 是否监控 + 高于/低于提醒线。"""
    out = []
    for d in list_drives():
        row = drive_cfg(d["letter"], d["total"])
        thr_bytes = row["thresholdGB"] * (1024 ** 3)
        out.append(dict(d, thresholdGB=row["thresholdGB"], monitor=row["monitor"],
                        low=d["free"] < thr_bytes,
                        freeGB=round(d["free"] / (1024 ** 3), 1),
                        totalGB=round(d["total"] / (1024 ** 3), 1)))
    return out


# ---------------------------------------------------------------- 记录

def add_check(letter, free, total, thr_gb, low):
    with _LK:
        c = _CFG
        if not c:
            return
        now = time.time()
        c["lastCheckAt"] = now
        if low:
            c["alert"] = {"at": now, "letter": letter, "free": free,
                          "total": total, "thr": thr_gb}
        c["checks"] = (c.get("checks") or [])[-800:]
        c["checks"].append({"at": now, "letter": letter, "free": free,
                            "total": total, "thr": thr_gb, "low": bool(low)})
    _trim_checks()
    save()


def _trim_checks():
    with _LK:
        c = _CFG
        if not c:
            return
        cut = time.time() - CHECK_KEEP_DAYS * 86400
        rows = [r for r in (c.get("checks") or []) if (r.get("at") or 0) >= cut]
        c["checks"] = rows[-800:]


def add_scan(summary):
    """summary: {count, primary, optional, keep, reclaim, freed, trashed, limited}"""
    with _LK:
        c = _CFG
        if not c:
            return
        now = time.time()
        c["lastScanAt"] = now
        c["lastScanFree"] = summary.get("freeBytes") or 0
        rows = (c.get("scans") or [])[-SCAN_KEEP:]
        rows.append(dict(summary, at=now))
        c["scans"] = rows
        c["totalFreed"] = int(c.get("totalFreed") or 0) + int(summary.get("freed") or 0)
    save()


def scans():
    with _LK:
        return list((_CFG or {}).get("scans") or [])


def checks():
    _trim_checks()
    with _LK:
        return list((_CFG or {}).get("checks") or [])


def bump_freed(freed):
    global _CFG
    with _LK:
        if _CFG:
            _CFG["totalFreed"] = int(_CFG.get("totalFreed") or 0) + int(freed or 0)
    save()


def add_event(kind, text, size=0):
    """活动记录里的一条（清理 / 提醒之类）。只留最近 40 条。"""
    with _LK:
        c = _CFG
        if not c:
            return
        rows = (c.get("events") or [])[-39:]
        rows.append({"at": time.time(), "kind": kind, "text": text, "bytes": int(size or 0)})
        c["events"] = rows
    save()


def events():
    with _LK:
        return list((_CFG or {}).get("events") or [])


# ---------------------------------------------------------------- 守护

def guard_tick():
    """查一遍所有在监控的盘；低于提醒线且过了冷却期，才留下提醒。"""
    c = cfg()
    if not c.get("guardOn"):
        return None
    now = time.time()
    cooldown = float(c.get("cooldownHours") or 6) * 3600
    quiet = now - float(c.get("alertCooldownAt") or 0) < cooldown
    hit = None
    for d in list_drives():
        row = drive_cfg(d["letter"], d["total"])
        if not row["monitor"]:
            continue
        low = d["free"] < row["thresholdGB"] * (1024 ** 3)
        add_check(d["letter"], d["free"], d["total"], row["thresholdGB"], low)
        if low and not quiet and hit is None:
            hit = d["letter"]
    if hit:
        with _LK:
            if _CFG:
                _CFG["alertCooldownAt"] = now
        save()
    return hit


def start_guard():
    """起一个后台线程，按 intervalMin 检查。重复调用不会起第二个。"""
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    _STOP.clear()

    def loop():
        nxt = time.time() + 20          # 启动 20 秒后先查一次，让首屏就有记录
        while not _STOP.is_set():
            try:
                if time.time() >= nxt:
                    guard_tick()
                    iv = max(5, int(cfg().get("intervalMin") or 30)) * 60
                    nxt = time.time() + iv
            except Exception:
                nxt = time.time() + 60
            _STOP.wait(15)

    _THREAD = threading.Thread(target=loop, daemon=True, name="disk-guard")
    _THREAD.start()


def next_check_at():
    c = cfg()
    return float(c.get("lastCheckAt") or 0) + max(5, int(c.get("intervalMin") or 30)) * 60

