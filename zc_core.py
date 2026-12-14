"""视觉参考图鉴 · 服务端

启动：  python -m uvicorn app:app --host 127.0.0.1 --port 8848
或双击：start.bat
"""
import hashlib
import base64
import contextvars
import ipaddress
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

# ffmpeg 是 yt-dlp 合并高清音视频用的。它装在用户目录（imageio-ffmpeg 带来的），
# 但那个目录不一定在系统 PATH 里（重启 / 换 shell 后常常就丢了），这里自己补一段。
def _ensure_ffmpeg_on_path():
    if shutil.which("ffmpeg"):
        return shutil.which("ffmpeg")
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for d in (os.path.expanduser(r"~\.local\share\ffmpeg\bin"),
              os.path.expanduser(r"~\AppData\Roaming\ffmpeg\bin"),
              r"C:\ffmpeg\bin"):
        p = os.path.join(d, exe)
        if os.path.isfile(p):
            os.environ["PATH"] = os.pathsep.join([d, os.environ.get("PATH", "")])
            return p
    # pip 装的 imageio-ffmpeg 自带一份二进制（site-packages\imageio_ffmpeg\binaries），
    # 它不会进 PATH，但这是本机唯一稳定的 ffmpeg 来源，必须认它。
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if p and os.path.isfile(p):
            os.environ["PATH"] = os.pathsep.join(
                [os.path.dirname(p), os.environ.get("PATH", "")])
            return p
    except Exception:
        pass
    return None
import urllib.parse
import urllib.request

# 本机开着 Clash 之类的系统代理（注册表里 ProxyServer=127.0.0.1:10808），urllib 会
# 自动套上它：B站、抖音这些国内站经过代理一律被挡成 HTTP 412（命令行直连却能通，
# 接口怎么试都失败，根子就在这）。这里把默认代理摘掉让国内站直连；要出国的站
# （YouTube 等）另由 _auto_proxy() 显式传代理给 yt-dlp，那条路不受影响。
urllib.request.getproxies = lambda: {}

import uuid as uuidlib
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from datetime import datetime

from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Form, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel
from typing import List, Optional

import db
import scanner
import auth as authmod
import license as licensemod
import center_client
import center_auth

def _tools_root_dir() -> str:
    cands = []
    if getattr(sys, "frozen", False):
        cands.append(os.path.join(os.path.dirname(sys.executable), "tools"))
        cands.append(os.path.join(getattr(sys, "_MEIPASS", ""), "tools"))
    cands.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
    for p in cands:
        if os.path.isdir(p):
            return p
    return cands[0]


_TOOLS_ROOT = _tools_root_dir()
if _TOOLS_ROOT not in sys.path:
    sys.path.insert(0, _TOOLS_ROOT)

# ---------------------------------------------------------------- 配置
AUTH_ENABLED = True           # 对外分享必须开；只自己本机用时可以改回 False
AUTH_USER = "admin"
AUTH_PASS = "Ref2026!8848"    # 分享给别人的口令；改这里 + 重启服务即生效

# ---------------- 多用户（邀请制内测）----------------
# GALLERY_MULTI=1 启动即进入多用户模式：登录后每人一个独立库 + 独立素材目录。
# 不设这个环境变量时保持原来的单用户行为，本地自用不受影响。
MULTI_USER = os.environ.get("GALLERY_MULTI", "0") == "1"
SESSION_COOKIE = "gv_sess"

# ---------------- 本机网页版（自用，不设账号门）----------------
# GALLERY_OPEN=1：这台机器上的 8848 就是自己的资产库，打开即用。
# 账号登录、注册、下载官网是另一套（8890 中心 / 安装版客户端），两边不混。
OPEN_MODE = os.environ.get("GALLERY_OPEN", "0") == "1"

# ---------------- 客户端授权版（卖给别人装在自己电脑上用）----------------
# GALLERY_CLIENT=1 时：不要 Basic 口令、只绑 127.0.0.1，进门先过卡密/试用这道锁。
CLIENT_MODE = os.environ.get("GALLERY_CLIENT", "0") == "1"
_LIC_CACHE = {"t": 0.0, "v": None}


def lic_status():
    """授权状态的 30 秒缓存，免得每个静态资源请求都读一遍状态文件。"""
    now = time.time()
    if _LIC_CACHE["v"] is not None and now - _LIC_CACHE["t"] < 30:
        return _LIC_CACHE["v"]
    _LIC_CACHE["v"] = licensemod.status()
    _LIC_CACHE["t"] = now
    return _LIC_CACHE["v"]

_CUR_USER = contextvars.ContextVar("cur_user", default=None)


def cur_user():
    """当前请求登录的用户（dict）；单用户模式或多用户但未登录时为 None。"""
    return _CUR_USER.get()


def _library_config():
    return os.path.join(db.BASE_DIR, "library_root.txt")


def _configured_lib_root():
    cfg = _library_config()
    try:
        with open(cfg, "rb") as f:
            raw = f.read()
    except Exception:
        return ""
    if not raw:
        return ""
    migrated = False
    try:
        # 统一按 UTF-8 读（带 BOM 也能兼容）
        text = raw.decode("utf-8-sig")
        migrated = raw.startswith(b"\xef\xbb\xbf")      # 老文件带 BOM 时顺手去掉
    except UnicodeDecodeError:
        # 历史版本由安装器按 Windows ANSI 写入，中文系统即 GBK。
        # 这里显式按 GB18030（GBK 超集）解码，不依赖系统默认编码。
        try:
            text = raw.decode("gb18030")
        except UnicodeDecodeError:
            return ""
        migrated = True
    lines = text.splitlines()
    root = lines[0].strip().strip('"') if lines else ""
    if not root or not os.path.isabs(root):
        return ""
    root = os.path.normpath(root)
    if migrated:
        # 一次性迁移：把旧 GBK 文件用 UTF-8 重写，之后读写统一 UTF-8
        try:
            tmp = cfg + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(root + "\n")
            os.replace(tmp, cfg)
        except Exception:
            pass
    return root


def _user_lib_cfg(uid):
    """每个用户自己的素材库位置配置（普通用户也能把素材放到任意磁盘）。"""
    return os.path.join(db.DATA_DIR, "users", f"u{uid}", "libroot.txt")


def _read_root_cfg(cfg):
    """读一个「一行绝对路径」的配置文件；不存在或格式不对回空串。"""
    try:
        with open(cfg, "rb") as f:
            raw = f.read()
    except Exception:
        return ""
    if not raw:
        return ""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("gb18030")
        except UnicodeDecodeError:
            return ""
    lines = text.splitlines()
    root = lines[0].strip().strip('"') if lines else ""
    if not root or not os.path.isabs(root):
        return ""
    return os.path.normpath(root)


def _lib_root():
    u = cur_user()
    if u and not u.get("is_admin"):
        custom = _read_root_cfg(_user_lib_cfg(u["id"]))
        if custom:
            return custom
        return os.path.join(db.DATA_DIR, "users", f"u{u['id']}", "素材库")
    configured = _configured_lib_root()
    if configured:
        return configured
    return os.path.join(db.BASE_DIR, "素材库")


def _refs_root():
    u = cur_user()
    if u:
        if u.get("is_admin"):
            return os.path.join(db.DATA_DIR, "refs")
        return os.path.join(db.DATA_DIR, "users", f"u{u['id']}", "refs")
    return os.path.join(db.DATA_DIR, "refs")


class _DynPath:
    """路径「常量」：每次被 os.path 用到时才解析，从而自动跟随当前用户目录。

    这样全站几十处 os.path.join(LIB_ROOT, ...) 一行都不用改。
    """

    __slots__ = ("_fn",)

    def __init__(self, fn):
        self._fn = fn

    def __fspath__(self):
        return self._fn()

    def __str__(self):
        return self._fn()

    def __repr__(self):
        return self._fn()

    def __eq__(self, other):
        if isinstance(other, _DynPath):
            return self._fn() == other._fn()
        return self._fn() == other

    def __hash__(self):
        return hash(self._fn())


# 上传归档：按类型落到 素材库 下的分类文件夹，文件名保留原名（重名自动加 _2）
LIB_ROOT = _DynPath(_lib_root)
UPLOAD_DIRS = {
    "image": _DynPath(lambda: os.path.join(_lib_root(), "图片")),
    "video": _DynPath(lambda: os.path.join(_lib_root(), "参考视频")),
    "audio": _DynPath(lambda: os.path.join(_lib_root(), "音乐")),
}
MUSIC_HDR = {
    "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
    "Referer": "https://flac.music.hi.cn/",
    "Origin": "https://flac.music.hi.cn",
}


def _safe_name(name, fallback="file"):
    """把原始文件名收拾成 Windows 能用的名字，保留中文。"""
    stem = os.path.splitext(os.path.basename(name or ""))[0]
    stem = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", stem).strip(" ._")[:80]
    return stem or fallback


def _unique_path(folder, stem, ext):
    """同目录同名时加 _2/_3，避免覆盖。"""
    os.makedirs(folder, exist_ok=True)
    cand = os.path.join(folder, stem + ext)
    n = 2
    while os.path.exists(cand):
        cand = os.path.join(folder, f"{stem}_{n}{ext}")
        n += 1
    return cand

app = FastAPI(title="帧藏", docs_url="/api/docs", openapi_url="/api/openapi.json")
app.mount("/static", StaticFiles(directory=db.WEB_DIR), name="static")


# ---------------------------------------------------------------- 鉴权
_AUTH_REALM = 'Basic realm="Gallery"'
_PUBLIC_PATHS = ("/health", "/login", "/api/auth/login", "/api/auth/register",
                 "/api/auth/center", "/api/auth/heartbeat", "/favicon.ico")


def _ip_private(host):
    """请求源地址是否属于本机/局域网（用于反代与动漫页免登录放行）。"""
    try:
        ip = ipaddress.ip_address((host or "").split("%")[0])
    except ValueError:
        return host in ("localhost", "")
    return ip.is_loopback or ip.is_private
_UPLOAD_PATHS = ("/api/upload", "/api/doc/import", "/api/doc/text", "/api/skill/upload",
                 "/api/upload_link", "/api/music/download", "/api/video/grab")


def check_auth(request: Request):
    # 多用户模式下鉴权统一由中间件按会话做，这里不再要求 Basic 头；
    # 客户端授权版只绑 127.0.0.1，同样不需要口令，由卡密锁把关。
    if CLIENT_MODE or MULTI_USER or OPEN_MODE or not AUTH_ENABLED:
        return
    import base64
    hdr = request.headers.get("authorization", "")
    if not hdr.startswith("Basic "):
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": _AUTH_REALM})
    try:
        raw = base64.b64decode(hdr[6:]).decode()
        user, _, pwd = raw.partition(":")
    except Exception:
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": _AUTH_REALM})
    if user != AUTH_USER or pwd != AUTH_PASS:
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": _AUTH_REALM})


# 清理板块：查重引擎放在独立的 clean_api.py 里，这里只挂路由。
# 传进去的都是回调，不在模块之间互相 import，避免和 app.py 绕成死循环。
import clean_api as _clean_api


def _clean_item_paths():
    """库里所有素材的路径（清理板块要用它们的所在目录当扫描范围）。"""
    try:
        rows = db.get_conn().execute(
            "SELECT path FROM items WHERE path IS NOT NULL AND path <> ''").fetchall()
        return [r[0] for r in rows]
    except Exception:
        return []


app.include_router(_clean_api.build_router(
    check_auth, cur_user, lambda: str(LIB_ROOT), lambda: db.DATA_DIR, _clean_item_paths))


# 腾空间（磁盘清理）：扫描只读，删除入口在下一阶段的 gate 里单独接
import disk_api as _disk_api
app.include_router(_disk_api.build_router(
    check_auth, lambda: str(LIB_ROOT), lambda: db.DATA_DIR))


# AI 引擎偏好：开关与连接信息落盘，不碰素材库
import pulse_api as _pulse_api
app.include_router(_pulse_api.build_router(check_auth, lambda: db.DATA_DIR))


# 到期锁定页：整站所有功能停用，只留「退出登录」。管理员续费后下次刷新自动恢复。
_LOCK_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>已到期 · 帧藏</title>
<style>
 body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
   background:radial-gradient(120% 70% at 50% 0%,#18222e 0%,#0e1013 55%);color:#e7eaee;
   font-family:system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
 .box{width:min(420px,90vw);background:#15181c;border:1px solid #262b31;border-radius:16px;
   padding:34px 30px;text-align:center}
 .ico{width:46px;height:46px;margin:0 auto 16px;border-radius:50%;
   border:1.5px solid rgba(216,165,87,.45);color:#d8a557;display:flex;align-items:center;
   justify-content:center;font-size:21px;font-weight:600}
 h1{font-size:17px;margin:0 0 10px;font-weight:650}
 p{font-size:13px;color:#8b939d;line-height:1.9;margin:0 0 22px}
 button{width:100%;padding:11px;border:1px solid #262b31;border-radius:9px;background:transparent;
   color:#e7eaee;font-size:13.5px;cursor:pointer}
 button:hover{border-color:#d8a557;color:#ecc689}
</style></head><body>
<div class="box">
  <div class="ico">!</div>
  <h1>账号已到期</h1>
  <p>__REASON__<br>所有功能已锁定，续费后刷新页面即可恢复。</p>
  <button onclick="fetch('/api/auth/logout',{method:'POST'}).then(function(){location.href='/login'})">退出登录</button>
</div>
</body></html>"""


def _lock_page(reason: str) -> str:
    return _LOCK_HTML.replace("__REASON__", (reason or "这个账号的使用期限已经到了。").replace("<", "&lt;"))


@app.middleware("http")
async def _auth_gate(request: Request, call_next):
    """两道门：

    - 单用户模式（默认）：沿用 Basic 口令，除 /health 和静态资源外全挡。
    - 多用户模式（GALLERY_MULTI=1）：用会话 cookie，登录后把该用户自己的库
      和素材目录设进 context，后面的接口全部落在他的数据上。
    """
    path = request.url.path
    # 站点自己的前端路由会往根目录跳（DeepSeek 就跳 /sign_in），一跳就出了反代前缀，
    # iframe 变成 404 白页。来源是反代页面时，把它拉回同一个站点前缀里。
    ref = request.headers.get("referer", "") or ""
    m_px = re.search(r"/api/proxy/([a-z]+)/", ref)
    if m_px and not path.startswith(("/api/", "/static/", "/license")) and path != "/favicon.ico":
        return RedirectResponse("/api/proxy/%s%s" % (m_px.group(1), path), status_code=307)
    if path.startswith("/static/"):
        # 静态资源必须回源校验：换版后 app.js 内容变了、但 ?v= 可能没变，
        # WebView2 会一直嚼缓存里的旧脚本，界面修复看起来「没生效」。
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        return resp
    if path == "/health":
        return await call_next(request)

    if CLIENT_MODE and not MULTI_USER:
        # 老的单机授权门（卡密 / 7 天试用）。1.0.34 起客户端账号统一走云端中心，
        # 「能不能用」由账号的到期日决定（登录后 user_state 那道锁页），
        # 这里就不再用机器卡密再拦一次，否则新用户连登录页都到不了。
        if path.startswith("/api/license") or path in ("/license", "/favicon.ico"):
            return await call_next(request)
        st = lic_status()
        if not st["ok"]:
            if path.startswith("/api/"):
                return JSONResponse({"error": "license_required", "msg": st["msg"]},
                                    status_code=403)
            return RedirectResponse("/license", status_code=302)
        # 授权通过后再过登录门：测试版（GALLERY_MULTI=1）必须注册/登录才能进
        if not MULTI_USER:
            return await call_next(request)

    if not MULTI_USER:
        if OPEN_MODE:
            # 本机网页版：自己家的库，开箱即用，不要口令也不要登录
            return await call_next(request)
        import base64
        hdr = request.headers.get("authorization", "")
        ok = False
        if hdr.startswith("Basic "):
            try:
                user, _, pwd = base64.b64decode(hdr[6:]).decode().partition(":")
                ok = (user == AUTH_USER and pwd == AUTH_PASS)
            except Exception:
                ok = False
        if not ok:
            return Response("需要账号密码才能查看", status_code=401,
                            headers={"WWW-Authenticate": _AUTH_REALM})
        return await call_next(request)

    # ---- 多用户
    if path in _PUBLIC_PATHS:
        return await call_next(request)

    # 动漫页和它自己的接口只对「本机回环」放行：它跑在独立的宿主窗口里，
    # 那个窗口没有登录 cookie，但只连本机 127.0.0.1，外网/局域网地址仍然要登录。
    host = (request.client.host if request.client else "") or ""
    local_ip = host in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
    if local_ip and (path == "/anime" or path.startswith("/anime/")
                     or path.startswith("/api/anime/")):
        return await call_next(request)
    # AI 四站的反代同理：本机网页版没登录时整页 iframe 会 401 卡在转圈。
    # 家里/办公室局域网（192.168.x、10.x、172.16-31.x）访问 8848 时源地址不是回环，
    # 也要放行，否则投到电视/手机上打开也是四站全转圈；公网地址仍然要登录。
    if (_ip_private(host)) and path.startswith("/api/proxy/"):
        return await call_next(request)

    token = request.cookies.get(SESSION_COOKIE) or ""
    user = authmod.session_user(token)
    if not user:
        if path.startswith("/api/"):
            return JSONResponse({"error": "not_login"}, status_code=401)
        return RedirectResponse("/login?next=" + urllib.parse.quote(path), status_code=302)

    st = authmod.user_state(user)
    if not st["ok"] and path not in ("/api/auth/logout", "/favicon.ico"):
        # 到期 = 整站锁定：页面直接给锁定页，接口一律 403，只剩「退出登录」可用
        if path.startswith("/api/"):
            return JSONResponse({"error": "expired", "reason": st["reason"]}, status_code=403)
        return HTMLResponse(_lock_page(st["reason"]), status_code=403)

    _CUR_USER.set(user)
    paths = authmod.user_paths(user["id"])
    if user.get("is_admin"):
        # 管理员就是库的主人：还读原来那份 gallery.db 和 素材库，不另起空库
        db.set_db_path(db.DB_PATH)
    else:
        db.set_db_path(paths["db"])
        if not db.has_schema():
            db.init_db()  # 新用户第一次访问时把表建好
    # 上传类接口先按 Content-Length 粗查配额，超了直接挡掉（测试阶段不限额）
    if (request.method == "POST" and path in _UPLOAD_PATHS and not user.get("is_admin")
            and not getattr(licensemod, "TEST_PHASE", False)):
        try:
            cl = int(request.headers.get("content-length") or 0)
        except Exception:
            cl = 0
        left = max(0, int(user.get("quota_bytes") or 0) - _user_stats(user["id"])[1])
        if cl and cl > left:
            return JSONResponse({"error": f"存储空间不够了：这个文件要 {cl // 1048576} MB，"
                                          f"你只剩 {left // 1048576} MB。删点不用的或换更大配额。"},
                                status_code=413)
    return await call_next(request)


def _user_stats(user_id):
    """该用户库里真实的条目数与占用字节（直接读库，不依赖 usage 表回写）。"""
    try:
        u = authmod.get_user(user_id)
    except Exception:
        u = None
    p = db.DB_PATH if (u and u.get("is_admin")) else authmod.user_paths(user_id)["db"]
    if not os.path.exists(p):
        return 0, 0
    try:
        c = sqlite3.connect(p)
        try:
            n, sz = c.execute(
                "SELECT count(*), COALESCE(SUM(size),0) FROM items").fetchone()
        finally:
            c.close()
        return int(n or 0), int(sz or 0)
    except Exception:
        return 0, 0


def _install_dir():
    if getattr(sys, "frozen", False):
        return os.path.normpath(os.path.dirname(sys.executable))
    return os.path.normpath(os.path.dirname(os.path.abspath(__file__)))


_CENTER_HB = {"started": False}


def _center_heartbeat_loop():
    """每 6 小时报一次「这台机器还在用」，后台就能看到谁在线。断网就静默跳过。"""
    time.sleep(15)
    while True:
        try:
            if center_auth.token():
                center_auth.heartbeat()
        except Exception:
            pass
        time.sleep(6 * 3600)


def _center_heartbeat_start():
    if _CENTER_HB["started"]:
        return
    _CENTER_HB["started"] = True
    try:
        threading.Thread(target=_center_heartbeat_loop, daemon=True).start()
    except Exception:
        pass


_center_heartbeat_start()


def _fix_filename(name):
    """客户端把中文文件名按 RFC2047（=?utf-8?B?…?=）编码传来时还原成正常名字。"""
    if not name:
        return ""
    m = re.match(r"^=\?utf-8\?B\?(.+?)\?=$", name, re.I)
    if m:
        try:
            import base64
            return base64.b64decode(m.group(1)).decode("utf-8", "ignore")
        except Exception:
            return name
    return name


# ---------------------------------------------------------------- 图片
PLACEHOLDER = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="300">'
    b'<rect width="300" height="300" fill="#1b1d21"/>'
    b'<text x="150" y="156" fill="#6b7280" font-size="13" text-anchor="middle"'
    b' font-family="system-ui">no preview</text></svg>'
)

# 素材库的标准子目录：全新安装时这些目录一个都不存在，上传/下载直接 open() 会
# [Errno 2] No such file or directory（对方第一次点「下载入库」就是这么挂的）。
_LIB_SUBDIRS = ("图片", "参考视频", "音乐", "文档", ("链接", "封面"), ("skill归档", "上传"))


def _ensure_lib_dirs():
    """把 素材库 的分类目录补齐；每处落盘前都调一次，exist_ok 很便宜。"""
    for sub in _LIB_SUBDIRS:
        parts = sub if isinstance(sub, tuple) else (sub,)
        try:
            os.makedirs(os.path.join(_lib_root(), *parts), exist_ok=True)
        except OSError:
            pass


_APP_HWND = {}           # key -> 记住的主窗口句柄：窗口被收起/摆到别处后不一定还能枚举到


# ---------------------------------------------------------------- 链接收藏
def _load_links():
    if not os.path.isfile(scanner.LINKS_FILE):
        return []
    try:
        with open(scanner.LINKS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data.get("links", []) if isinstance(data, dict) else data
    except Exception:
        return []


# ---------------------------------------------------------------- musicdl 上游源情报
# musicdl（CharlesPikachu/musicdl）是 PolyForm Noncommercial 授权，明令禁止商用、
# 禁止打包/再分发。帧藏是售卖软件，所以这里**一行它的代码都不搬**，只同步它 README
# 公开的平台清单 + GitHub 提交/发布情报，用来回答两个问题：上游还有哪些平台没接、
# 上游最近修了谁的接口（我们对应脚本大概率也挂了，该跟进）。
MDL_README_API = "https://api.github.com/repos/CharlesPikachu/musicdl/contents/README.md?ref=master"
MDL_README_ALT = "https://raw.githubusercontent.com/CharlesPikachu/musicdl/master/README.md"
MDL_API = "https://api.github.com/repos/CharlesPikachu/musicdl"
MDL_PYPI = "https://pypi.org/pypi/musicdl/json"
MDL_HDR = {"User-Agent": "ZhenCang/1.0 (+local music source index)",
           "Accept": "application/vnd.github+json"}
MDL_TTL = 24 * 3600.0            # 一天一拉（用户定的频率）
MDL_LOCAL = {"酷我": ("kuwo", "site"), "网易云": ("wyy", "site"),
             # 这四家帧藏没走站点直连，但 19 个 LX 音源脚本里确实带着它们的 source 参数
             # （kg/mg/tx/qs），搜索是能搜到的，清单上不能再标「未接入」。
             "酷狗": ("kg", "lx"), "咪咕": ("mg", "lx"),
             "QQ音乐": ("tx", "lx"), "汽水": ("qs", "lx")}


def _mdl_file():
    return os.path.join(db.DATA_DIR, "musicdl_sources.json")


def _mdl_saved():
    try:
        with open(_mdl_file(), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _mdl_get(url, timeout=30, tries=3):
    """raw.githubusercontent 在本地这条线经常读一半就超时，所以先走 jsDelivr 镜像、
    失败再回落官方 raw；GitHub API 只用于提交情报，也带重试。"""
    last = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers=MDL_HDR)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as ex:
            last = ex
            time.sleep(1.2)
    raise RuntimeError(str(last)[:180])


def _mdl_readme():
    """raw/jsDelivr 这两条在本地这条线会被直连重置（系统代理 127.0.0.1:10808 python 不走），
    所以走 GitHub contents API 取 base64 内容——实测 1.7 秒稳拿；再退回 raw。"""
    try:
        d = json.loads(_mdl_get(MDL_README_API, timeout=25, tries=2))
        if d.get("encoding") == "base64" and d.get("content"):
            return base64.b64decode(d["content"]).decode("utf-8", "replace")
    except Exception:
        pass
    return _mdl_get(MDL_README_ALT, timeout=25, tries=2)


_MDL_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def _mdl_parse(text):
    """解析 README 的 Supported Music Client 表格：平台名(中/英)、官网、源文件。
    分类只写在每组第一行（和该行平台挤在同一行），续行第一列为空，不能当分隔行跳过。"""
    out, cat = [], ""
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 5:
            continue
        if cells[0] and not re.search(r"[^\s:\-]", cells[0]):
            continue                     # 只由空白/冒号/短横组成的才是表头分隔行
        m0 = re.match(r"^\*\*(.+?)\*\*$", cells[0])
        if m0:
            cat = m0.group(1)
            if not cells[1].startswith("["):
                continue
        en = _MDL_LINK_RE.search(cells[1])
        cn = _MDL_LINK_RE.search(cells[2]) if len(cells) > 2 else None
        if not en or not en.group(1).endswith("MusicClient"):
            continue
        py = ""
        for c in cells[3:]:
            m = re.search(r"\[([\w.]+\.py)\]\(([^)]+)\)", c)
            if m:
                py = m.group(1)
                break
        out.append({"en": en.group(1), "site": en.group(2),
                    "cn": cn.group(1) if cn else en.group(1),
                    "file": py, "cat": cat})
    return out


def _mdl_commits(per_page=60):
    try:
        d = json.loads(_mdl_get("%s/commits?per_page=%d" % (MDL_API, per_page)))
    except Exception:
        return []
    out = []
    for it in d if isinstance(d, list) else []:
        c = it.get("commit") or {}
        out.append({"sha": (it.get("sha") or "")[:7],
                    "at": ((c.get("committer") or {}).get("date") or "")[:10],
                    "msg": ((c.get("message") or "").splitlines() or [""])[0][:160]})
    return out


def _mdl_release():
    """这个仓库的 GitHub release 只有一个 clitools 子包，版本号得看 PyPI。"""
    try:
        d = json.loads(_mdl_get(MDL_PYPI, timeout=20, tries=2))
        ver = (d.get("info") or {}).get("version") or ""
        files = (d.get("releases") or {}).get(ver) or []
        at = (files[0].get("upload_time_iso_8601") or "")[:10] if files else ""
        return {"version": ver, "at": at, "name": "musicdl"}
    except Exception:
        return {}
    r = d[0]
    return {"tag": r.get("tag_name") or "", "at": (r.get("published_at") or "")[:10],
            "name": r.get("name") or "", "recent": [
                {"tag": x.get("tag_name") or "", "at": (x.get("published_at") or "")[:10]}
                for x in d]}


def _lx_script_count():
    """装机版把 lx-sources 放在 exe 同级（冻结后 __file__ 在 _internal 里），两边都得认。"""
    dirs = [os.path.dirname(os.path.abspath(__file__))]
    if getattr(sys, "frozen", False):
        dirs.append(os.path.dirname(os.path.abspath(sys.executable)))
    for d in dirs:
        p = os.path.join(d, "lx-sources")
        if os.path.isdir(p):
            return len([f for f in os.listdir(p) if f.endswith(".js") and not f.startswith("_")])
    return 0


def _mdl_sync():
    """拉一次上游情报并落盘。失败就保留旧文件，绝不把空表写进去。"""
    text = _mdl_readme()
    plats = _mdl_parse(text)
    if not plats:
        raise RuntimeError("上游表格没解析出平台")
    rel, cm = _mdl_release(), _mdl_commits()
    lx_n = _lx_script_count()
    low = [(c["at"], c["msg"]) for c in cm]
    for p in plats:
        hit = next(((v, m) for k, (v, m) in MDL_LOCAL.items()
                    if (p["cn"] or "").startswith(k)), None)
        p["local"] = hit[0] if hit else ""
        p["mode"] = hit[1] if hit else ""
        stem = (p["file"] or "").replace(".py", "").lower()
        keys = [k for k in (stem, p["en"].replace("MusicClient", "").lower(), p["cn"].lower()) if len(k) >= 3]
        p["last"] = ""
        p["last_msg"] = ""
        for at, msg in low:
            if any(k in msg.lower() for k in keys):
                p["last"], p["last_msg"] = at, msg
                break
    data = {"generated_at": int(time.time()), "ok": True,
            "upstream": {"repo": "CharlesPikachu/musicdl", "release": rel,
                         "commits": cm[:20], "lx_count": lx_n},
            "platforms": plats}
    os.makedirs(os.path.dirname(_mdl_file()), exist_ok=True)
    tmp = _mdl_file() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _mdl_file())
    return data


_MDL_ST = {"at": 0.0, "busy": False, "err": "", "started": False}


def _mdl_tick(force=False):
    if _MDL_ST["busy"]:
        return
    old = _mdl_saved()
    if not force and old.get("generated_at") and time.time() - old["generated_at"] < MDL_TTL:
        return
    _MDL_ST["busy"] = True
    try:
        _mdl_sync()
        _MDL_ST["at"], _MDL_ST["err"] = time.time(), ""
    except Exception as ex:
        _MDL_ST["err"] = str(ex)[:200]
    finally:
        _MDL_ST["busy"] = False


def _mdl_loop():
    time.sleep(3)
    while True:
        try:
            _mdl_tick()
        except Exception:
            pass
        time.sleep(3600)


def _mdl_start():
    if _MDL_ST["started"]:
        return
    _MDL_ST["started"] = True
    try:
        threading.Thread(target=_mdl_loop, daemon=True).start()
    except Exception:
        pass


_mdl_start()


# ---------------------------------------------------------------- 视频链接提取（yt-dlp）
# 视频页签里的「粘贴链接 → 解析 → 下载入库」，内核是 yt-dlp，支持的平台由 yt-dlp 决定
# （B站 / 抖音 / 快手 / 西瓜 / 小红书 / YouTube / Vimeo / X …）。
# YouTube、Vimeo 这类站在国内要挂代理：代理地址存在库的 meta 里，配一次就长期有效。
try:
    import yt_dlp
    YTDLP_OK = True
    YTDLP_VER = yt_dlp.version.__version__
except Exception:
    yt_dlp = None
    YTDLP_OK = False
    YTDLP_VER = ""


def _impersonate_ready(target):
    """yt-dlp 只在它自己认这个伪装目标时才让传 impersonate，否则 YoutubeDL 一初始化就
    AssertionError（空消息，界面只会显示「失败」）。所以先真造一次对象验一下。"""
    if not target or not YTDLP_OK:
        return False
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "impersonate": target}):
            return True
    except Exception:
        return False


try:
    import curl_cffi  # noqa: F401   装上它 yt-dlp 才能伪装成真 Chrome 的 TLS 指纹
    YDL_IMPERSONATE = "chrome" if _impersonate_ready("chrome") else None
except Exception:
    YDL_IMPERSONATE = None
_SNAPTIK_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


try:
    from curl_cffi import requests as _cffi_req
except Exception:
    _cffi_req = None


# ---------------------------------------------------------------- 影视·内嵌窗口
# 影视板块现在只接入了动漫（板块内常驻 iframe）；B站/抖音/红果/YouTube 的实现已清理，
# 前端只留副标签按钮。
# 下面这套 BiliHost 宿主配置保留给 AI 的 DeepSeek/椒图/扣子使用。
def _tool_dir(name: str) -> str:
    """tools 子目录：源码运行在代码旁；打包后优先 exe 同级，其次解包目录。"""
    cands = []
    if getattr(sys, "frozen", False):
        cands.append(os.path.join(os.path.dirname(sys.executable), "tools", name))
        cands.append(os.path.join(getattr(sys, "_MEIPASS", ""), "tools", name))
    cands.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", name))
    for p in cands:
        if os.path.isdir(p):
            return p
    return cands[0]


BILI_DIR = _tool_dir("bili-host")
BILI_EXE = os.path.join(BILI_DIR, "BiliHost.exe")

# 影视板块的每个副标签 = 一个站点：各自一个宿主进程、各自一份登录态
EMBED_SITES = {
    # 动漫是板块内常驻 iframe
    "anime":    {"name": "动漫", "home_path": "/anime", "port": 8853, "data": "profile-animeweb", "strict": False},
    # 抖音：官网用 JS 反嵌，iframe 里直接白屏/禁止图标（实拍确认），只能走独立宿主窗口贴进板块。
    # 每个站点一份 profile，抖音扫码登录态就存在这里，下次打开还在。
    "douyin":   {"name": "抖音", "home": "https://www.douyin.com/jingxuan", "port": 8860, "data": "profile-douyin", "strict": True},
    # B站/红果 本来能 iframe，但跨域 iframe 里的 video 脚本碰不到：
    # 切站点时按不停（两个站一起出声），也搬不成独立弹窗接着放。
    # 改成和抖音同一套宿主窗口后，PAUSE / FLOAT 一条指令就够，页面也不再随板块重排。
    "bili":     {"name": "B站", "home": "https://www.bilibili.com/", "port": 8861, "data": "profile-biliweb", "strict": True},
    "hongguo":  {"name": "红果", "home": "https://hongguoduanju.com/?tab=feed", "port": 8862, "data": "profile-hongguo", "strict": False},
    # AI 板块的 DeepSeek / 椒图 / 扣子：官方禁止 iframe 或嵌了会出图层问题，各走一个独立宿主窗口
    "deepseek": {"name": "DeepSeek", "home": "https://chat.deepseek.com/", "port": 8857, "data": "profile-deepseek-host", "strict": False},
    # 椒图：嵌 iframe 时它自己按 outerWidth/innerWidth 算「页面缩放」，必弹「缩放异常 190%」，
    # 只能改走独立宿主窗口（窗口内 outer≈inner，就不会误判）
    "jiaotu":   {"name": "椒图", "home": "https://www.jiaotuai.cn/", "port": 8858, "data": "profile-jiaotu", "strict": False},
    # 扣子：扣子前端要用 crypto.randomUUID，而它只在「安全上下文」才有；本站是 http://192.168.1.6 局域网地址，
    # 里面嵌 https 的扣子 iframe 也算不安全上下文（嵌套上下文要所有祖先都可信），会报「服务器异常 crypto.randomUUID is not a function」，
    # 所以扣子也改走独立宿主窗口（顶层窗口 https，安全上下文成立）
    "coze":     {"name": "扣子", "home": "https://www.coze.cn/", "port": 8859, "data": "profile-coze", "strict": False},
    # 网页板块：库里任何一条「链接」都可以在帧藏里直接看，不弹系统浏览器。
    # 首页先落在本机的深色空页（不跑外网、不闪别人的首页），随后 NAV 到目标站。
    "web":      {"name": "网页", "home_path": "/static/web_blank.html",
                 "port": 8864, "data": "profile-web", "strict": False},
}

ANIME_EXE = os.path.join(_tool_dir("anime-republic"), "dmghg.exe")
_ANIME_PROC = None
_ANIME_LOCK = threading.Lock()

# 通用原生窗口桥：动漫共和国贴片宿主复用
DOCK_BRIDGE = os.path.join(_tool_dir("zed-dock"), "ZedDock.exe")


_SELF_PORT = int(os.environ.get("GALLERY_PORT") or 8848)


def _embed(site):
    found = EMBED_SITES.get(site)
    if not found:
        raise HTTPException(400, "没有这个站点：%s" % site)
    s = dict(found)
    # 客户端与开发机源码版可同时打开：宿主端口错开，避免两个页面互相隐藏/抢窗口。
    offset = int(os.environ.get("GALLERY_PANEL_PORT_OFFSET", "20" if CLIENT_MODE else "0"))
    if offset and s.get("port"):
        s["port"] = int(s["port"]) + offset
    return s


def _bili_panel_log(msg):
    """影视面板的收放日志：出问题一眼能看出是「没发指令」还是「窗口没听」。"""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "logs", "bili-panel.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def _anime_owned():
    return _ANIME_PROC if _ANIME_PROC is not None and _ANIME_PROC.poll() is None else None


# ---- 贴进板块后钉死位置：有人拖它、程序自己挪它，都在 80ms 内拉回来 ----
_ANIME_GUARD = {"mode": "off", "rect": None, "thread": None}


def _anime_hwnd(pid):
    """该进程下的 Flutter 主窗口（动漫客户端窗口类名里带 FLUTTER）。"""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    hit = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(h, _l):
        p = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid:
            buf = ctypes.create_unicode_buffer(160)
            u.GetClassNameW(h, buf, 160)
            if "FLUTTER" in buf.value.upper():
                hit.append(h)
        return True

    try:
        u.EnumWindows(_cb, 0)
    except Exception:
        return 0
    return hit[0] if hit else 0


def _anime_guard_loop():
    """贴片态守位：位置或尺寸一旦偏离就立刻拉回原位。"""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    rc = wintypes.RECT()
    while True:
        time.sleep(0.08)
        if _ANIME_GUARD["mode"] != "docked":
            continue
        rect = _ANIME_GUARD["rect"]
        if not rect:
            continue
        proc = _anime_owned()
        if proc is None:
            continue
        h = _anime_hwnd(proc.pid)
        if not h:
            continue
        if not u.GetWindowRect(h, ctypes.byref(rc)):
            continue
        x, y, w, hh = rect
        dw = (rc.right - rc.left) - w
        dh = (rc.bottom - rc.top) - hh
        if abs(rc.left - x) <= 2 and abs(rc.top - y) <= 2 and abs(dw) <= 4 and abs(dh) <= 4:
            continue
        # NOACTIVATE|NOZORDER：拉回时不抢焦点、不打乱层级
        u.SetWindowPos(h, 0, x, y, w, hh, 0x0010 | 0x0004)


def _anime_guard_start(x, y, w, h):
    _ANIME_GUARD["rect"] = (int(x), int(y), int(w), int(h))
    _ANIME_GUARD["mode"] = "docked"
    th = _ANIME_GUARD.get("thread")
    if th is None or not th.is_alive():
        th = threading.Thread(target=_anime_guard_loop, daemon=True)
        _ANIME_GUARD["thread"] = th
        th.start()


def _anime_guard_off():
    _ANIME_GUARD["mode"] = "off"


# ---- 弹窗态自己接管顶部拖动条 ----
# 这个 Flutter 客户端在剥边框和加边框两种状态下都收不到系统标题栏拖动，
# 所以弹窗时由这边按鼠标位移搬窗口：顶部一条（避开右侧关闭/最小化按钮）能拖，
# 其它地方照常点视频，不影响。
_ANIME_DRAG = {"mode": "off", "thread": None, "grab": None}


def _anime_drag_loop():
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    pt = wintypes.POINT()
    rc = wintypes.RECT()
    while True:
        time.sleep(0.03)
        if _ANIME_DRAG["mode"] != "float":
            _ANIME_DRAG["grab"] = None
            continue
        proc = _anime_owned()
        if proc is None:
            continue
        h = _anime_hwnd(proc.pid)
        if not h:
            continue
        if not u.GetWindowRect(h, ctypes.byref(rc)):
            continue
        try:
            down = bool(u.GetAsyncKeyState(0x01) & 0x8000)
            u.GetCursorPos(ctypes.byref(pt))
        except Exception:
            continue
        if down:
            if _ANIME_DRAG["grab"] is None:
                # 顶栏能拖的区域：左边让出 logo，右边让出关闭/最小化按钮
                if (rc.left + 56 <= pt.x <= rc.right - 150) and (rc.top <= pt.y <= rc.top + 38):
                    _ANIME_DRAG["grab"] = (pt.x - rc.left, pt.y - rc.top)
            else:
                gx, gy = _ANIME_DRAG["grab"]
                # NOSIZE|NOZORDER|NOACTIVATE：只搬位置，不改尺寸、不抢焦点
                u.SetWindowPos(h, 0, pt.x - gx, pt.y - gy, 0, 0, 0x0001 | 0x0004 | 0x0010)
        elif _ANIME_DRAG["grab"] is not None:
            _ANIME_DRAG["grab"] = None


def _anime_drag_mode(mode):
    _ANIME_DRAG["mode"] = mode
    if mode == "off":
        _ANIME_DRAG["grab"] = None
        return
    th = _ANIME_DRAG.get("thread")
    if th is None or not th.is_alive():
        th = threading.Thread(target=_anime_drag_loop, daemon=True)
        _ANIME_DRAG["thread"] = th
        th.start()


def _anime_start():
    """启动随包动漫客户端，只跟踪本次启动的 PID，不接管用户另外开的实例。"""
    global _ANIME_PROC
    with _ANIME_LOCK:
        if _anime_owned() is not None:
            return
        if not os.path.isfile(ANIME_EXE):
            raise HTTPException(500, "内置动漫共和国程序缺失")
        root = os.path.join(db.DATA_DIR, "anime-home")
        env = os.environ.copy()
        for name, key in (("appdata", "APPDATA"), ("local", "LOCALAPPDATA"),
                          ("temp", "TEMP"), ("temp", "TMP")):
            folder = os.path.join(root, name)
            os.makedirs(folder, exist_ok=True)
            env[key] = folder
        try:
            _ANIME_PROC = subprocess.Popen(
                [ANIME_EXE], cwd=os.path.dirname(ANIME_EXE), env=env, close_fds=True,
                creationflags=0x00000008 | 0x00000200)
        except Exception as e:
            raise HTTPException(500, "动漫共和国启动失败：%s" % e)


def _anime_stop():
    global _ANIME_PROC
    proc, _ANIME_PROC = _ANIME_PROC, None
    if proc is not None and proc.poll() is None:
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, creationflags=0x08000000, timeout=8)
        except Exception:
            pass


def _anime_cmd(cmd, timeout=6.0):
    """把影视面板的通用命令翻译成外部原生窗口操作。"""
    parts = (cmd or "").split()
    op = parts[0].upper() if parts else ""
    if op == "PING":
        return "OK" if _anime_owned() is not None else "ERR not-running"
    if op == "PLAYING":
        return "OK 0"       # 无法可靠读取第三方播放器状态，绝不错误暂停库内音乐
    if op == "PAUSE":
        return "OK"
    if op == "CLOSE":
        _anime_guard_off()
        _anime_drag_mode("off")
        _anime_stop()
        return "OK"
    proc = _anime_owned()
    if proc is None:
        return "ERR not-running"
    args = []
    if op == "DOCK" and len(parts) >= 5:
        # 前端第 6 段是归属主窗口 HWND；动漫这条之前漏带，导致窗口挂不上主窗、游离在桌面。
        # parts[1..4] = x y w h，parts[5] = owner（没有就补 0，由 Dock 自己反查）
        owner = parts[5] if len(parts) >= 6 else "0"
        args = ["SHOW"] + parts[1:5] + [owner]
    elif op == "FLOAT":
        # 弹窗尺寸和位置由这边定：右下角固定小窗，切走一眼就看出已经从板块里出来了
        try:
            import ctypes
            sw, sh = ctypes.windll.user32.GetSystemMetrics(0), ctypes.windll.user32.GetSystemMetrics(1)
            pw, ph = 1024, 640
            px, py = max(24, sw - pw - 40), max(24, sh - ph - 96)
        except Exception:
            pw, ph, px, py = 1024, 640, 1400, 640
        args = ["FLOAT", str(px), str(py), str(pw), str(ph)]
    elif op in ("HIDE", "STATUS"):
        args = [op]
    else:
        return "OK"
    env = os.environ.copy()
    env["ZC_DOCK_PID"] = str(proc.pid)
    env["ZC_DOCK_EXE"] = ANIME_EXE
    try:
        r = subprocess.run([DOCK_BRIDGE] + args, capture_output=True, env=env,
                           creationflags=0x08000000, timeout=35 if op == "DOCK" else timeout)
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
    except Exception as e:
        return "ERR " + str(e)
    if r.returncode != 0 or not out.startswith("OK"):
        return "ERR " + (out or "动漫主窗口尚未就绪")
    if op == "DOCK":
        # 贴上之后就守住这块矩形，拖不走
        _anime_guard_start(parts[1], parts[2], parts[3], parts[4])
        _anime_drag_mode("off")
    elif op in ("FLOAT", "HIDE"):
        # 弹窗/收起：解除守位；弹窗态改由拖动条接管
        _anime_guard_off()
        _anime_drag_mode("float" if op == "FLOAT" else "off")
    if op == "STATUS":
        try:
            p = out.split()
            return "OK " + json.dumps({
                "ready": True, "visible": p[1] == "1", "os_visible": p[1] == "1",
                "x": int(p[2]), "y": int(p[3]), "w": int(p[4]), "h": int(p[5]),
                "url": "native://anime-republic", "err": ""})
        except Exception:
            return "ERR 动漫窗口状态无法识别"
    return out


def _bili_cmd(site, cmd, timeout=6.0):
    """跟内嵌窗口说一句，读一行回复（行协议见 tools\\bili-host\\BiliHost.cs）。"""
    cfg = _embed(site)
    if cfg.get("native"):
        return _anime_cmd(cmd, timeout)
    port = int(_embed(site)["port"])
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall((cmd + "\n").encode("utf-8"))
        buf = b""
        while not buf.endswith(b"\n") and len(buf) < 8192:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    return buf.decode("utf-8", "replace").strip()


def _bili_running(site="bili"):
    try:
        return _bili_cmd(site, "PING", 1.2) == "OK"
    except Exception:
        return False


def _bili_start_raw(site="bili"):
    """把对应站点的内嵌窗口拉起来。已在跑就直接复用（它自己保证单实例）。"""
    cfg = _embed(site)
    if cfg.get("native"):
        _anime_start()
        return
    env = os.environ.copy()
    env.pop("ZC_PROXY", None)
    if _bili_running(site):
        return
    if not os.path.isfile(BILI_EXE):
        raise HTTPException(500, "内嵌窗口程序缺失：%s" % BILI_EXE)
    cfg = _embed(site)
    home = cfg.get("home") or ""
    if cfg.get("home_path"):
        # 动漫这类本机页面：宿主窗口自己开一个，指向当前端口
        home = "http://127.0.0.1:%d%s" % (_SELF_PORT, cfg["home_path"])
    data = os.path.join(BILI_DIR, cfg["data"])
    try:
        os.makedirs(data, exist_ok=True)
    except Exception:
        pass
    try:
        argv = [BILI_EXE, "--data", data, "--port", str(cfg["port"]),
                "--home", home, "--title", cfg["name"],
                "--strict-home", "1" if cfg.get("strict") else "0"]
        # 视频下载里已配置的 cookies.txt 复用给宿主（独立 profile 默认拿不到登录态）
        try:
            ck = (db.get_meta("ytdlp.cookies", "") or "").strip()
            if ck and os.path.isfile(ck):
                argv += ["--cookies", ck]
        except Exception:
            pass
        subprocess.Popen(
            argv,
            cwd=BILI_DIR, close_fds=True, env=env,
            creationflags=0x00000008 | 0x00000200,   # DETACHED_PROCESS | NEW_PROCESS_GROUP
        )
    except Exception as e:
        raise HTTPException(500, "内嵌窗口没起来：%s" % e)
    for _ in range(100):
        time.sleep(0.1)
        if _bili_running(site):
            return
    raise HTTPException(500, "内嵌窗口没响应，看 tools\\bili-host\\host.log")


_BILI_START_LOCK = {k: threading.Lock() for k in EMBED_SITES}


def _bili_start(site="bili"):
    """带锁启动：预热线程和用户点击可能同时来，没锁会各开一个进程互相抢端口。"""
    with _BILI_START_LOCK[site]:
        _bili_start_raw(site)


def _bili_warm_loop():
    """开机后台把「宿主窗口」型的站点先拉起来（不显示），点开就是现成的页面。
    以前是用户点一下才 spawn + 冷启动 WebView2 + 整站加载，等待就是这么来的。
    DeepSeek（AI 板块）放在最前面：它是最常点的一个。"""
    time.sleep(6.0)
    for site in ("deepseek", "douyin", "bili", "hongguo"):
        try:
            if not _bili_running(site):
                _bili_start(site)
                _bili_panel_log("[%s] warmup done" % site)
        except Exception as e:
            _bili_panel_log("[%s] warmup err %s" % (site, e.__class__.__name__))
        time.sleep(2.5)


def _bili_warm_start():
    try:
        threading.Thread(target=_bili_warm_loop, daemon=True).start()
    except Exception:
        pass
_PROXY_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


_DS_IP_CACHE = {"ips": [], "ts": 0.0}


def _ds_real_ips():
    """DoH 查 chat.deepseek.com 的真实 A 记录（缓存 10 分钟），绕开被 hosts 劫持的系统解析。"""
    now = time.time()
    if _DS_IP_CACHE["ips"] and now - _DS_IP_CACHE["ts"] < 600:
        return list(_DS_IP_CACHE["ips"])
    for tpl in ("https://223.5.5.5/resolve?name=chat.deepseek.com&type=A",
                "https://doh.pub/dns-query?name=chat.deepseek.com&type=A"):
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(tpl, headers={"accept": "application/dns-json",
                                                       "user-agent": "zc"})
            with opener.open(req, timeout=6) as r:
                data = json.loads(r.read().decode("utf-8", "ignore"))
            ips = [a["data"] for a in data.get("Answer", []) if a.get("type") == 1]
            if ips:
                _DS_IP_CACHE["ips"] = ips
                _DS_IP_CACHE["ts"] = now
                return ips
        except Exception:
            continue
    return list(_DS_IP_CACHE["ips"])


def _proxy_upstream_request(method, url, headers, body, site=None):
    """全方法转发（模拟 Chrome TLS 指纹），流式返回。"""
    from curl_cffi import requests as cffi_requests
    kw = {}
    # DeepSeek 的域名现在被 hosts 指到本机 443 网关，反代再走系统解析就会自己转自己，
    # 这里用 DoH 拿真实 IP，让 curl 直接连上游（网关与反代两条路都不断）
    if site == "deepseek":
        ips = _ds_real_ips()
        if ips:
            from curl_cffi import CurlOpt
            kw["curl_options"] = {CurlOpt.RESOLVE: ["chat.deepseek.com:443:%s" % ip for ip in ips]}
    return cffi_requests.request(
        method, url, headers=headers, data=body, stream=True, timeout=60,
        impersonate="chrome", allow_redirects=True, **kw)


# routers 的统一出口（含下划线开头的内部名）
__all__ = [n for n in globals() if not n.startswith("__")]
