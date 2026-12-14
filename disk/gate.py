"""删除闸门：只删本次候选、且用户勾过的项，每项过五道复核，逐项记账。

自研实现。借鉴的只是「先复核、再动手、失败不吞」这套工程方法，
没有复制任何第三方源码。

五道复核：
  1. 必须出现在本次扫描的候选清单里（后端自己认，不信前端传来的路径）
  2. keep 档 / 保护名单内的，一律不删
  3. 路径已经不存在的，标 gone，不算删
  4. 用户自己的文件（大文件/大文件夹）如果在扫描之后被改过（mtime 差 > 2 秒），跳过，
     因为那不是刚才看到的同一份东西了。缓存类不做这道检查——缓存本来天天在变
  5. 规则里点名会占用它的程序，现在还在运行，就跳过并说明先退出

删法：
  一律永久删除，不进回收站，删了找不回来；界面必须先弹「永久删除」提醒并拿到确认。
  contents 只清目录内容、保留目录本身
"""

import ctypes
import os
import shutil
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

from . import boundary
from .scan import running_apps


def size_of(path):
    """删前再量一次，避免拿扫描时的旧数字糊弄人。失败就返回 0，不假装知道。"""
    p = Path(path)
    if p.is_file():
        try:
            return p.stat().st_size
        except OSError:
            return 0
    total = 0
    stack = [str(p)]
    while stack:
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
                        pass
        except OSError:
            pass
    return total


def _rmtree(path):
    """删目录，把删不掉的孩子收进 failed，不让一个占用文件打断整批。"""
    failed = []

    def on_fail(func, p, exc):
        failed.append(p)

    try:
        shutil.rmtree(path, onexc=on_fail)                # Python 3.12+
    except TypeError:
        shutil.rmtree(path, onerror=on_fail)
    return failed


def _delete_contents(path):
    failed = []
    try:
        names = os.listdir(path)
    except OSError:
        return [path]
    for name in names:
        sub = os.path.join(path, name)
        try:
            if os.path.islink(sub) or os.path.isfile(sub):
                os.remove(sub)
            else:
                failed.extend(_rmtree(sub))
        except OSError:
            failed.append(sub)
    return failed


def _disk_free(drive=None):
    letter = (drive or os.environ.get("SystemDrive", "C:"))[:1].upper()
    try:
        return shutil.disk_usage(letter + ":\\").free
    except OSError:
        return 0


def _item_drive(path):
    """按路径首字母认盘；认不出来返回 None，让 _disk_free 回退系统盘。"""
    try:
        p = os.path.splitdrive(str(path))[0]
        return p[:1].upper() or None
    except Exception:
        return None


def _drifted(item):
    """用户文件在扫描后被改动了吗？缓存不做这道判断。"""
    if item.get("kind") not in ("large-file", "large-dir"):
        return False
    was = item.get("mtimeAtScan")
    if not was:
        return False
    try:
        now = os.stat(item["path"]).st_mtime
    except OSError:
        return False
    return abs(now - was) > 2


def execute(items, picked_ids, progress=None):
    """按勾选的 id 永久删除。items 是后端自己保存的本次候选，前端只递 id。

    一律直接删、不进回收站，删了找不回来；所以界面上必须先弹出
    「永久删除」的提醒，用户确认后才会走到这里。五道复核一道不少。
    """
    picked = set(str(i) for i in (picked_ids or []))
    todo = sorted((it for it in items if it.get("id") in picked),
                  key=lambda x: -float(x.get("sizeBytes") or 0))

    rows = []
    total = len(todo)
    free_before = _disk_free(_item_drive(todo[0]["path"]) if todo else None)
    procs = None

    def say(done, name):
        if progress:
            progress(done, total, name)

    for n, it in enumerate(todo, 1):
        say(n - 1, it.get("name") or it["path"])
        row = {"id": it.get("id"), "name": it.get("name") or Path(it["path"]).name,
               "path": it["path"], "size": 0, "status": "failed", "msg": ""}
        path = it["path"]

        # 闸 2：不动 keep 与受保护项（权限边界里的「有兜底」，在这里再拦一次）
        if not boundary.deletable(it):
            row["status"], row["msg"] = "skipped", "保护名单/不建议清理，已跳过"
            rows.append(row)
            say(n, row["name"])
            continue

        # 闸 3：扫描完到动手之间，路径可能没了
        if not os.path.exists(path):
            row["status"], row["msg"] = "gone", "扫描之后这个路径已经不在了"
            rows.append(row)
            say(n, row["name"])
            continue

        # 闸 4：用户文件被改过就不动
        if _drifted(it):
            row["status"], row["msg"] = "changed", "扫描之后被改动过，为安全跳过；建议重新扫描"
            rows.append(row)
            say(n, row["name"])
            continue

        # 闸 5：点名会占用它的程序还在跑
        running = it.get("appsRunning") or []
        if running:
            if procs is None:
                procs = running_apps()
            still = [a for a in running if a.lower() in procs]
            if still:
                row["status"], row["msg"] = "busy", "先退出 %s 再清理" % "、".join(still)
                rows.append(row)
                say(n, row["name"])
                continue

        row["size"] = size_of(path)
        if it.get("mode") == "contents":
            failed = _delete_contents(path)
            if not failed:
                row["status"], row["msg"] = "done", "目录内容已清空，目录本身保留"
            else:
                row["status"], row["msg"] = "partial", "%d 个文件正被占用，已跳过" % len(failed)
        else:
            if os.path.isdir(path) and not os.path.islink(path):
                failed = _rmtree(path)
                if not os.path.exists(path):
                    failed = []
            else:
                try:
                    os.remove(path)
                    failed = []
                except OSError:
                    failed = [path]
            if failed:
                row["status"], row["msg"] = "failed", "删不掉，可能被占用"
            else:
                row["status"], row["msg"] = "done", "已删除"
        rows.append(row)
        say(n, row["name"])

    free_after = _disk_free()
    return _summary(rows, free_before, free_after)


# ---------------- 回收站：只读统计 + 清空 ----------------
# 腾空间自己不再往回收站放东西。这里只管用户回收站里原有的东西：
# 清空是永久删除，会连带用户自己之前扔进去的文件，所以接口必须带 confirm，界面必须写明白。

class _RBInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD),
                ("i64Size", ctypes.c_longlong),
                ("i64NumItems", ctypes.c_longlong)]


try:
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _shell32.SHQueryRecycleBinW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(_RBInfo)]
    _shell32.SHQueryRecycleBinW.restype = ctypes.c_long
except Exception:                                          # 非 Windows / 缺库时降级，不炸导入
    _shell32 = None


def trash_info():
    """回收站现在有多少项、占多大。只读；失败就如实说不知道，不猜数字。"""
    if _shell32 is None:
        return {"ok": False, "items": 0, "bytes": 0}
    try:
        info = _RBInfo()
        info.cbSize = ctypes.sizeof(_RBInfo)
        if _shell32.SHQueryRecycleBinW(None, ctypes.byref(info)) != 0:
            return {"ok": False, "items": 0, "bytes": 0}
        return {"ok": True, "items": int(info.i64NumItems), "bytes": int(info.i64Size)}
    except Exception:
        return {"ok": False, "items": 0, "bytes": 0}


def _user_sid():
    """当前登录用户的 SID，用来认出各盘回收站里属于这个用户的那个目录。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    adv.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)]
    adv.GetTokenInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                        ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    token = ctypes.c_void_p()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        return ""
    try:
        n = ctypes.c_ulong(0)
        adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(n))    # 1 = TokenUser
        buf = ctypes.create_string_buffer(max(8, n.value))
        if not adv.GetTokenInformation(token, 1, buf, n, ctypes.byref(n)):
            return ""
        sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        text = ctypes.c_wchar_p()
        if not adv.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            return ""
        try:
            return text.value or ""
        finally:
            k32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        k32.CloseHandle(token)


def _clear_attrs(path):
    """回收站里的文件常带只读/隐藏/系统属性，不清掉就删不了。"""
    try:
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x80)     # FILE_ATTRIBUTE_NORMAL
    except Exception:
        pass


def _remove_bin_entry(path, is_dir):
    """删掉回收站里的一个条目。删不掉先把属性清掉再试一次。返回是否删掉。"""
    for attempt in (1, 2):
        try:
            if is_dir:
                failed = _rmtree(path)
                if failed:
                    if attempt == 2:
                        return False
                    for f in failed:
                        _clear_attrs(f)
                    continue                       # 属性清掉了，再来一次
            else:
                os.remove(path)
            return True
        except OSError:
            if attempt == 2:
                return False
            _clear_attrs(path)
    return False


def _empty_bin_dirs(sid):
    """把各盘回收站目录里属于当前用户的条目直接删掉。

    返回 (删掉几个, 没删掉几个, 是否一开头就删不动)。
    一开头就连着 20 个删不动，就不再往下试了：几万个条目逐个试要等一分多钟，
    结果不会变。这种情况多半是安全软件在保护回收站里的文件。
    """
    done = left = streak = 0
    blocked = False
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        mine = os.path.join(letter + ":\\", "$Recycle.Bin", sid)
        if not os.path.isdir(mine):
            continue
        try:
            names = os.listdir(mine)
        except OSError:
            continue
        for name in names:
            if name.lower() == "desktop.ini":
                continue
            p = os.path.join(mine, name)
            if _remove_bin_entry(p, os.path.isdir(p) and not os.path.islink(p)):
                done += 1
                streak = 0
            else:
                left += 1
                streak += 1
                if not done and streak >= 20:
                    blocked = True
                    break
        if blocked:
            break
    return done, left, blocked


# 本机可能在运行的安全软件：进程名 → 给用户看的名字
_GUARDS = (("QQPCRTP", "腾讯电脑管家"), ("MsMpEng", "Windows 安全中心"),
           ("360tray", "360安全卫士"), ("HipsDaemon", "火绒安全"))


def _running_guards():
    """本机正在运行哪些安全软件。只是如实列出，不替用户下结论。"""
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                             errors="ignore", timeout=15, creationflags=0x08000000).stdout
    except Exception:
        return []
    return [title for proc, title in _GUARDS if proc.lower() + ".exe" in out.lower()]


def _empty_via_shell():
    """交给 Windows 自己的「清空回收站」来做，不自己删文件。

    Windows 会弹出它自己的确认框，用户点「是」才会清空。这一步是异步的：
    这里只负责把它叫起来，不等结果，也不替用户点确认。
    """
    script = ("$v = (New-Object -ComObject Shell.Application).Namespace(10).Self.Verbs()"
              " | Where-Object { $_.Name -match '清空|Empty' } | Select-Object -First 1;"
              " if ($v) { $v.DoIt() }; Start-Sleep -Seconds 180")
    try:
        subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                          "-Command", script],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=0x08000008)            # 不开窗口，不跟着本程序一起被关
    except Exception as exc:
        return False, "没能叫起 Windows 的清空回收站（%s）" % exc
    return True, "已交给 Windows 清空，请在它弹出的确认框里点「是」"


def empty_trash(via_shell=False):
    """清空当前用户的回收站。返回 (是否成功, 说明, 是否被拦住)。

    不走系统的「清空回收站」接口：回收站里有几万项时，那个接口会卡住很久
    且不返回。这里改为直接删掉各盘回收站目录里属于当前用户的条目，这就是
    「清空」实际做的事；被占用的条目删不掉，会如实报数。

    一开头就删不动时不硬撑：如实告诉用户「帧藏删不动」，并列出本机在运行的
    安全软件。via_shell=True 则改为交给 Windows 自己来清空。
    """
    sid = _user_sid()
    if not sid.startswith("S-1-"):
        return False, "认不出当前用户的回收站，没有动", False
    if via_shell:
        ok, msg = _empty_via_shell()
        return ok, msg, False
    done, left, blocked = _empty_bin_dirs(sid)
    try:
        _shell32.SHUpdateRecycleBinIcon()                 # 让桌面图标跟着刷新
    except Exception:
        pass
    if blocked:
        guards = _running_guards()
        msg = "帧藏删不动回收站里的文件：连着试了 20 个都被拒绝。" \
              "多半是安全软件在保护回收站里的文件。"
        if guards:
            msg += "本机正在运行：" + "、".join(guards) + "。可以把帧藏加进它的信任区后再试。"
        return False, msg, True
    if left:
        return False, "删掉了 %d 项，还有 %d 项正被占用或没有权限，没删掉" % (done, left), False
    return True, "回收站已清空，共删除 %d 项" % done, False


def _summary(rows, free_before, free_after):
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    deleted = sum(r["size"] for r in rows if r["status"] == "done")
    freed = max(0, free_after - free_before)
    if deleted > freed:
        # 删的量不大时，磁盘差会被后台写入吃掉，退回按项统计
        freed = deleted
    return {
        "at": time.time(),
        "freed": freed,                  # 真释放：删掉的都算
        "deleted": deleted,
        "partial": sum(r["size"] for r in rows if r["status"] == "partial"),
        "counts": counts,
        "rows": rows,
    }
