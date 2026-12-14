# -*- coding: utf-8 -*-
"""帧藏授权中心：云端账号 + 官网下载页 + 管理后台（单文件可跑）。

口径（已与站长确认）
--------------------
1. 账号只存云端，客户端不再保留账号库
2. 免费内测，只发卡密，不接支付
3. 后台只有站长一个人用（users.is_admin）
4. 暂时没有域名：先用 http://IP:8890 跑，之后换域名只改客户端 center_url.txt

启动
----
    python center_app.py                # 默认 8890
    ZC_PORT=9000 python center_app.py

首次启动会用环境变量 ZC_ADMIN / ZC_ADMIN_PASS 建管理员，
默认 admin / Zc@2026#Admin（第一次登录后请立刻改密码）。
"""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request, Response, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(ROOT, "center.db")
WEB_DIR = os.path.join(ROOT, "web")
RELEASE_DIR = os.path.join(ROOT, "releases")
SECRET_PATH = os.path.join(ROOT, "center.secret")
os.makedirs(RELEASE_DIR, exist_ok=True)

COOKIE = "zc_sess"
SESSION_DAYS = 30
PBKDF2_ROUNDS = 200_000
DL_TTL = 600  # 下载直链有效期（秒）
FIRST_MONTH_DAYS = 30      # 注册即送的首月免费天数（不再需要邀请码）
INVITE_REWARD_DAYS = 15    # 每带来一个「真的用起来了」的新用户，邀请人加的天数


# ---------------------------------------------------------------- 基础设施
def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def conn():
    c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def secret() -> bytes:
    if os.path.exists(SECRET_PATH):
        return open(SECRET_PATH, "rb").read()
    s = secrets.token_bytes(32)
    with open(SECRET_PATH, "wb") as f:
        f.write(s)
    return s


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  pwd TEXT NOT NULL,
  nickname TEXT DEFAULT '',
  email TEXT DEFAULT '',
  created_at TEXT,
  last_login TEXT,
  expire_at TEXT,
  status TEXT DEFAULT 'active',
  is_admin INTEGER DEFAULT 0,
  invite_by TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY,
  uid INTEGER NOT NULL,
  ip TEXT DEFAULT '',
  ua TEXT DEFAULT '',
  created_at TEXT,
  last_seen TEXT,
  revoked INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS devices(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uid INTEGER NOT NULL,
  machine_id TEXT NOT NULL,
  app_version TEXT DEFAULT '',
  os TEXT DEFAULT '',
  first_seen TEXT,
  last_seen TEXT,
  UNIQUE(uid, machine_id)
);
CREATE TABLE IF NOT EXISTS invites(
  code TEXT PRIMARY KEY,
  days INTEGER DEFAULT 30,
  used_by INTEGER DEFAULT 0,
  created_at TEXT,
  owner INTEGER DEFAULT 0,
  note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS rewards(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uid INTEGER NOT NULL,
  from_uid INTEGER NOT NULL,
  days INTEGER DEFAULT 0,
  machine_id TEXT DEFAULT '',
  ip TEXT DEFAULT '',
  at TEXT
);
CREATE TABLE IF NOT EXISTS codes(
  code TEXT PRIMARY KEY,
  days INTEGER DEFAULT 30,
  used_by INTEGER DEFAULT 0,
  used_at TEXT DEFAULT '',
  note TEXT DEFAULT '',
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS auth_logs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uid INTEGER DEFAULT 0,
  username TEXT DEFAULT '',
  action TEXT,
  ok INTEGER DEFAULT 1,
  ip TEXT DEFAULT '',
  ua TEXT DEFAULT '',
  at TEXT
);
CREATE TABLE IF NOT EXISTS releases(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  version TEXT NOT NULL,
  filename TEXT NOT NULL,
  path TEXT NOT NULL,
  size INTEGER DEFAULT 0,
  sha256 TEXT DEFAULT '',
  notes TEXT DEFAULT '',
  published_at TEXT,
  count INTEGER DEFAULT 0,
  hot_filename TEXT DEFAULT '',
  hot_path TEXT DEFAULT '',
  hot_size INTEGER DEFAULT 0,
  hot_sha256 TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS download_logs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rid INTEGER DEFAULT 0,
  uid INTEGER DEFAULT 0,
  version TEXT DEFAULT '',
  ip TEXT DEFAULT '',
  ua TEXT DEFAULT '',
  at TEXT
);
"""


def ref_code_for(c, uid) -> str:
    """每个用户一个专属邀请码。第一次要用时才生成，避免建号就占一堆码。"""
    row = c.execute("SELECT ref_code FROM users WHERE id=?", (uid,)).fetchone()
    if row and (row["ref_code"] or ""):
        return row["ref_code"]
    for _ in range(20):
        code = "ZC" + secrets.token_hex(3).upper()
        if not c.execute("SELECT 1 FROM users WHERE ref_code=?", (code,)).fetchone():
            c.execute("UPDATE users SET ref_code=? WHERE id=?", (code, uid))
            c.commit()
            return code
    return ""


def _perm(user) -> bool:
    try:
        return bool(user["permanent"])
    except Exception:
        return False


def _migrate(c):
    """老库补列：SQLite 只能一列一列地加，加过就跳过。"""
    def add(table, col, ddl):
        have = [r["name"] for r in c.execute("PRAGMA table_info(%s)" % table)]
        if col not in have:
            c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, ddl))

    add("users", "permanent", "INTEGER DEFAULT 0")     # 后台勾了永久免费
    add("users", "invited_by", "INTEGER DEFAULT 0")     # 邀请人 uid（以前只存了码，算不了账）
    add("users", "ref_code", "TEXT DEFAULT ''")         # 自己的邀请码
    add("users", "reward_days", "INTEGER DEFAULT 0")    # 靠邀请累计拿到的天数
    add("users", "used_at", "TEXT DEFAULT ''")          # 首次真正使用（心跳）的时间，奖励就发这一次
    add("invites", "owner", "INTEGER DEFAULT 0")        # 这张邀请码是谁的
    add("invites", "note", "TEXT DEFAULT ''")
    add("releases", "hot_filename", "TEXT DEFAULT ''")
    add("releases", "hot_path", "TEXT DEFAULT ''")
    add("releases", "hot_size", "INTEGER DEFAULT 0")
    add("releases", "hot_sha256", "TEXT DEFAULT ''")
    c.commit()
    for r in c.execute("SELECT id FROM users WHERE ref_code IS NULL OR ref_code=''").fetchall():
        ref_code_for(c, r["id"])
    c.commit()


def init():
    c = conn()
    c.executescript(SCHEMA)
    c.commit()
    _migrate(c)
    au = os.environ.get("ZC_ADMIN", "admin")
    ap = os.environ.get("ZC_ADMIN_PASS", "Zc@2026#Admin")
    # 只在「一个用户都没有」时建初始化管理员：以前是按用户名判断，站长把默认
    # admin 删掉、换用自己的账号当管理员之后，一重启 admin 就又被塞回来了。
    if not c.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        c.execute(
            "INSERT INTO users(username,pwd,nickname,created_at,expire_at,status,is_admin)"
            " VALUES(?,?,?,?,?,?,1)",
            (au, hash_password(ap), "站长", now(), far(), "active"))
        c.commit()
        print("[center] 已创建管理员 %s / %s（请登录后立即改密码）" % (au, ap))
    c.close()


def far(days=3650):
    return (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")


def hash_password(pwd: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return "pbkdf2$%d$%s$%s" % (PBKDF2_ROUNDS, salt.hex(), dk.hex())


def verify_password(pwd: str, stored: str) -> bool:
    try:
        tag, rounds, salt_hex, hash_hex = stored.split("$")
        if tag != "pbkdf2":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"),
                                 bytes.fromhex(salt_hex), int(rounds))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def log(c, uid, username, action, ok=1, ip="", ua=""):
    c.execute("INSERT INTO auth_logs(uid,username,action,ok,ip,ua,at) VALUES(?,?,?,?,?,?,?)",
              (uid or 0, username or "", action, 1 if ok else 0, ip or "", (ua or "")[:200], now()))


def days_left(user) -> int:
    if _perm(user):
        return 9999
    exp = user["expire_at"] or ""
    if not exp:
        return 0
    try:
        d = (datetime.strptime(exp[:10], "%Y-%m-%d") - datetime.now()).days
        return max(0, d)
    except Exception:
        return 0


def expire_text(user) -> str:
    """界面上给人看的到期：永久就是「永久」，别再显示 2099 这种假日期。"""
    if _perm(user):
        return "永久"
    return user["expire_at"] or ""


def _extend(c, uid, days, reward=False):
    """给某个账号顺延天数：从「现在」和「原到期日」里较晚的那个往后加。"""
    u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not u:
        return ""
    start = datetime.now()
    base = u["expire_at"] or ""
    if base:
        try:
            old = datetime.strptime(base[:10], "%Y-%m-%d")
            if old > start:
                start = old
        except Exception:
            pass
    exp = (start + timedelta(days=int(days))).strftime("%Y-%m-%d")
    c.execute("UPDATE users SET expire_at=? WHERE id=?", (exp, uid))
    if reward:
        c.execute("UPDATE users SET reward_days=COALESCE(reward_days,0)+? WHERE id=?",
                  (int(days), uid))
    return exp


def client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for") or ""
    if xff:
        return xff.split(",")[0].strip()
    return (request.client.host if request.client else "") or ""


# ---------------------------------------------------------------- 应用
app = FastAPI(title="帧藏授权中心", docs_url=None, redoc_url=None)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                   allow_headers=["*"], allow_credentials=False)


@app.on_event("startup")
def _startup():
    init()


class Cred(BaseModel):
    username: str
    password: str
    invite: Optional[str] = ""
    email: Optional[str] = ""


class Pwd(BaseModel):
    old: str
    new: str


class Profile(BaseModel):
    nickname: Optional[str] = None
    email: Optional[str] = None


class Redeem(BaseModel):
    code: str


class Beat(BaseModel):
    machine_id: str
    app_version: Optional[str] = ""
    os: Optional[str] = ""
    key_fp: Optional[str] = ""


class AdminStatus(BaseModel):
    status: str


class AdminDays(BaseModel):
    days: int


class AdminCode(BaseModel):
    days: int = 30
    count: int = 1
    note: Optional[str] = ""


class AdminRelease(BaseModel):
    version: str
    path: Optional[str] = ""
    notes: Optional[str] = ""
    hot_path: Optional[str] = ""


def cur_user(request: Request):
    tok = request.cookies.get(COOKIE) or ""
    if not tok:
        raise HTTPException(401, "未登录")
    c = conn()
    try:
        s = c.execute("SELECT * FROM sessions WHERE token=? AND revoked=0", (tok,)).fetchone()
        if not s:
            raise HTTPException(401, "登录已失效")
        u = c.execute("SELECT * FROM users WHERE id=?", (s["uid"],)).fetchone()
        if not u or u["status"] != "active":
            raise HTTPException(403, "账号不可用")
        c.execute("UPDATE sessions SET last_seen=? WHERE token=?", (now(), tok))
        c.commit()
        return dict(u)
    finally:
        c.close()


def admin_user(u=Depends(cur_user)):
    if not u.get("is_admin"):
        raise HTTPException(403, "需要管理员")
    return u


# ---------------------------------------------------------------- 页面
def page(name):
    p = os.path.join(WEB_DIR, name)
    if not os.path.isfile(p):
        raise HTTPException(404, "页面未安装")
    return FileResponse(p, headers={"Cache-Control": "no-store"})


@app.get("/")
def p_index():
    return page("index.html")


@app.get("/download")
def p_download(request: Request):
    """点「下载」直接落盘：不再有介绍页，命中即下最新版安装包。"""
    c = conn()
    try:
        r = latest_release(c)
        if not r:
            raise HTTPException(404, "还没有发布任何版本")
        return _serve_release(c, r, request)
    finally:
        c.close()


@app.get("/login")
def p_login():
    return page("login.html")


@app.get("/register")
def p_register():
    return page("register.html")


@app.get("/account")
def p_account():
    return page("account.html")


@app.get("/admin")
def p_admin():
    return page("admin.html")


@app.get("/site.css")
def p_site_css():
    return page("site.css")


@app.get("/img/{name}")
def p_img(name: str):
    if not re.match(r"^[A-Za-z0-9_.-]+\.(jpg|jpeg|png|webp|svg)$", name):
        raise HTTPException(404, "图片不存在")
    p = os.path.join(WEB_DIR, "img", name)
    if not os.path.isfile(p):
        raise HTTPException(404, "图片不存在")
    return FileResponse(p, headers={"Cache-Control": "public, max-age=604800"})


@app.get("/style.css")
def p_css():
    return page("style.css")


# ---------------------------------------------------------------- 账号
@app.post("/api/auth/register")
def api_register(body: Cred, request: Request, response: Response):
    name = (body.username or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fa5]{3,20}", name):
        raise HTTPException(400, "用户名 3-20 位，支持中英文数字下划线")
    if len(body.password or "") < 6:
        raise HTTPException(400, "密码至少 6 位")
    inv = (body.invite or "").strip().upper()
    c = conn()
    try:
        if c.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone():
            raise HTTPException(400, "用户名已存在")
        # 注册不再要邀请码：所有人首月免费。邀请码只用来记「谁带来的」，
        # 邀请人的 15 天要等这个人真的装上、用起来（首次心跳）才发。
        days, invite, inviter = FIRST_MONTH_DAYS, "", 0
        if inv:
            row = c.execute("SELECT * FROM invites WHERE code=?", (inv,)).fetchone()
            if row:
                if row["used_by"]:
                    raise HTTPException(400, "这个邀请码已经被用过了")
                days = int(row["days"] or FIRST_MONTH_DAYS)
                invite, inviter = inv, int(row["owner"] or 0)
            else:
                who = c.execute("SELECT id FROM users WHERE ref_code=?", (inv,)).fetchone()
                if not who:
                    raise HTTPException(400, "邀请码无效")
                inviter = int(who["id"])
        exp = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")
        cur = c.execute(
            "INSERT INTO users(username,pwd,nickname,email,created_at,expire_at,status,invite_by,invited_by)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (name, hash_password(body.password), name, body.email or "", now(), exp, "active",
             invite, inviter))
        uid = cur.lastrowid
        c.execute("UPDATE users SET ref_code=? WHERE id=?", ("ZC" + secrets.token_hex(3).upper(), uid))
        if invite:
            c.execute("UPDATE invites SET used_by=? WHERE code=?", (uid, invite))
        tok = secrets.token_urlsafe(32)
        c.execute("INSERT INTO sessions(token,uid,ip,ua,created_at,last_seen) VALUES(?,?,?,?,?,?)",
                  (tok, uid, client_ip(request), (request.headers.get("user-agent") or "")[:200], now(), now()))
        log(c, uid, name, "register", 1, client_ip(request), request.headers.get("user-agent") or "")
        c.commit()
        response.set_cookie(COOKIE, tok, max_age=SESSION_DAYS * 86400,
                            httponly=True, samesite="lax")
        return {"ok": True, "uid": uid, "username": name, "days_left": days}
    finally:
        c.close()


@app.post("/api/auth/login")
def api_login(body: Cred, request: Request, response: Response):
    name = (body.username or "").strip()
    c = conn()
    try:
        u = c.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
        if not u or not verify_password(body.password or "", u["pwd"]):
            log(c, u["id"] if u else 0, name, "login", 0, client_ip(request), request.headers.get("user-agent") or "")
            c.commit()
            raise HTTPException(400, "用户名或密码不对")
        if u["status"] != "active":
            raise HTTPException(403, "账号已被停用，联系站长")
        tok = secrets.token_urlsafe(32)
        c.execute("INSERT INTO sessions(token,uid,ip,ua,created_at,last_seen) VALUES(?,?,?,?,?,?)",
                  (tok, u["id"], client_ip(request), (request.headers.get("user-agent") or "")[:200], now(), now()))
        c.execute("UPDATE users SET last_login=? WHERE id=?", (now(), u["id"]))
        log(c, u["id"], name, "login", 1, client_ip(request), request.headers.get("user-agent") or "")
        c.commit()
        response.set_cookie(COOKIE, tok, max_age=SESSION_DAYS * 86400,
                            httponly=True, samesite="lax")
        return {"ok": True, "uid": u["id"], "username": u["username"],
                "is_admin": bool(u["is_admin"]), "days_left": days_left(u)}
    finally:
        c.close()


@app.post("/api/auth/logout")
def api_logout(request: Request, response: Response):
    tok = request.cookies.get(COOKIE) or ""
    c = conn()
    try:
        c.execute("UPDATE sessions SET revoked=1 WHERE token=?", (tok,))
        c.commit()
    finally:
        c.close()
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/auth/me")
def api_me(u=Depends(cur_user)):
    c = conn()
    try:
        n = c.execute("SELECT COUNT(*) n FROM devices WHERE uid=?", (u["id"],)).fetchone()["n"]
        return {"ok": True, "user": {
            "id": u["id"], "username": u["username"], "nickname": u["nickname"],
            "email": u["email"], "created_at": u["created_at"], "last_login": u["last_login"],
            "expire_at": expire_text(u), "permanent": _perm(u), "days_left": days_left(u),
            "status": u["status"], "is_admin": bool(u["is_admin"]), "devices": n}}
    finally:
        c.close()


@app.get("/api/auth/devices")
def api_my_devices(u=Depends(cur_user)):
    c = conn()
    try:
        rows = c.execute("SELECT machine_id,app_version,os,first_seen,last_seen FROM devices"
                         " WHERE uid=? ORDER BY last_seen DESC", (u["id"],)).fetchall()
        return {"ok": True, "items": [dict(r) for r in rows]}
    finally:
        c.close()


@app.post("/api/auth/password")
def api_password(body: Pwd, request: Request, u=Depends(cur_user)):
    if not verify_password(body.old or "", u["pwd"]):
        raise HTTPException(400, "原密码不对")
    if len(body.new or "") < 6:
        raise HTTPException(400, "新密码至少 6 位")
    c = conn()
    try:
        c.execute("UPDATE users SET pwd=? WHERE id=?", (hash_password(body.new), u["id"]))
        log(c, u["id"], u["username"], "password", 1, client_ip(request), request.headers.get("user-agent") or "")
        c.commit()
        return {"ok": True}
    finally:
        c.close()


@app.post("/api/auth/profile")
def api_profile(body: Profile, u=Depends(cur_user)):
    c = conn()
    try:
        if body.nickname is not None:
            c.execute("UPDATE users SET nickname=? WHERE id=?", (body.nickname[:24], u["id"]))
        if body.email is not None:
            c.execute("UPDATE users SET email=? WHERE id=?", (body.email[:64], u["id"]))
        c.commit()
        return {"ok": True}
    finally:
        c.close()


@app.post("/api/auth/redeem")
def api_redeem(body: Redeem, request: Request, u=Depends(cur_user)):
    code = (body.code or "").strip().upper()
    c = conn()
    try:
        row = c.execute("SELECT * FROM codes WHERE code=?", (code,)).fetchone()
        if not row:
            raise HTTPException(400, "卡密无效")
        if row["used_by"]:
            raise HTTPException(400, "卡密已被使用")
        base = u["expire_at"] or ""
        start = datetime.now()
        if base:
            try:
                old = datetime.strptime(base[:10], "%Y-%m-%d")
                if old > start:
                    start = old
            except Exception:
                pass
        exp = (start + timedelta(days=int(row["days"] or 30))).strftime("%Y-%m-%d")
        c.execute("UPDATE users SET expire_at=? WHERE id=?", (exp, u["id"]))
        c.execute("UPDATE codes SET used_by=?, used_at=? WHERE code=?", (u["id"], now(), code))
        log(c, u["id"], u["username"], "redeem", 1, client_ip(request), request.headers.get("user-agent") or "")
        c.commit()
        return {"ok": True, "expire_at": exp}
    finally:
        c.close()


def _maybe_reward(c, user, machine_id, ip):
    """被邀请的人第一次真正用起来（上报设备）时，给邀请人加天数。

    为什么不在注册时就给：注册成本太低，开小号刷 15 天能无限续命。
    防刷按你定的口径——同一台机器只算一次、同一 IP 在对同一个邀请人下只算一次。
    """
    try:
        inviter = int(user["invited_by"] or 0)
        if not inviter or (user["used_at"] or ""):
            return
        uid = int(user["id"])
        dup_m = c.execute("SELECT 1 FROM rewards WHERE machine_id=? AND machine_id<>''",
                          (machine_id or "",)).fetchone()
        dup_ip = c.execute("SELECT 1 FROM rewards WHERE from_uid=? AND ip=? AND ip<>''",
                           (inviter, ip or "")).fetchone()
        if dup_m or dup_ip:
            c.execute("UPDATE users SET used_at=? WHERE id=?", (now(), uid))
            log(c, uid, user["username"],
                "invite_reward_skip:%s" % ("same_machine" if dup_m else "same_ip"))
            return
        new_exp = _extend(c, inviter, INVITE_REWARD_DAYS, reward=True)
        c.execute("INSERT INTO rewards(uid,from_uid,days,machine_id,ip,at) VALUES(?,?,?,?,?,?)",
                  (uid, inviter, INVITE_REWARD_DAYS, machine_id or "", ip or "", now()))
        c.execute("UPDATE users SET used_at=? WHERE id=?", (now(), uid))
        log(c, uid, user["username"], "invite_reward:+%d->uid%d" % (INVITE_REWARD_DAYS, inviter))
        src = c.execute("SELECT username FROM users WHERE id=?", (inviter,)).fetchone()
        print("[center] %s 首次使用，邀请人 %s +%d 天（到期 %s）"
              % (user["username"], src["username"] if src else inviter, INVITE_REWARD_DAYS, new_exp))
    except Exception as e:
        print("[center] 邀请奖励失败:", e)


@app.post("/api/device/heartbeat")
def api_beat(body: Beat, request: Request, u=Depends(cur_user)):
    c = conn()
    try:
        row = c.execute("SELECT id FROM devices WHERE uid=? AND machine_id=?",
                        (u["id"], body.machine_id)).fetchone()
        if row:
            c.execute("UPDATE devices SET last_seen=?, app_version=?, os=? WHERE id=?",
                      (now(), body.app_version or "", body.os or "", row["id"]))
        else:
            c.execute("INSERT INTO devices(uid,machine_id,app_version,os,first_seen,last_seen)"
                      " VALUES(?,?,?,?,?,?)",
                      (u["id"], body.machine_id, body.app_version or "", body.os or "", now(), now()))
        c.commit()
        _maybe_reward(c, u, body.machine_id, client_ip(request))
        c.commit()
        u2 = c.execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
        return {"ok": True, "days_left": days_left(u2), "expire_at": expire_text(u2)}
    finally:
        c.close()


@app.get("/api/license/status")
def api_lic(u=Depends(cur_user)):
    return {"ok": True, "days_left": days_left(u), "expire_at": expire_text(u),
            "permanent": _perm(u), "status": u["status"]}


@app.get("/api/auth/ref")
def api_my_ref(request: Request, u=Depends(cur_user)):
    """我的邀请码 / 邀请链接 / 已经邀到几个、累计拿到多少天。"""
    c = conn()
    try:
        code = ref_code_for(c, u["id"])
        n = c.execute("SELECT COUNT(*) n FROM rewards WHERE from_uid=?", (u["id"],)).fetchone()["n"]
        pend = c.execute("SELECT COUNT(*) n FROM users WHERE invited_by=? AND (used_at IS NULL OR used_at='')",
                         (u["id"],)).fetchone()["n"]
        days = c.execute("SELECT COALESCE(SUM(days),0) d FROM rewards WHERE from_uid=?",
                         (u["id"],)).fetchone()["d"]
        base = str(request.base_url).rstrip("/")
        return {"ok": True, "code": code, "invited": n, "pending": pend,
                "reward_days": int(days or 0),
                "link": "%s/register?ref=%s" % (base, code)}
    finally:
        c.close()


@app.get("/api/ref/{code}")
def api_ref_info(code: str):
    """注册页拿邀请码换个人名，好让新人知道是谁邀请的。"""
    c = conn()
    try:
        who = c.execute("SELECT username,nickname FROM users WHERE ref_code=?",
                        ((code or "").strip().upper(),)).fetchone()
        if not who:
            return {"ok": False}
        return {"ok": True, "name": who["nickname"] or who["username"]}
    finally:
        c.close()


@app.post("/api/admin/user/{uid}/permanent")
def api_admin_permanent(uid: int, body: AdminStatus, a=Depends(admin_user)):
    """永久免费开关：开了就忽略到期日，后台和客户端都显示「永久」。"""
    on = 1 if str(body.status).lower() in ("on", "1", "true", "yes") else 0
    c = conn()
    try:
        u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            raise HTTPException(404, "用户不存在")
        exp = u["expire_at"] or ""
        if on and not exp:
            exp = far()
        c.execute("UPDATE users SET permanent=?, expire_at=? WHERE id=?", (on, exp, uid))
        log(c, a["id"], a["username"], "admin_permanent:%d:%s" % (uid, "on" if on else "off"))
        c.commit()
        return {"ok": True, "permanent": bool(on), "expire_at": expire_text(
            c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())}
    finally:
        c.close()


# ---------------------------------------------------------------- 下载
def sign(rid: int, exp: int) -> str:
    msg = ("%d:%d" % (rid, exp)).encode()
    return hmac.new(secret(), msg, hashlib.sha256).hexdigest()[:32]

def sign_hot(rid: int, exp: int) -> str:
    msg = ("hot:%d:%d" % (rid, exp)).encode()
    return hmac.new(secret(), msg, hashlib.sha256).hexdigest()[:32]


def latest_release(c):
    return c.execute("SELECT * FROM releases ORDER BY id DESC LIMIT 1").fetchone()


def _ver_tuple(v):
    """'1.0.46' -> (1,0,46)。非数字段按 0 处理，保证比较不抛异常。"""
    out = []
    for p in str(v or "").split("."):
        d = re.sub(r"\D", "", p)
        out.append(int(d) if d else 0)
    while len(out) < 3:
        out.append(0)
    return tuple(out)


@app.get("/api/update")
def api_update(ver: str = ""):
    """客户端检查更新：版本号足够新才下发下载地址，否则只回 has_new=False。

    客户端（center_client.check_update）打的就是这个地址；
    之前这里没有路由，404 被吞成 has_new=False，所以从来没提示过更新。
    """
    c = conn()
    try:
        r = latest_release(c)
        if not r:
            return {"ok": True, "has_new": False, "latest": "", "current": ver}
        latest = r["version"] or ""
        has = _ver_tuple(latest) > _ver_tuple(ver)
        exp = int(time.time()) + DL_TTL
        hot_ok = bool(r["hot_path"] and os.path.isfile(r["hot_path"]))
        out = {"ok": True, "has_new": has, "latest": latest, "current": ver,
               "size": r["size"], "sha256": r["sha256"], "notes": r["notes"],
               "hot_available": hot_ok,
               "url": "/dl?rid=%d&exp=%d&sig=%s" % (r["id"], exp, sign(r["id"], exp))}
        if hot_ok:
            out.update({
                "hot_url": "/dlhot?rid=%d&exp=%d&sig=%s" % (r["id"], exp, sign_hot(r["id"], exp)),
                "hot_size": r["hot_size"] or 0,
                "hot_sha256": r["hot_sha256"] or "",
            })
        return out
    finally:
        c.close()


@app.get("/api/releases")
def api_releases():
    c = conn()
    try:
        rows = c.execute("SELECT id,version,filename,size,notes,published_at,count,"
                         "hot_filename,hot_size,hot_sha256 FROM releases"
                         " ORDER BY id DESC LIMIT 30").fetchall()
        return {"ok": True, "items": [dict(r) for r in rows]}
    finally:
        c.close()


@app.get("/api/download/latest")
def api_dl_latest(request: Request):
    c = conn()
    try:
        r = latest_release(c)
        if not r:
            raise HTTPException(404, "还没有发布任何版本")
        exp = int(time.time()) + DL_TTL
        url = "/dl?rid=%d&exp=%d&sig=%s" % (r["id"], exp, sign(r["id"], exp))
        hot_ok = bool(r["hot_path"] and os.path.isfile(r["hot_path"]))
        out = {"ok": True, "version": r["version"], "size": r["size"], "sha256": r["sha256"],
               "notes": r["notes"], "url": url, "expires_in": DL_TTL, "hot_available": hot_ok}
        if hot_ok:
            out.update({
                "hot_url": "/dlhot?rid=%d&exp=%d&sig=%s" % (r["id"], exp, sign_hot(r["id"], exp)),
                "hot_size": r["hot_size"] or 0, "hot_sha256": r["hot_sha256"] or "",
            })
        return out
    finally:
        c.close()


def _serve_release(c, r, request: Request):
    """把某个版本的安装包直接当附件吐出去，并记一次下载。"""
    path = r["path"]
    if not os.path.isfile(path):
        raise HTTPException(404, "安装包文件不在了，联系站长重新发布")
    c.execute("UPDATE releases SET count=count+1 WHERE id=?", (r["id"],))
    c.execute("INSERT INTO download_logs(rid,uid,version,ip,ua,at) VALUES(?,?,?,?,?,?)",
              (r["id"], 0, r["version"], client_ip(request),
               (request.headers.get("user-agent") or "")[:200], now()))
    c.commit()
    return FileResponse(path, filename=r["filename"],
                        media_type="application/octet-stream")


@app.get("/dl")
def dl(rid: int, exp: int, sig: str, request: Request):
    if exp < int(time.time()):
        raise HTTPException(403, "下载链接已过期，回下载页重新点一次")
    if not hmac.compare_digest(sig, sign(rid, exp)):
        raise HTTPException(403, "下载链接无效")
    c = conn()
    try:
        r = c.execute("SELECT * FROM releases WHERE id=?", (rid,)).fetchone()
        if not r:
            raise HTTPException(404, "版本不存在")
        return _serve_release(c, r, request)
    finally:
        c.close()

@app.get("/dlhot")
def dlhot(rid: int, exp: int, sig: str, request: Request):
    """下载某个版本的热更新包（只给客户端更新器用，同样带签名时效）。"""
    if exp < int(time.time()):
        raise HTTPException(403, "下载链接已过期，请重新检查更新")
    if not hmac.compare_digest(sig, sign_hot(rid, exp)):
        raise HTTPException(403, "下载链接无效")
    c = conn()
    try:
        r = c.execute("SELECT * FROM releases WHERE id=?", (rid,)).fetchone()
        if not r or not r["hot_path"]:
            raise HTTPException(404, "这个版本没有热更新包")
        path = r["hot_path"]
        if not os.path.isfile(path):
            raise HTTPException(404, "热更新包文件不在了，请联系站长重新发布")
        return FileResponse(path, filename=r["hot_filename"] or "hot_update.zip",
                            media_type="application/zip")
    finally:
        c.close()


# ---------------------------------------------------------------- 后台
@app.get("/api/admin/overview")
def api_admin_overview(a=Depends(admin_user)):
    c = conn()
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        g = lambda sql, args=(): c.execute(sql, args).fetchone()[0]
        return {"ok": True, "users": g("SELECT COUNT(*) FROM users"),
                "active": g("SELECT COUNT(*) FROM users WHERE status='active'"),
                "new_today": g("SELECT COUNT(*) FROM users WHERE created_at LIKE ?", (today + "%",)),
                "login_today": g("SELECT COUNT(DISTINCT uid) FROM auth_logs WHERE action='login'"
                                 " AND ok=1 AND at LIKE ?", (today + "%",)),
                "downloads": g("SELECT COUNT(*) FROM download_logs"),
                "devices": g("SELECT COUNT(*) FROM devices"),
                "online_7d": g("SELECT COUNT(DISTINCT uid) FROM devices WHERE last_seen >= ?",
                               ((datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d"),))}
    finally:
        c.close()


@app.get("/api/admin/users")
def api_admin_users(q: str = "", page: int = 1, limit: int = 50, a=Depends(admin_user)):
    c = conn()
    try:
        where, args = "", []
        if q.strip():
            where = " WHERE username LIKE ? OR nickname LIKE ?"
            args = ["%" + q.strip() + "%"] * 2
        total = c.execute("SELECT COUNT(*) FROM users" + where, args).fetchone()[0]
        rows = c.execute("SELECT * FROM users" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
                         args + [limit, (page - 1) * limit]).fetchall()
        out = []
        for r in rows:
            d = c.execute("SELECT COUNT(*) n, MAX(last_seen) last FROM devices WHERE uid=?",
                          (r["id"],)).fetchone()
            inv = c.execute("SELECT COUNT(*) n FROM rewards WHERE from_uid=?", (r["id"],)).fetchone()["n"]
            by = ""
            if (r["invited_by"] or 0):
                src = c.execute("SELECT username FROM users WHERE id=?", (r["invited_by"],)).fetchone()
                by = src["username"] if src else ""
            out.append({"id": r["id"], "username": r["username"], "nickname": r["nickname"],
                        "email": r["email"], "created_at": r["created_at"],
                        "last_login": r["last_login"], "expire_at": r["expire_at"],
                        "expire_text": expire_text(r), "permanent": _perm(r),
                        "days_left": days_left(r), "status": r["status"],
                        "is_admin": bool(r["is_admin"]), "devices": d["n"],
                        "invited": inv, "invited_by": by,
                        "reward_days": int(r["reward_days"] or 0),
                        "ref_code": r["ref_code"] or "",
                        "last_seen": d["last"] or ""})
        return {"ok": True, "total": total, "page": page, "items": out}
    finally:
        c.close()


@app.get("/api/admin/user/{uid}")
def api_admin_user(uid: int, a=Depends(admin_user)):
    c = conn()
    try:
        u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            raise HTTPException(404, "用户不存在")
        devs = [dict(x) for x in c.execute("SELECT * FROM devices WHERE uid=? ORDER BY last_seen DESC",
                                           (uid,)).fetchall()]
        logs = [dict(x) for x in c.execute("SELECT * FROM auth_logs WHERE uid=? ORDER BY id DESC LIMIT 50",
                                           (uid,)).fetchall()]
        return {"ok": True, "user": {k: u[k] for k in u.keys() if k != "pwd"},
                "expire_text": expire_text(u), "permanent": _perm(u),
                "days_left": days_left(u), "devices": devs, "logs": logs}
    finally:
        c.close()


@app.post("/api/admin/user/{uid}/status")
def api_admin_status(uid: int, body: AdminStatus, a=Depends(admin_user)):
    if body.status not in ("active", "banned"):
        raise HTTPException(400, "状态只能是 active / banned")
    c = conn()
    try:
        c.execute("UPDATE users SET status=? WHERE id=?", (body.status, uid))
        if body.status == "banned":
            c.execute("UPDATE sessions SET revoked=1 WHERE uid=?", (uid,))
        log(c, a["id"], a["username"], "admin_status:%d:%s" % (uid, body.status))
        c.commit()
        return {"ok": True}
    finally:
        c.close()


@app.post("/api/admin/user/{uid}/days")
def api_admin_days(uid: int, body: AdminDays, a=Depends(admin_user)):
    c = conn()
    try:
        u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            raise HTTPException(404, "用户不存在")
        start = datetime.now()
        if u["expire_at"]:
            try:
                old = datetime.strptime(u["expire_at"][:10], "%Y-%m-%d")
                if old > start:
                    start = old
            except Exception:
                pass
        exp = (start + timedelta(days=int(body.days))).strftime("%Y-%m-%d")
        c.execute("UPDATE users SET expire_at=? WHERE id=?", (exp, uid))
        log(c, a["id"], a["username"], "admin_days:%d:%+d" % (uid, body.days))
        c.commit()
        return {"ok": True, "expire_at": exp}
    finally:
        c.close()


@app.post("/api/admin/user/{uid}/unbind")
def api_admin_unbind(uid: int, a=Depends(admin_user)):
    c = conn()
    try:
        c.execute("DELETE FROM devices WHERE uid=?", (uid,))
        log(c, a["id"], a["username"], "admin_unbind:%d" % uid)
        c.commit()
        return {"ok": True}
    finally:
        c.close()


@app.post("/api/admin/user/{uid}/delete")
def api_admin_delete(uid: int, a=Depends(admin_user)):
    """彻底删掉一个账号（连同它的设备、会话记录）。两条护栏：
    不能删自己；不能把最后一个管理员删光，否则等于把后台锁死。"""
    if uid == a["id"]:
        raise HTTPException(400, "不能删自己当前登录的账号")
    c = conn()
    try:
        u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            raise HTTPException(404, "用户不存在")
        if u["is_admin"]:
            n = c.execute("SELECT COUNT(*) FROM users WHERE is_admin=1").fetchone()[0]
            if n <= 1:
                raise HTTPException(400, "这是最后一个管理员，删了没人能进后台")
        c.execute("DELETE FROM devices WHERE uid=?", (uid,))
        c.execute("DELETE FROM sessions WHERE uid=?", (uid,))
        c.execute("DELETE FROM users WHERE id=?", (uid,))
        log(c, a["id"], a["username"], "admin_delete:%d:%s" % (uid, u["username"]))
        c.commit()
        return {"ok": True, "deleted": u["username"]}
    finally:
        c.close()


@app.get("/api/admin/logs")
def api_admin_logs(limit: int = 100, a=Depends(admin_user)):
    c = conn()
    try:
        rows = c.execute("SELECT * FROM auth_logs ORDER BY id DESC LIMIT ?", (min(limit, 500),)).fetchall()
        return {"ok": True, "items": [dict(r) for r in rows]}
    finally:
        c.close()


@app.get("/api/admin/releases")
def api_admin_releases(a=Depends(admin_user)):
    c = conn()
    try:
        rows = c.execute("SELECT * FROM releases ORDER BY id DESC").fetchall()
        return {"ok": True, "items": [dict(r) for r in rows]}
    finally:
        c.close()


@app.post("/api/admin/release")
def api_admin_release(body: AdminRelease, a=Depends(admin_user)):
    """发布版本：给一个本机路径就地登记，或走 /api/admin/release/upload 上传。"""
    path = (body.path or "").strip()
    if not path.startswith(("\\\\", "/")) and not re.match(r"^[A-Za-z]:[\\/]", path):
        path = os.path.join(RELEASE_DIR, path)
    if not os.path.isfile(path):
        raise HTTPException(400, "找不到安装包文件：%s" % path)
    hot_path = (body.hot_path or "").strip()
    if hot_path:
        if not hot_path.startswith(("\\\\", "/")) and not re.match(r"^[A-Za-z]:[\\/]", hot_path):
            hot_path = os.path.join(RELEASE_DIR, hot_path)
        if not os.path.isfile(hot_path):
            raise HTTPException(400, "找不到热更新包文件：%s" % hot_path)
    return _publish(path, body.version, body.notes or "", a, hot_path)


@app.post("/api/admin/release/upload")
async def api_admin_release_upload(version: str = Form(...), notes: str = Form(""),
                                   file: UploadFile = File(...),
                                   hot_file: Optional[UploadFile] = File(None),
                                   a=Depends(admin_user)):
    name = os.path.basename(file.filename or "setup.exe")
    dst = os.path.join(RELEASE_DIR, name)
    with open(dst, "wb") as f:
        while True:
            chunk = await file.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    hot_dst = ""
    if hot_file and hot_file.filename:
        hname = os.path.basename(hot_file.filename or "hot_update.zip")
        hot_dst = os.path.join(RELEASE_DIR, hname)
        with open(hot_dst, "wb") as f:
            while True:
                chunk = await hot_file.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
    return _publish(dst, version, notes, a, hot_dst)


def _publish(path, version, notes, a, hot_path=""):
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
            size += len(b)
    hh = hashlib.sha256()
    hsize = 0
    if hot_path:
        with open(hot_path, "rb") as f:
            while True:
                b = f.read(1 << 20)
                if not b:
                    break
                hh.update(b)
                hsize += len(b)
    c = conn()
    try:
        c.execute("INSERT INTO releases(version,filename,path,size,sha256,notes,published_at,"
                  "hot_filename,hot_path,hot_size,hot_sha256) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (version, os.path.basename(path), path, size, h.hexdigest(), notes, now(),
                   os.path.basename(hot_path) if hot_path else "", hot_path,
                   hsize, hh.hexdigest() if hot_path else ""))
        log(c, a["id"], a["username"], "admin_release:%s" % version)
        c.commit()
        return {"ok": True, "version": version, "size": size, "sha256": h.hexdigest(),
                "hot_size": hsize, "hot_sha256": hh.hexdigest() if hot_path else ""}
    finally:
        c.close()


@app.post("/api/admin/invite")
def api_admin_invite(body: AdminCode, a=Depends(admin_user)):
    c = conn()
    try:
        out = []
        for _ in range(max(1, min(50, int(body.count or 1)))):
            code = "INV-" + secrets.token_hex(4).upper()
            c.execute("INSERT INTO invites(code,days,created_at) VALUES(?,?,?)",
                      (code, int(body.days or 30), now()))
            out.append(code)
        log(c, a["id"], a["username"], "admin_invite:%d" % len(out))
        c.commit()
        return {"ok": True, "codes": out}
    finally:
        c.close()


@app.post("/api/admin/code")
def api_admin_code(body: AdminCode, a=Depends(admin_user)):
    c = conn()
    try:
        out = []
        for _ in range(max(1, min(200, int(body.count or 1)))):
            code = "ZC-" + secrets.token_hex(6).upper()
            c.execute("INSERT INTO codes(code,days,note,created_at) VALUES(?,?,?,?)",
                      (code, int(body.days or 30), body.note or "", now()))
            out.append(code)
        log(c, a["id"], a["username"], "admin_code:%d" % len(out))
        c.commit()
        return {"ok": True, "codes": out}
    finally:
        c.close()


@app.get("/api/admin/codes")
def api_admin_codes(a=Depends(admin_user)):
    c = conn()
    try:
        rows = c.execute("SELECT c.*, u.username used_name FROM codes c"
                         " LEFT JOIN users u ON u.id=c.used_by ORDER BY c.rowid DESC LIMIT 200").fetchall()
        inv = c.execute("SELECT i.*, u.username used_name FROM invites i"
                        " LEFT JOIN users u ON u.id=i.used_by ORDER BY i.rowid DESC LIMIT 100").fetchall()
        return {"ok": True, "codes": [dict(r) for r in rows], "invites": [dict(r) for r in inv]}
    finally:
        c.close()


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("ZC_PORT", "8890"))
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
