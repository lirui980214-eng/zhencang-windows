"""清理板块：全盘/指定目录查重，形态对齐 DupFinder（盘选择 → 过滤条件 → 扫描 →
三栏结果：组列表 / 组内文件网格 / 全局标记栏）。

查重分两路，一次扫描同时产出：
- 完全相同（kind=exact）：按大小分桶 → 首尾 64KB 快速指纹 → 整文件 BLAKE2b 确认。
- 相似图片（kind=similar）：8×8 dHash（64 位）+ 汉明阈值（滑杆 0-32），并查集聚类。

保留优先级（帧藏的规矩，比原版多一档）：
先保「储存路径」下那一份 → 再保「库里正在用的那一份」→ 才按组规则
（最早修改 / 最新修改 / 路径最短 / 体积最大）。
"""
import csv
import ctypes
import hashlib
import io
import json
import os
import shutil
import string
import threading
import time

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

# ---------------------------------------------------------------- 常量
SKIP_DIRS = {
    "$Recycle.Bin", "System Volume Information", "node_modules", ".git", ".svn",
    "__pycache__", ".idea", ".vscode", "Windows.old", "$WinREAgent", "Recovery",
}
SKIP_SYSTEM = {
    "Windows", "Program Files", "Program Files (x86)", "ProgramData", "$WinREAgent",
    "Recovery", "System Volume Information", "Windows.old",
    "Temp", "tmp", "Cache", "Cache2", "Code Cache", "GPUCache",
    "Temporary Internet Files", "INetCache", "CrashDumps", "Prefetch",
}
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff",
           ".heic", ".heif", ".avif", ".ico"}
VID_EXT = {".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".m4v", ".mpg", ".mpeg",
           ".ts", ".webm", ".rmvb", ".3gp", ".m2ts", ".mts"}
DOC_EXT = {".md", ".txt", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
           ".csv", ".json", ".xml", ".html", ".htm", ".py", ".js", ".mjs", ".ts",
           ".css", ".java", ".c", ".cpp", ".h", ".hpp", ".go", ".rs", ".rb", ".php",
           ".sql", ".yaml", ".yml", ".ini", ".log", ".srt", ".ass", ".bat", ".ps1",
           ".sh", ".epub"}
AUD_EXT = {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".opus", ".ape",
           ".aiff", ".mid"}
ARC_EXT = {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso", ".cab", ".zst"}

TYPE_LABEL = {"image": "图片", "video": "视频", "doc": "文档",
              "audio": "音频", "archive": "压缩包", "other": "其他"}

QUICK_BLOCK = 64 * 1024         # 首尾各读 64KB 做快速指纹
HASH_CHUNK = 4 * 1024 * 1024
SIM_MAX_IMG = 40000             # 相似模式图片数上限（分块索引比对，4 万张约 4~6 分钟）

_ST = {
    "state": "idle",            # idle | running | done | error
    "phase": "",                # walking | exact | similar | done
    "progress": 0,              # 0-100
    "lib_root": "",
    "roots": [],
    "params": {},
    "total": 0,                 # 扫到的文件总数
    "scanned": 0,
    "read": 0,
    "groups": [],               # exact + similar 合并
    "counts": {"all": 0, "exact": 0, "similar": 0},
    "reclaim": 0,
    "rule": "libfirst",
    "err": "",
    "cur": "",
    "t0": 0,
    "t1": 0,
    "at": "",                   # 上次结果时间
}
_LOCK = threading.Lock()
_THREAD = None


# ---------------------------------------------------------------- 工具
def _norm(p):
    try:
        return os.path.normcase(os.path.abspath(p))
    except Exception:
        return p


_FW_MAP = {"：": ":", "／": "/", "＼": "\\", "＂": '"', "｜": "|",
           "\u200b": "", "\u200c": "", "\u200d": "", "\u3000": " "}


def _clean_user_path(s):
    """用户手填/粘进来的路径：全角符号、斜杠方向、首尾引号、多余反斜杠都归一。"""
    s = str(s or "").strip()
    for a, b in _FW_MAP.items():
        s = s.replace(a, b)
    s = s.strip().strip('"').strip("'").strip()
    s = s.replace("/", "\\")
    while "\\\\" in s:
        s = s.replace("\\\\", "\\")
    if len(s) >= 2 and s[1] == ":":
        s = s[0].upper() + s[1:]
        if len(s) == 2:
            s += "\\"
    while len(s) > 3 and s.endswith("\\"):
        s = s[:-1]
    return s


def _under(child, parent):
    c, p = _norm(child), _norm(parent)
    if not p:
        return False
    if c == p:
        return True
    return c.startswith(p.rstrip("\\/") + os.sep)


def _type_of(path):
    e = os.path.splitext(path)[1].lower()
    if e in IMG_EXT:
        return "image"
    if e in VID_EXT:
        return "video"
    if e in DOC_EXT:
        return "doc"
    if e in AUD_EXT:
        return "audio"
    if e in ARC_EXT:
        return "archive"
    return "other"


def _quick_sig(path, size):
    """首尾各 64KB 的指纹：同尺寸但内容不同的大文件几乎立刻分道。"""
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        h.update(f.read(QUICK_BLOCK))
        if size > QUICK_BLOCK:
            f.seek(max(QUICK_BLOCK, size - QUICK_BLOCK))
            h.update(f.read(QUICK_BLOCK))
    return h.hexdigest()


def _full_hash(path, st):
    """整文件 BLAKE2b；读过的字节计进「已读取」。"""
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        while True:
            b = f.read(HASH_CHUNK)
            if not b:
                break
            h.update(b)
            with _LOCK:
                st["read"] = st.get("read", 0) + len(b)
    return h.hexdigest()


def _walk(roots, st, min_size, types, skip_system):
    """列出候选文件。types 为空 = 全要。"""
    seen = {}
    roots = [r for r in roots if os.path.isdir(r)]
    if not roots:
        return []
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root, topdown=True):
            if st.get("cancel"):
                return list(seen.values())
            drop = set(SKIP_DIRS)
            if skip_system:
                drop |= SKIP_SYSTEM
            dirnames[:] = [d for d in dirnames
                           if d not in drop and not d.startswith("$")]
            with _LOCK:
                st["cur"] = dirpath
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                k = _type_of(p)
                if types and k not in types:
                    continue
                try:
                    s = os.path.getsize(p)
                except OSError:
                    continue
                if s < min_size:
                    continue
                seen[_norm(p)] = (p, s, k)
                with _LOCK:
                    st["total"] = len(seen)
    return list(seen.values())


def _pick_keep(paths, lib_root, rule, db_set=None):
    """保留谁：储存路径 → 库里在用的 → 组规则。"""
    if not paths:
        return None
    in_lib = [p for p in paths if _under(p, lib_root)]
    pool = in_lib
    if not pool and db_set:
        pool = [p for p in paths if _norm(p) in db_set]
    if not pool:
        pool = paths
    if rule == "newest":
        return max(pool, key=lambda p: (os.path.getmtime(p), len(p)))
    if rule == "short":
        return min(pool, key=lambda p: (len(p), p))
    if rule == "big":
        return max(pool, key=lambda p: (os.path.getsize(p), len(p)))
    return min(pool, key=lambda p: (os.path.getmtime(p), len(p)))   # 最早修改


def _mk_group(gid, kind, paths, lib_root, rule, db_set=None):
    files, total, maxone = [], 0, 0
    top = _type_of(paths[0]) if paths else "other"
    for p in paths:
        try:
            s = os.stat(p)
            size, mt = s.st_size, s.st_mtime
        except OSError:
            size, mt = 0, 0
        k = _type_of(p)
        total += size
        if size > maxone:
            maxone = size
            top = k
        files.append({"p": p, "size": size, "mtime": mt, "type": k,
                      "in_lib": _under(p, lib_root),
                      "in_db": bool(db_set) and _norm(p) in db_set})
    keep = _pick_keep([f["p"] for f in files], lib_root, rule, db_set)
    return {"id": gid, "kind": kind, "type": top, "size": maxone, "keep": keep,
            "files": files, "reclaim": max(0, total - maxone)}


# ---------------------------------------------------------------- 盘符
def _drive_list():
    out = []
    try:
        bits = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception:
        bits = 0
    for i, L in enumerate(string.ascii_uppercase):
        if not (bits & (1 << i)):
            continue
        root = L + ":\\"
        dt = ctypes.windll.kernel32.GetDriveTypeW(root)
        if dt not in (2, 3):        # 只看可移动盘 + 本地盘
            continue
        label = ""
        try:
            buf = ctypes.create_unicode_buffer(256)
            vol = ctypes.create_unicode_buffer(256)
            fs = ctypes.create_unicode_buffer(256)
            ctypes.windll.kernel32.GetVolumeInformationW(
                root, buf, 256, None, None, None, fs, 256)
            label = buf.value or ""
        except Exception:
            label = ""
        total_gb = free_gb = 0
        try:
            u = shutil.disk_usage(root)
            total_gb = round(u.total / (1024 ** 3), 0)
            free_gb = round(u.free / (1024 ** 3), 0)
        except Exception:
            pass
        if dt == 2:
            label = (label or "可移动盘")
        out.append({"drive": L + ":", "root": root, "label": label or "本地磁盘",
                    "total_gb": int(total_gb), "free_gb": int(free_gb),
                    "kind": "removable" if dt == 2 else "fixed"})
    return out


# ---------------------------------------------------------------- 相似图片
def _dhash64(path):
    from PIL import Image
    im = Image.open(path)
    if (im.format or "").upper() == "JPEG":
        try:
            im.draft("L", (32, 32))     # 解码时直接降采样，大图快 3~5 倍
        except Exception:
            pass
    im = im.convert("L").resize((9, 8), Image.BILINEAR)
    px = list(im.getdata())
    bits = 0
    for y in range(8):
        row = y * 9
        for x in range(8):
            bits = (bits << 1) | (1 if px[row + x] > px[row + x + 1] else 0)
    return bits


def _hd64(a, b):
    return bin(a ^ b).count("1")


# ---------------------------------------------------------------- 缩略图
_THUMB_SEM = threading.BoundedSemaphore(4)          # 同时只解 4 张，别把线程池占死
_THUMB_MEM = {}                                     # key -> bytes（最近用过的，省一次磁盘读）
_THUMB_MEM_MAX = 240


def _ffmpeg_exe():
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if p and os.path.isfile(p):
            return p
    except Exception:
        pass
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "tools", "ffmpeg", "ffmpeg.exe")
    if os.path.isfile(p):
        return p
    return shutil.which("ffmpeg") or ""


def _thumb_key(path, st):
    h = hashlib.blake2b(("%s|%d|%.0f" % (path.lower(), st.st_size, st.st_mtime)).encode(),
                        digest_size=16)
    return h.hexdigest()


def _video_poster(path, out_path):
    """视频抽一帧当封面；没有 ffmpeg 就返回 False。"""
    exe = _ffmpeg_exe()
    if not exe:
        return False
    import subprocess
    for seek in ("0.6", "0", "2"):
        try:
            r = subprocess.run(
                [exe, "-y", "-v", "error", "-ss", seek, "-i", path,
                 "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", out_path],
                capture_output=True, timeout=20,
                creationflags=0x08000000 if os.name == "nt" else 0)
            if r.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
                return True
        except Exception:
            continue
    return False


# ---------------------------------------------------------------- 扫描线程
def _scan(st, roots, lib_root, db_set, p):
    try:
        st["state"] = "running"
        st["phase"] = "walking"
        files = _walk(roots, st, p.get("min_size", 4096), p.get("types") or [],
                      p.get("skip_system", True))
        st["total"] = len(files)
        if st.get("cancel"):
            st.update({"state": "done", "phase": "done", "progress": 100})
            st["t1"] = time.time()
            return
        st["phase"] = "exact"
        st["progress"] = 10

        # ---- 完全相同：大小分桶 → 首尾指纹 → 整文件
        by_size = {}
        for path, size, k in files:
            by_size.setdefault(size, []).append(path)
        cand = [g for g in by_size.values() if len(g) >= 2]
        quick, done = {}, 0
        for g in cand:
            for path in g:
                try:
                    quick.setdefault((os.path.getsize(path), _quick_sig(path, os.path.getsize(path))), []).append(path)
                except OSError:
                    pass
                done += 1
                with _LOCK:
                    st["scanned"] = done
                    st["progress"] = 10 + int(35 * done / max(1, sum(len(x) for x in cand)))
                if st.get("cancel"):
                    st.update({"state": "done", "phase": "done", "progress": 100})
                    st["t1"] = time.time()
                    return
        maybe = [v for v in quick.values() if len(v) >= 2]
        full, byte_map = {}, {}
        for g in maybe:
            for path in g:
                try:
                    h = _full_hash(path, st)
                    full.setdefault(h, []).append(path)
                    byte_map[_norm(path)] = h
                except OSError:
                    pass
                if st.get("cancel"):
                    st.update({"state": "done", "phase": "done", "progress": 100})
                    st["t1"] = time.time()
                    return
        st["progress"] = 50
        exact = []
        for h, paths in full.items():
            if len(paths) >= 2:
                exact.append(_mk_group("e" + h[:11], "exact", paths, lib_root,
                                       st.get("rule", "libfirst"), db_set))

        st["groups"] = sorted(exact, key=lambda g: -g["reclaim"])
        st["counts"] = {"exact": len(exact), "similar": 0, "all": len(exact)}
        st["reclaim"] = sum(g["reclaim"] for g in st["groups"])

        # ---- 相似图片（可选）
        if p.get("dhash"):
            st["phase"] = "similar"
            st["progress"] = 55
            imgs = [(path, size) for path, size, k in files if k == "image"]
            if len(imgs) > SIM_MAX_IMG:
                raise RuntimeError("图片太多（%d 张），一次最多比 %d 张，先缩小范围"
                                   % (len(imgs), SIM_MAX_IMG))
            hashes, ok = [], []
            for path, _s in imgs:
                try:
                    hashes.append(_dhash64(path))
                    ok.append(path)
                except Exception:
                    pass
                with _LOCK:
                    st["scanned"] = st["total"]
                    st["progress"] = 55 + int(40 * len(ok) / max(1, len(imgs)))
                if st.get("cancel"):
                    st.update({"state": "done", "phase": "done", "progress": 100})
                    st["t1"] = time.time()
                    return
            thr = max(0, min(32, int(p.get("threshold", 8))))
            n = len(ok)
            parent = list(range(n))

            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x

            def uni(a, b):
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[rb] = ra

            st["progress"] = 95
            if n and thr <= 8 and n > 1200:
                # 鸽巢分块：64 位切 9 段，汉明距离 ≤8 时至少有一段完全相同，
                # 只在同段同值里配对，4 万张也只有几十万候选，不用全比。
                segs = ((7, 0), (7, 7), (7, 14), (7, 21), (7, 28),
                        (7, 35), (7, 42), (7, 49), (8, 56))
                done = 0
                for width, shift in segs:
                    bk = {}
                    mask = (1 << width) - 1
                    for i, h in enumerate(hashes):
                        bk.setdefault((h >> shift) & mask, []).append(i)
                    for lst in bk.values():
                        k = len(lst)
                        if k < 2:
                            continue
                        for a in range(k - 1):
                            ia = lst[a]
                            for b in range(a + 1, k):
                                ib = lst[b]
                                if _hd64(hashes[ia], hashes[ib]) <= thr:
                                    uni(ia, ib)
                            done += k - a - 1
                        if done > 40000:
                            done = 0
                            with _LOCK:
                                st["progress"] = 95 + int(5 * len(bk) / 256)
                            if st.get("cancel"):
                                st.update({"state": "done", "phase": "done", "progress": 100})
                                st["t1"] = time.time()
                                return
            else:
                if n > 6000 and thr > 8:
                    raise RuntimeError("阈值 %d 下图片超过 6000 张会太慢："
                                       "把阈值调回 8（能抓裁剪/改尺寸），或先缩小文件夹范围" % thr)
                for i in range(n):
                    hi = hashes[i]
                    for j in range(i + 1, n):
                        if _hd64(hi, hashes[j]) <= thr:
                            uni(i, j)
                    if i % 500 == 0:
                        with _LOCK:
                            st["progress"] = 95 + int(5 * i / max(1, n))
                        if st.get("cancel"):
                            st.update({"state": "done", "phase": "done", "progress": 100})
                            st["t1"] = time.time()
                            return
            buckets = {}
            for i, path in enumerate(ok):
                buckets.setdefault(find(i), []).append(path)
            similar = []
            for v in buckets.values():
                if len(v) < 2:
                    continue
                # 同一画面里字节完全相同的副本只留一份做代表（那些归「完全相同」报）
                same, reps = {}, []
                for x in v:
                    h = byte_map.get(_norm(x))
                    if h is None:
                        try:
                            h = _full_hash(x, st)
                        except OSError:
                            h = "?" + x
                    same.setdefault(h, []).append(x)
                for lst in same.values():
                    reps.append(lst[0] if len(lst) == 1 else
                                _pick_keep(lst, lib_root, st.get("rule", "libfirst"), db_set))
                if len(reps) < 2:
                    continue
                similar.append(_mk_group("s" + hashlib.blake2b(
                    ("|".join(sorted(reps))).encode(), digest_size=11).hexdigest(),
                    "similar", reps, lib_root, st.get("rule", "libfirst"), db_set))
            st["groups"] = sorted(exact + similar, key=lambda g: -g["reclaim"])
            st["counts"] = {"exact": len(exact), "similar": len(similar),
                            "all": len(exact) + len(similar)}
            st["reclaim"] = sum(g["reclaim"] for g in st["groups"])

        st["phase"] = "done"
        st["progress"] = 100
        st["state"] = "done"
        st["at"] = time.strftime("%Y-%m-%d %H:%M")
        st["t1"] = time.time()
        _PERSIST_HOOK(st)
    except Exception as e:
        st["state"] = "error"
        st["err"] = str(e)
        st["t1"] = time.time()


_PERSIST_HOOK = lambda st: None


# ---------------------------------------------------------------- 回收站
class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p),
                ("wFunc", ctypes.c_uint),
                ("pFrom", ctypes.c_wchar_p),
                ("pTo", ctypes.c_wchar_p),
                ("fFlags", ctypes.c_ushort),
                ("fAnyOperationsAborted", ctypes.c_int),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", ctypes.c_wchar_p)]


FO_DELETE = 3
FOF_ALLOWUNDO = 0x40
FOF_NOCONFIRMATION = 0x10
FOF_SILENT = 0x4
FOF_NOERRORUI = 0x400


def _recycle(path):
    """送进回收站（可撤销）。返回是否成功。"""
    op = _SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = os.path.abspath(path) + "\0\0"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    try:
        return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0
    except Exception:
        return False


def _move_to(path, dest):
    """移动到指定目录，重名自动加 (1)(2)。"""
    os.makedirs(dest, exist_ok=True)
    name = os.path.basename(path)
    target = os.path.join(dest, name)
    stem, ext = os.path.splitext(name)
    i = 1
    while os.path.exists(target):
        target = os.path.join(dest, "%s (%d)%s" % (stem, i, ext))
        i += 1
    shutil.move(path, target)
    return target


# ---------------------------------------------------------------- 路由
def build_router(check_auth, cur_user, lib_root_fn, data_dir_fn, item_paths_fn=None):
    global _PERSIST_HOOK
    router = APIRouter(prefix="/api/clean", tags=["clean"])

    def _uid():
        u = cur_user()
        return str((u or {}).get("id") or 0)

    def _last_file():
        return os.path.join(data_dir_fn(), "clean_last_%s.json" % _uid())

    def _db_set():
        if not item_paths_fn:
            return set()
        try:
            return {_norm(p) for p in (item_paths_fn() or []) if p}
        except Exception:
            return set()

    def _allow_paths():
        roots = [_ST.get("lib_root") or lib_root_fn()]
        roots += list(_ST.get("roots") or [])
        return [r for r in roots if r]

    def _persist(st):
        """把上次结果落盘，下次打开能直接看到「已载入上次扫描结果」。"""
        try:
            os.makedirs(data_dir_fn(), exist_ok=True)
            payload = {"at": st.get("at"), "counts": st.get("counts"),
                       "reclaim": st.get("reclaim"), "total": st.get("total"),
                       "lib_root": st.get("lib_root"), "roots": st.get("roots"),
                       "params": st.get("params"), "rule": st.get("rule"),
                       "groups": st.get("groups")}
            tmp = _last_file() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, _last_file())
        except Exception:
            pass

    _PERSIST_HOOK = _persist

    def _load_last():
        try:
            with open(_last_file(), "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("groups"):
                return d
        except Exception:
            pass
        return None

    class ScanIn(BaseModel):
        scope: str = "disk"            # disk | folder
        drives: list = []              # ["C:","D:"]，scope=disk 时用
        folders: list = []             # 指定文件夹
        min_size: int = 4096           # 字节
        types: list = []               # image/video/doc/audio/archive/other；空=全要
        skip_system: bool = True
        dhash: bool = True             # 是否跑相似图片
        threshold: int = 8             # dHash 汉明阈值 0-32
        rule: str = "libfirst"

    class RuleIn(BaseModel):
        rule: str = "libfirst"
        gid: str = ""                  # 空 = 应用到全部组

    class KeepIn(BaseModel):
        gid: str = ""
        path: str = ""

    class DelIn(BaseModel):
        paths: list = []
        mode: str = "recycle"          # recycle | purge | move
        dest: str = ""                 # mode=move 的目标目录
        confirm_lib: bool = False      # 储存路径里的那份必须显式确认

    @router.get("/drives")
    def api_drives(request: Request):
        check_auth(request)
        return {"ok": True, "drives": _drive_list()}

    class PathIn(BaseModel):
        path: str = ""

    @router.post("/probe")
    def api_probe(body: PathIn, request: Request):
        """校验用户填的文件夹：是否存在、里面大概多少文件/图片（3 秒内摸底）。"""
        check_auth(request)
        raw = body.path or ""
        p = _clean_user_path(raw)
        if not p:
            raise HTTPException(400, "路径是空的")
        if not os.path.isdir(p):
            up = os.path.dirname(p).rstrip("\\/")
            return {"ok": True, "exists": False, "dirname": up or None,
                    "parent_exists": bool(up) and os.path.isdir(up),
                    "path": p, "raw": raw}
        cnt = {"image": 0, "video": 0, "doc": 0, "audio": 0, "archive": 0, "other": 0}
        t0 = time.time()
        cut = False
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = [d for d in dirnames
                           if d not in SKIP_DIRS and not d.startswith("$")]
            for fn in filenames:
                cnt[_type_of(fn)] = cnt.get(_type_of(fn), 0) + 1
            if time.time() - t0 > 3:
                cut = True
                break
        return {"ok": True, "exists": True, "path": p, "raw": raw,
                "counts": cnt, "files": sum(cnt.values()), "images": cnt["image"],
                "partial": cut}

    @router.get("/ls")
    def api_ls(request: Request, p: str = ""):
        """给「选文件夹」弹窗列子目录；p 空 = 列出各磁盘根。"""
        check_auth(request)
        p = _clean_user_path(p)
        drives = [{"name": d["drive"] + "\\", "path": d["root"]} for d in _drive_list()]
        if not p:
            return {"ok": True, "path": "", "parent": None, "drives": drives, "dirs": []}
        if not os.path.isdir(p):
            raise HTTPException(404, "这个路径不存在")
        dirs = []
        try:
            with os.scandir(p) as it:
                for e in it:
                    try:
                        if not e.is_dir():
                            continue
                    except OSError:
                        continue
                    if e.name in SKIP_DIRS or e.name.startswith("$"):
                        continue
                    dirs.append({"name": e.name, "path": e.path})
        except PermissionError:
            raise HTTPException(403, "这个文件夹没权限读")
        dirs.sort(key=lambda d: d["name"].lower())
        parent = os.path.dirname(p)
        if len(p) <= 3:
            parent = None
        return {"ok": True, "path": p, "parent": parent, "drives": drives, "dirs": dirs}

    @router.get("/info")
    def api_info(request: Request):
        check_auth(request)
        if _ST["state"] == "idle":
            d = _load_last()
            if d:
                with _LOCK:
                    _ST.update({"state": "done", "phase": "done", "progress": 100,
                                "groups": d.get("groups") or [],
                                "counts": d.get("counts") or {"all": 0, "exact": 0, "similar": 0},
                                "reclaim": d.get("reclaim") or 0,
                                "total": d.get("total") or 0,
                                "lib_root": d.get("lib_root") or lib_root_fn(),
                                "roots": d.get("roots") or [],
                                "params": d.get("params") or {},
                                "rule": d.get("rule") or "libfirst",
                                "at": d.get("at") or ""})
        return {"ok": True, "lib_root": lib_root_fn(), "state": _ST["state"],
                "counts": _ST["counts"], "reclaim": _ST["reclaim"],
                "total": _ST["total"], "rule": _ST["rule"], "at": _ST["at"],
                "params": _ST["params"], "roots": _ST["roots"],
                "groups": _ST["groups"] if _ST["state"] == "done" else [],
                "drives": _drive_list()}

    @router.post("/scan")
    def api_scan(body: ScanIn, request: Request):
        global _THREAD
        check_auth(request)
        with _LOCK:
            if _ST["state"] == "running":
                raise HTTPException(409, "上一轮还在扫，等它跑完")
        lib = lib_root_fn()
        roots = []
        if body.scope == "disk":
            for d in (body.drives or []):
                r = str(d).rstrip("\\") + "\\"
                if os.path.isdir(r):
                    roots.append(r)
        else:
            for f in (body.folders or []):
                if isinstance(f, str) and os.path.isdir(f):
                    roots.append(os.path.normpath(f))
        if not roots:
            raise HTTPException(400, "没选扫描位置：勾一个磁盘，或填一个存在的文件夹")
        uniq = []
        for r in roots:
            if any(_under(r, u) for u in uniq):
                continue
            uniq = [u for u in uniq if not _under(u, r)]
            uniq.append(r)
        params = {"min_size": max(0, int(body.min_size)), "types": list(body.types or []),
                  "skip_system": bool(body.skip_system), "dhash": bool(body.dhash),
                  "threshold": max(0, min(32, int(body.threshold))),
                  "scope": body.scope, "drives": list(body.drives or []),
                  "folders": list(body.folders or [])}
        with _LOCK:
            _ST.update({"state": "running", "phase": "walking", "progress": 0,
                        "lib_root": lib, "roots": uniq, "params": params,
                        "total": 0, "scanned": 0, "read": 0, "groups": [],
                        "counts": {"all": 0, "exact": 0, "similar": 0},
                        "reclaim": 0, "rule": body.rule, "err": "", "cur": "",
                        "t0": time.time(), "t1": 0, "at": "", "cancel": False})
        _THREAD = threading.Thread(target=_scan,
                                   args=(_ST, uniq, lib, _db_set(), params),
                                   daemon=True, name="zc-clean-scan")
        _THREAD.start()
        return {"ok": True, "roots": uniq}

    @router.post("/cancel")
    def api_cancel(request: Request):
        check_auth(request)
        _ST["cancel"] = True
        return {"ok": True}

    @router.get("/status")
    def api_status(request: Request, offset: int = 0, limit: int = 0):
        check_auth(request)
        g = _ST["groups"]
        out = {"state": _ST["state"], "phase": _ST["phase"],
               "progress": _ST["progress"], "total": _ST["total"],
               "scanned": _ST["scanned"], "read": _ST["read"],
               "counts": _ST["counts"], "reclaim": _ST["reclaim"],
               "rule": _ST["rule"], "err": _ST["err"], "cur": _ST["cur"],
               "lib_root": _ST["lib_root"], "params": _ST["params"],
               "at": _ST["at"], "roots": _ST["roots"],
               "elapsed": round(((_ST["t1"] or time.time()) - _ST["t0"]), 1) if _ST["t0"] else 0,
               "group_count": len(g)}
        out["groups"] = (g[offset:offset + limit] if limit else g) \
            if _ST["state"] != "running" else []
        return out

    @router.post("/rule")
    def api_rule(body: RuleIn, request: Request):
        """换保留规则：gid 空=应用到全部组；给了 gid 只改那一组。"""
        check_auth(request)
        with _LOCK:
            if _ST["state"] == "running":
                raise HTTPException(409, "扫描中，等它跑完再换规则")
            lib = _ST.get("lib_root") or lib_root_fn()
            db_set = _db_set()
            if body.gid:
                for g in _ST["groups"]:
                    if g["id"] == body.gid:
                        g["keep"] = _pick_keep([f["p"] for f in g["files"]],
                                               lib, body.rule, db_set)
                        return {"ok": True}
                raise HTTPException(404, "分组不在了")
            _ST["rule"] = body.rule
            for g in _ST["groups"]:
                g["keep"] = _pick_keep([f["p"] for f in g["files"]], lib, body.rule, db_set)
            _persist(_ST)
        return {"ok": True, "groups": len(_ST["groups"])}

    @router.post("/keep")
    def api_keep(body: KeepIn, request: Request):
        """手动改某一组保留哪一份。"""
        check_auth(request)
        for g in _ST["groups"]:
            if g["id"] == body.gid:
                if not any(f["p"] == body.path for f in g["files"]):
                    raise HTTPException(404, "这一组里没有这个文件")
                g["keep"] = body.path
                return {"ok": True}
        raise HTTPException(404, "分组不在了，重新扫一次")

    @router.post("/delete")
    def api_delete(body: DelIn, request: Request):
        check_auth(request)
        lib = lib_root_fn()
        moved, refused, failed = [], [], []
        if body.mode == "move" and not (body.dest and os.path.isdir(body.dest)):
            raise HTTPException(400, "移动的目标目录不存在")
        for raw in (body.paths or []):
            p = str(raw)
            if not os.path.isfile(p):
                failed.append({"p": p, "why": "文件不在了"})
                continue
            if _under(p, lib) and not body.confirm_lib:
                refused.append({"p": p, "why": "在储存路径里，要你明确确认才能动"})
                continue
            try:
                if body.mode == "purge":
                    os.remove(p)
                    moved.append(p)
                elif body.mode == "move":
                    _move_to(p, body.dest)
                    moved.append(p)
                elif _recycle(p):
                    moved.append(p)
                else:
                    failed.append({"p": p, "why": "进回收站失败"})
            except OSError as e:
                failed.append({"p": p, "why": str(e)})

        gone = set(_norm(x) for x in moved)
        keepg = []
        for g in _ST["groups"]:
            g["files"] = [f for f in g["files"] if _norm(f["p"]) not in gone]
            if len(g["files"]) >= 2:
                if g["keep"] in moved:
                    g["keep"] = g["files"][0]["p"]
                g["reclaim"] = max(0, sum(f["size"] for f in g["files"])
                                   - [f["size"] for f in g["files"] if f["p"] == g["keep"]][0])
                keepg.append(g)
        with _LOCK:
            _ST["groups"] = keepg
            _ST["counts"] = {
                "all": len(keepg),
                "exact": len([x for x in keepg if x["kind"] == "exact"]),
                "similar": len([x for x in keepg if x["kind"] == "similar"]),
            }
            _ST["reclaim"] = sum(x["reclaim"] for x in keepg)
        _persist(_ST)
        return {"ok": True, "moved": moved, "refused": refused, "failed": failed,
                "count": len(moved)}

    @router.get("/thumb")
    def api_thumb(request: Request, p: str = Query(...)):
        """重复组里的缩略图（图片解码后压到 260px，视频抽一帧）：带磁盘缓存。"""
        check_auth(request)
        if not any(_under(p, r) for r in _allow_paths()):
            raise HTTPException(403, "不在扫描范围内")
        if not os.path.isfile(p):
            raise HTTPException(404)
        ext = os.path.splitext(p)[1].lower()
        is_img = ext in IMG_EXT
        is_vid = ext in VID_EXT
        if not (is_img or is_vid):
            raise HTTPException(400, "不是图片或视频")
        try:
            fst = os.stat(p)
        except OSError:
            raise HTTPException(404)
        key = _thumb_key(p, fst)
        cache_dir = os.path.join(data_dir_fn(), "clean_thumbs")
        cache_file = os.path.join(cache_dir, key[:2], key + ".jpg")

        if os.path.isfile(cache_file):
            with _LOCK:
                if len(_THUMB_MEM) < _THUMB_MEM_MAX:
                    try:
                        with open(cache_file, "rb") as f:
                            _THUMB_MEM[key] = f.read()
                    except OSError:
                        pass
            return FileResponse(cache_file, media_type="image/jpeg",
                                headers={"Cache-Control": "private, max-age=604800"})
        if key in _THUMB_MEM:
            return Response(content=_THUMB_MEM[key], media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=604800"})

        with _THUMB_SEM:
            if not os.path.isfile(cache_file):        # 等锁期间可能别人已经做好
                os.makedirs(os.path.dirname(cache_file), exist_ok=True)
                tmp = cache_file + ".%d.tmp.jpg" % threading.get_ident()
                ok = False
                if is_img:
                    from PIL import Image
                    try:
                        im = Image.open(p)
                        if (im.format or "").upper() == "JPEG":
                            try:
                                im.draft("RGB", (320, 320))
                            except Exception:
                                pass
                        im.thumbnail((260, 260))
                        im.convert("RGB").save(tmp, "JPEG", quality=80)
                        ok = True
                    except Exception:
                        ok = False
                else:
                    ok = _video_poster(p, tmp)
                if ok:
                    try:
                        os.replace(tmp, cache_file)
                    except OSError:
                        ok = False
                if not ok:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    raise HTTPException(404, "这张缩略图生成不了")
        try:
            with open(cache_file, "rb") as f:
                data = f.read()
        except OSError:
            raise HTTPException(404)
        return Response(content=data, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=604800"})

    @router.get("/file")
    def api_file(request: Request, p: str = Query(...)):
        """点开看原文件（图片/视频都行，Range 由 FileResponse 处理）。"""
        check_auth(request)
        if not any(_under(p, r) for r in _allow_paths()):
            raise HTTPException(403, "不在扫描范围内")
        if not os.path.isfile(p):
            raise HTTPException(404)
        return FileResponse(p)

    @router.get("/export")
    def api_export(request: Request):
        check_auth(request)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["组号", "类型", "相似/完全相同", "是否保留", "路径", "大小MB", "修改时间", "在储存路径"])
        for gi, g in enumerate(_ST["groups"], 1):
            for f in g["files"]:
                w.writerow([gi, TYPE_LABEL.get(g["type"], g["type"]),
                            "相似图片" if g["kind"] == "similar" else "完全相同",
                            "保留" if f["p"] == g["keep"] else "",
                            f["p"], round(f["size"] / 1048576, 2),
                            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(f["mtime"] or 0)),
                            "是" if f["in_lib"] else ""])
        data = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return Response(content=data, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition":
                                 'attachment; filename="zc_clean_%s.csv"'
                                 % time.strftime("%Y%m%d_%H%M")})

    return router
