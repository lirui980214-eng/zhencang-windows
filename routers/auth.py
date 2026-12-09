"""帧藏路由 · 登录 / 账号 / 管理员

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


COOKIE_SECURE = os.environ.get("GALLERY_SECURE_COOKIE", "0") == "1"


# ---------------------------------------------------------------- 账号接口（多用户）
class _CredIn(BaseModel):
    username: str = ""
    password: str = ""
    invite: str = ""


class _CodeIn(BaseModel):
    code: str = ""


class _PwdIn(BaseModel):
    old: str = ""
    new: str = ""


class _ProfileIn(BaseModel):
    display: str = ""


def _session_resp(payload, token):
    resp = JSONResponse(payload)
    resp.set_cookie(SESSION_COOKIE, token, max_age=authmod.SESSION_DAYS * 86400,
                    httponly=True, samesite="lax", secure=COOKIE_SECURE, path="/")
    return resp


def _init_user_db(user_id):
    """给新用户建好库和目录（第一次登录时库就已经能用了）。"""
    paths = authmod.user_paths(user_id)
    prev = db.current_db_path()
    db.set_db_path(paths["db"])
    try:
        db.init_db()
    finally:
        db.set_db_path(prev if prev != paths["db"] else None)


@router.get("/login")
def page_login():
    return FileResponse(os.path.join(db.WEB_DIR, "login.html"))


@router.get("/account")
def page_account():
    return FileResponse(os.path.join(db.WEB_DIR, "account.html"))


@router.get("/admin")
def page_admin():
    u = cur_user()
    if not u or not u.get("is_admin"):
        raise HTTPException(status_code=403)
    return FileResponse(os.path.join(db.WEB_DIR, "admin.html"))


def _center_sync(cu):
    """把中心返回的用户落到本地映射行；同名复用 uid，素材库目录和统计不丢。"""
    exp = (cu.get("expire_at") or "").strip()
    # 「永久」不是一个能算天数的日期，本地一律存远期日，别把脏值写进库
    if exp == "永久" or int(cu.get("days_left") or 0) >= 9999:
        exp = "2099-12-31 23:59:59"
    elif exp and len(exp) <= 10:
        exp = exp + " 23:59:59"
    user, created = authmod.upsert_center_user(
        cu.get("username") or "",
        display=cu.get("nickname") or cu.get("username") or "",
        expires_at=exp,
        is_admin=bool(cu.get("is_admin")),
    )
    if created:
        _init_user_db(user["id"])
    return user


def _center_err(r):
    """把中心的失败翻成前端看得懂的一句话，并标出是不是"没配地址/连不上"。"""
    return JSONResponse({"error": r.get("error") or "操作失败",
                         "nobase": bool(r.get("nobase")),
                         "unreachable": bool(r.get("unreachable")),
                         "center": center_auth.base()}, status_code=400)


@router.get("/api/auth/center")
def api_auth_center_get():
    b = center_auth.base()
    return {"ok": True, "base": b, "configured": bool(b)}


@router.post("/api/auth/center")
def api_auth_center_set(body: _CodeIn):
    """登录页填一次服务器地址，之后一直用；换服务器不用重新打包。"""
    url = center_auth.set_base(body.code)
    r = center_auth._req("/api/download/latest", method="GET")
    return {"ok": bool(r.get("ok")), "base": url,
            "msg": "已保存" if r.get("ok") else "地址已保存，但连不上这个服务器"}


@router.post("/api/auth/heartbeat")
def api_auth_heartbeat():
    """手动补一次心跳（登录后、启动后都会自动发）。"""
    r = center_auth.heartbeat()
    return {"ok": bool(r.get("ok")), "error": r.get("error") or "",
            "days_left": r.get("days_left")}


@router.get("/api/auth/ref")
def api_auth_my_ref():
    """我的邀请码：给账户页展示「你的邀请链接」用。"""
    try:
        r = center_auth.my_ref()
    except Exception as e:
        return {"ok": False, "error": "连不上账号中心：%s" % e}
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error") or "账号中心没返回邀请码"}
    return r


@router.post("/api/auth/login")
async def api_auth_login(body: _CredIn, request: Request):
    # 密码只在云端校验；本地不存密码，也不做"本地账号"这回事
    r = center_auth.login(body.username, body.password)
    if not r.get("ok"):
        msg = r.get("error") or "登录失败"
        # 老版本（1.0.33 及以前）的账号只存在于本地库，中心里没有它。
        # 这种情况「账号密码都对却登不上」几乎必然发生，得直接告诉他去注册，
        # 而不是甩一句「用户名或密码不对」让人反复试。
        if "密码不对" in msg or "用户名" in msg:
            try:
                c = authmod.conn()
                row = c.execute("SELECT pass_hash FROM users WHERE username=?",
                                ((body.username or "").strip(),)).fetchone()
            except Exception:
                row = None
            if row and str(row["pass_hash"] or "").startswith("pbkdf2"):
                nm = (body.username or "").strip()
                return JSONResponse({
                    "error": "这个账号是 1.0.33 的老本地账号，账号中心里还没有它。"
                             "切到「注册」，用同一个用户名「%s」注册一次，素材库和权限都会接着用。" % nm,
                    "need_register": True, "nobase": False, "unreachable": False,
                    "center": center_auth.base()}, status_code=400)
        return _center_err(r)
    d = center_auth.me()
    cu = (d.get("user") if d.get("ok") else None) or {
        "username": body.username, "is_admin": bool(r.get("is_admin")),
        "days_left": r.get("days_left")}
    user = _center_sync(cu)
    token = authmod.issue_session(user["id"],
                                  ip=(request.client.host if request.client else ""),
                                  ua=request.headers.get("user-agent", ""))
    center_auth.heartbeat()          # 顺手报一次，后台立刻能看到这台机器
    return _session_resp({"ok": True, "username": user["username"],
                          "expires_at": user["expires_at"],
                          "days_left": cu.get("days_left")}, token)


@router.post("/api/auth/register")
async def api_auth_register(body: _CredIn, request: Request):
    """注册也交给中心：账号建在云端，本地只落一行映射。"""
    r = center_auth.register(body.username, body.password, body.invite)
    if not r.get("ok"):
        return _center_err(r)
    d = center_auth.me()
    cu = (d.get("user") if d.get("ok") else None) or {"username": body.username}
    user = _center_sync(cu)
    token = authmod.issue_session(user["id"],
                                  ip=(request.client.host if request.client else ""),
                                  ua=request.headers.get("user-agent", ""))
    center_auth.heartbeat()
    return _session_resp({"ok": True, "username": user["username"],
                          "expires_at": user["expires_at"],
                          "days_left": cu.get("days_left")}, token)


@router.post("/api/auth/logout")
def api_auth_logout(request: Request):
    authmod.logout(request.cookies.get(SESSION_COOKIE) or "")
    try:
        center_auth.logout()          # 中心的会话也一起作废，别留个没人管的 token
    except Exception:
        pass
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@router.get("/api/auth/me")
def api_auth_me():
    u = cur_user()
    if not u:
        return JSONResponse({"error": "not_login"}, status_code=401)
    # 跟中心对一次账：连得上就以中心为准（剩余天数、到期日、设备数），连不上就标「离线」
    cloud = {"offline": True, "verified_days_ago": center_auth.verified_days_ago(),
             "grace_days_left": center_auth.offline_grace_left(), "devices": 0}
    forever = False
    d = center_auth.me()
    if d.get("ok") and isinstance(d.get("user"), dict):
        cu = d["user"]
        exp = (cu.get("expire_at") or "").strip()
        # 后台勾了「永久免费」：中心给的是「永久」，本地库里存一个远期日期，
        # 界面另用 forever 标记显示「永久」，别把「永久 23:59:59」这种脏值写进本地。
        forever = exp == "永久" or int(cu.get("days_left") or 0) >= 9999
        if forever:
            exp = "2099-12-31 23:59:59"
        elif exp and len(exp) <= 10:
            exp += " 23:59:59"
        if (u.get("expires_at") or "") != exp:
            authmod.set_expire(u["id"], exp)
            u = authmod.get_user(u["id"]) or u
        cloud = {"offline": False, "verified_days_ago": 0, "devices": int(cu.get("devices") or 0),
                 "expire_at": cu.get("expire_at") or "", "days_left": cu.get("days_left")}
    else:
        cloud["reason"] = d.get("error") or "连不上账号中心"
    st = authmod.user_state(u)
    if forever:
        st["days_left"], st["ok"] = 9999, True
    used_items, used_bytes = _user_stats(u["id"])
    av_dir = authmod.user_paths(u["id"])["root"]
    has_av = any(os.path.exists(os.path.join(av_dir, "avatar" + e))
                 for e in (".png", ".jpg", ".jpeg", ".webp"))
    kinds = {}
    try:
        for k, n in db.get_conn().execute(
                "SELECT kind, count(*) FROM items GROUP BY kind").fetchall():
            kinds[k or "other"] = n
    except Exception:
        kinds = {}
    return {
        "username": u["username"], "display": u.get("display") or "",
        "nick": u.get("display") or u["username"],
        "plan": u.get("plan") or "",
        "expires_at": ("永久" if forever else (u.get("expires_at") or "")),
        "created_at": u.get("created_at") or "",
        "quota_bytes": int(u.get("quota_bytes") or 0), "used_bytes": used_bytes,
        "items": used_items, "kinds": kinds, "has_avatar": has_av,
        "days_left": st["days_left"], "ok": st["ok"],
        "reason": st["reason"], "is_admin": bool(u.get("is_admin")), "multi": MULTI_USER,
        "cloud": cloud,
    }


@router.post("/api/auth/redeem")
async def api_auth_redeem(body: _CodeIn):
    u = cur_user()
    if not u:
        return JSONResponse({"error": "not_login"}, status_code=401)
    r = center_auth.redeem(body.code)
    if not r.get("ok"):
        return _center_err(r)
    exp = (r.get("expire_at") or "").strip()
    if exp and len(exp) <= 10:
        exp += " 23:59:59"
    if exp:
        authmod.set_expire(u["id"], exp)
    return {"ok": True, "expires_at": exp or (u.get("expires_at") or "")}


@router.post("/api/auth/password")
async def api_auth_password(body: _PwdIn, request: Request):
    """改密码只能在中心改——本地没有密码可改。改完本机的旧会话一并作废。"""
    u = cur_user()
    if not u:
        return JSONResponse({"error": "not_login"}, status_code=401)
    r = center_auth.password(body.old or "", body.new or "")
    if not r.get("ok"):
        return _center_err(r)
    authmod.logout(request.cookies.get(SESSION_COOKIE) or "")
    resp = JSONResponse({"ok": True, "relogin": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@router.post("/api/auth/profile")
async def api_auth_profile(body: _ProfileIn):
    u = cur_user()
    if not u:
        return JSONResponse({"error": "not_login"}, status_code=401)
    ok, name = authmod.set_display(u["id"], body.display)
    try:
        if center_auth.token():
            center_auth.profile(nickname=name)   # 昵称也同步到中心，后台看到的是同一个名字
    except Exception:
        pass
    return {"ok": True, "display": name}


_AVATAR_EXTS = (".png", ".jpg", ".jpeg", ".webp")


def _avatar_path(user_id):
    d = authmod.user_paths(user_id)["root"]
    for e in _AVATAR_EXTS:
        p = os.path.join(d, "avatar" + e)
        if os.path.exists(p):
            return p
    return ""


@router.get("/api/auth/avatar")
def api_auth_avatar_get():
    u = cur_user()
    p = _avatar_path(u["id"]) if u else ""
    if not p:
        return JSONResponse({"error": "no_avatar"}, status_code=404)
    return FileResponse(p, headers={"Cache-Control": "no-cache"})


@router.post("/api/auth/avatar")
async def api_auth_avatar_set(file: UploadFile = File(...)):
    u = cur_user()
    if not u:
        return JSONResponse({"error": "not_login"}, status_code=401)
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in _AVATAR_EXTS:
        return JSONResponse({"error": "只支持 png / jpg / webp"}, status_code=400)
    data = await file.read()
    if not data:
        return JSONResponse({"error": "文件是空的"}, status_code=400)
    if len(data) > 4 * 1024 * 1024:
        return JSONResponse({"error": "头像图片不能超过 4 MB"}, status_code=400)
    root = authmod.user_paths(u["id"])["root"]
    os.makedirs(root, exist_ok=True)
    for e in _AVATAR_EXTS:
        old = os.path.join(root, "avatar" + e)
        if os.path.exists(old):
            try:
                os.remove(old)
            except Exception:
                pass
    with open(os.path.join(root, "avatar" + ext), "wb") as f:
        f.write(data)
    return {"ok": True, "v": int(time.time() * 1000)}


@router.post("/api/auth/avatar/clear")
def api_auth_avatar_clear():
    u = cur_user()
    if not u:
        return JSONResponse({"error": "not_login"}, status_code=401)
    root = authmod.user_paths(u["id"])["root"]
    for e in _AVATAR_EXTS:
        p = os.path.join(root, "avatar" + e)
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass
    return {"ok": True}


@router.get("/api/admin/overview")
def api_admin_overview():
    u = cur_user()
    if not u or not u.get("is_admin"):
        raise HTTPException(status_code=403)
    users = authmod.list_users()
    rows, total_bytes = [], 0
    for x in users:
        n, sz = _user_stats(x["id"])
        row = {k: v for k, v in x.items() if k != "pass_hash"}
        row["items"], row["bytes"] = n, sz
        total_bytes += sz
        rows.append(row)
    return {
        "users": rows,
        "total_bytes": total_bytes,
        "invites": authmod.list_codes(table="invites"),
        "codes": authmod.list_codes(table="codes"),
    }


@router.post("/api/admin/invite")
async def api_admin_invite(days: int = Form(30), quota_mb: int = Form(2048), note: str = Form(""), count: int = Form(1)):
    u = cur_user()
    if not u or not u.get("is_admin"):
        raise HTTPException(status_code=403)
    codes = authmod.create_invite(days=days, quota_bytes=quota_mb * 1024 * 1024, note=note, count=count)
    return {"codes": codes}


@router.post("/api/admin/code")
async def api_admin_code(days: int = Form(30), quota_mb: int = Form(0), note: str = Form(""), count: int = Form(1)):
    u = cur_user()
    if not u or not u.get("is_admin"):
        raise HTTPException(status_code=403)
    codes = authmod.create_code(days=days, quota_bytes=quota_mb * 1024 * 1024, note=note, count=count)
    return {"codes": codes}


@router.post("/api/admin/user/{uid}/status")
def api_admin_user_status(uid: int, status: str = Form("active")):
    u = cur_user()
    if not u or not u.get("is_admin"):
        raise HTTPException(status_code=403)
    authmod.set_status(uid, "active" if status == "active" else "disabled")
    return {"ok": True}
