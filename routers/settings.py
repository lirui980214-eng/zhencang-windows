"""帧藏路由 · 调音库 / 存储位置 / 备份

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


def _is_path_under(path, root):
    try:
        return os.path.commonpath([os.path.normcase(os.path.abspath(path)),
                                   os.path.normcase(os.path.abspath(root))]) == os.path.normcase(os.path.abspath(root))
    except Exception:
        return False


# ---------------- 调音台存档 ----------------
# 浏览器把 localStorage 按「协议://主机:端口」分仓。客户端端口一换（上次被强杀留下
# 孤儿进程、崩过一次），新窗口就是另一个空仓，用户调好的自定义槽和参数看着就像
# 被"清理"了。这里再落一份到 data_home\tuner_store.json：端口/缓存怎么变都能捞回来，
# 覆盖安装也不会动 data_home。
_TUNER_LOCK = threading.Lock()


def _tuner_store_path():
    d = os.path.join(_install_dir(), "data_home")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return os.path.join(d, "tuner_store.json")


def _tuner_read():
    try:
        with open(_tuner_store_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


@router.get("/api/tuner/store")
def api_tuner_store_get(request: Request):
    check_auth(request)
    with _TUNER_LOCK:
        d = _tuner_read()
    return {"ok": True, "state": d.get("state"), "customs": d.get("customs") or [],
            "updated_at": d.get("updated_at") or ""}


class TunerStoreIn(BaseModel):
    state: Optional[dict] = None
    customs: Optional[List[dict]] = None


@router.post("/api/tuner/store")
def api_tuner_store_set(body: TunerStoreIn, request: Request):
    check_auth(request)
    with _TUNER_LOCK:
        cur = _tuner_read()
        if body.state is not None:
            cur["state"] = body.state
        if body.customs is not None:
            cur["customs"] = body.customs
        cur["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        p = _tuner_store_path()
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False)
        os.replace(tmp, p)
    return {"ok": True, "customs": len(cur.get("customs") or [])}


class StorageIn(BaseModel):
    path: str
    migrate: bool = True          # 换目录时把旧文件一起搬过去（默认搬）


# 素材库搬迁进度（同一时刻只跑一个）
_MIG = {"running": False, "from": "", "to": "", "total": 0, "done": 0,
        "moved": 0, "skipped": 0, "failed": 0, "err": "", "uid": 0}


def _same_drive(a, b):
    return os.path.splitdrive(os.path.abspath(a))[0].lower() == os.path.splitdrive(os.path.abspath(b))[0].lower()


def _free_target(dst):
    """目标重名但内容不同：加 _2/_3，绝不覆盖。"""
    stem, ext = os.path.splitext(dst)
    n = 2
    while os.path.exists(dst):
        dst = "%s_%d%s" % (stem, n, ext)
        n += 1
    return dst


def _move_one(src, dst):
    """搬一个文件；目标已有同样大小的文件就当重复、删源。返回 (how, dst)。"""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(dst):
        try:
            if os.path.getsize(dst) == os.path.getsize(src):
                os.remove(src)
                return "dup", dst
        except Exception:
            pass
        dst = _free_target(dst)
    if _same_drive(src, dst):
        os.replace(src, dst)
    else:
        shutil.move(src, dst)
    return "ok", dst


def _migrate_library(old, new, db_path=None):
    """把整个素材库树从 old 搬到 new：目录层级（音乐/常听 这种子文件夹）原样保留。"""
    if db_path:
        db.set_db_path(db_path)          # 后台线程里也要用「发起搬迁的那个人」的库
    old = os.path.normpath(os.path.abspath(old))
    new = os.path.normpath(os.path.abspath(new))
    _MIG.update({"running": True, "from": old, "to": new, "total": 0, "done": 0,
                 "moved": 0, "skipped": 0, "failed": 0, "err": ""})
    try:
        if not os.path.isdir(old):
            _MIG.update({"running": False, "err": ""})
            return
        files = []
        for root, dirs, names in os.walk(old):
            for n in names:
                files.append(os.path.join(root, n))
        _MIG["total"] = len(files)
        moved = []
        for src in files:
            rel = os.path.relpath(src, old)
            dst = os.path.join(new, rel)
            try:
                how, real = _move_one(src, dst)
                if how == "ok":
                    _MIG["moved"] += 1
                else:
                    _MIG["skipped"] += 1
                moved.append((src, real))
            except Exception:
                _MIG["failed"] += 1
            _MIG["done"] += 1
        # 库里记录的路径按「新根 + 原相对路径」逐条改；搬失败的保持原样（仍能找到文件）
        conn = db.get_conn()
        rows = conn.execute("SELECT id, path FROM items WHERE path LIKE ?",
                            (old + os.sep + "%",)).fetchall()
        fixed = 0
        for r in rows:
            src = r["path"] or ""
            real = None
            for o, n in moved:
                if os.path.normcase(o) == os.path.normcase(src):
                    real = n
                    break
            if not real:
                continue
            try:
                conn.execute("UPDATE items SET path=?, dir=?, updated_at=? WHERE id=?",
                             (real, os.path.dirname(real), db.now_str(), r["id"]))
                fixed += 1
            except Exception:
                _MIG["failed"] += 1
        conn.commit()
        # 清掉旧根里空掉的文件夹（从深到浅，只删空的）
        for root, dirs, names in os.walk(old, topdown=False):
            if root == old:
                continue
            try:
                if not os.listdir(root):
                    os.rmdir(root)
            except Exception:
                pass
        try:
            if os.path.isdir(old) and not os.listdir(old):
                os.rmdir(old)
        except Exception:
            pass
        _MIG["db"] = fixed
    except Exception as e:
        _MIG["err"] = "%s: %s" % (e.__class__.__name__, e)
    finally:
        _MIG["running"] = False


@router.get("/api/settings/storage/migrate")
def api_storage_migrate_status(request: Request):
    """搬迁进度：前端保存完目录就轮询这个。"""
    check_auth(request)
    d = dict(_MIG)
    d["remaining"] = max(0, int(d.get("total") or 0) - int(d.get("done") or 0))
    return d


@router.get("/api/settings/storage")
def api_storage_get(request: Request):
    check_auth(request)
    u = cur_user()
    if u and not u.get("is_admin"):
        configured = bool(_read_root_cfg(_user_lib_cfg(u["id"])))
        return {"ok": True, "path": str(LIB_ROOT), "install_dir": _install_dir(),
                "configured": configured, "personal": True}
    return {"ok": True, "path": str(LIB_ROOT), "install_dir": _install_dir(),
            "configured": bool(_configured_lib_root()), "personal": False}


@router.post("/api/settings/storage")
def api_storage_set(body: StorageIn, request: Request):
    """所有人（含普通用户）都能指定自己的素材目录：
    管理员/未登录写全局配置，普通用户写自己那份，互不影响。"""
    check_auth(request)
    u = cur_user()
    raw = os.path.expandvars((body.path or "").strip().strip('"'))
    if not raw or not os.path.isabs(raw):
        raise HTTPException(400, "请填写完整的绝对路径，例如 D:\\帧藏素材")
    path = os.path.normpath(raw)
    if _is_path_under(path, os.environ.get("WINDIR") or r"C:\Windows"):
        raise HTTPException(400, "不能把 Windows 系统目录用作素材库")
    if CLIENT_MODE and _is_path_under(path, _install_dir()):
        raise HTTPException(400, "素材库必须放在程序安装目录之外，防止升级或卸载时误删")
    old_root = os.path.normpath(os.path.abspath(str(LIB_ROOT)))
    if os.path.normcase(path) == os.path.normcase(old_root):
        return {"ok": True, "path": str(path), "install_dir": _install_dir(),
                "configured": True, "migrating": False, "same": True}
    # 新目录套在旧目录里（或反过来）会自己搬自己，直接拒绝
    if _is_path_under(path, old_root) or _is_path_under(old_root, path):
        raise HTTPException(400, "新目录不能是旧素材库的上级或子目录，请换个位置")
    if _MIG.get("running"):
        raise HTTPException(409, "上一批文件还在搬迁，等它搬完再改目录")
    probe = ""
    try:
        os.makedirs(path, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".zc-write-", dir=path)
        os.close(fd)
        os.remove(probe)
    except Exception as e:
        if probe:
            try: os.remove(probe)
            except Exception: pass
        raise HTTPException(400, "这个目录不可写：%s" % e)
    os.makedirs(db.BASE_DIR, exist_ok=True)
    if u and not u.get("is_admin"):
        # 普通用户：只改自己那份，管理员和别人的目录不受影响
        cfg = _user_lib_cfg(u["id"])
        os.makedirs(os.path.dirname(cfg), exist_ok=True)
    else:
        cfg = _library_config()
    tmp = cfg + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(path + "\n")
    os.replace(tmp, cfg)
    # 换目录 = 连旧文件一起搬过去：目录层级（音乐/常听、文档/未分类…）原样保留。
    # 搬家在后台线程跑，前端轮询进度，接口先返回，免得大库把页面卡死。
    migrating = False
    if body.migrate and os.path.isdir(old_root):
        try:
            th = threading.Thread(target=_migrate_library,
                                  args=(old_root, path, db.current_db_path()), daemon=True)
            th.start()
            migrating = True
        except Exception as e:
            _MIG["err"] = "%s: %s" % (e.__class__.__name__, e)
    return {"ok": True, "path": str(LIB_ROOT), "install_dir": _install_dir(),
            "configured": True, "personal": bool(u and not u.get("is_admin")),
            "migrating": migrating, "from": old_root}


@router.post("/api/backup")
def api_backup(request: Request):
    check_auth(request)
    try:
        import backup
        return backup.run(quiet=True)
    except Exception as e:
        return {"ok": False, "error": repr(e)}
