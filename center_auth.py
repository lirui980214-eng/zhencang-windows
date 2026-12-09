r"""客户端 ⇄ 账号中心 的桥。

口径（站长定的）
----------------
1. **账号只存云端**：密码只在中心校验，本地不保存任何密码。
2. 本地 users 表只留「身份映射」：uid / 昵称 / 头像 / 到期日 / 配额，
   为的是把每人的素材库目录、统计、头像继续分开。
3. **断网**：已经登录的会话继续可用，但会标明「离线」；重新登录必须联网。
4. 中心地址三级回退：环境变量 GALLERY_CENTER > 数据目录\center_url.txt > license.CENTER_URL

所有函数都不抛异常，统一返回 {"ok": bool, ...}，让调用方只管判断 ok。
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import license as lic

STATE_NAME = "center_session.json"
URL_NAME = "center_url.txt"
OFFLINE_GRACE_DAYS = 14          # 登录后多久没联网校验就提示必须联网（只提示，不锁功能）
TIMEOUT = 12


# ---------------------------------------------------------------- 地址 / 状态
def home() -> str:
    try:
        return lic.home()
    except Exception:
        return os.path.dirname(os.path.abspath(__file__))


def _read_first(p: str) -> str:
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            for line in f:
                s = line.strip()
                if s and not s.startswith("#"):
                    return s
    except Exception:
        pass
    return ""


def base() -> str:
    """当前用哪个中心地址（不带结尾斜杠）。空字符串 = 还没配。"""
    env = (os.environ.get("GALLERY_CENTER") or "").strip()
    if env:
        return env.rstrip("/")
    for p in (os.path.join(os.path.dirname(os.path.abspath(__file__)), URL_NAME),
              os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", URL_NAME),
              os.path.join(home(), URL_NAME)):
        u = _read_first(p)
        if u:
            return u.rstrip("/")
    return (getattr(lic, "CENTER_URL", "") or "").rstrip("/")


def set_base(url: str) -> str:
    """把地址写到数据目录的 center_url.txt，重启也不用重新打包。"""
    url = (url or "").strip().rstrip("/")
    if url and not url.lower().startswith(("http://", "https://")):
        url = "http://" + url
    try:
        os.makedirs(home(), exist_ok=True)
        with open(os.path.join(home(), URL_NAME), "w", encoding="utf-8") as f:
            f.write(url + "\n")
    except Exception:
        pass
    return url


def _state_path() -> str:
    return os.path.join(home(), STATE_NAME)


def state() -> dict:
    try:
        with open(_state_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_state(d: dict):
    try:
        os.makedirs(home(), exist_ok=True)
        tmp = _state_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _state_path())
    except Exception:
        pass


def token() -> str:
    return str(state().get("token") or "")


def verified_days_ago() -> int:
    ts = state().get("verified_at") or 0
    if not ts:
        return 10 ** 4
    return max(0, int((time.time() - float(ts)) // 86400))


def offline_grace_left() -> int:
    return max(0, OFFLINE_GRACE_DAYS - verified_days_ago())


# ---------------------------------------------------------------- HTTP
_SEEN = {"token": ""}


def _grab_cookie(headers):
    """从响应的 Set-Cookie 里抠出 zc_sess 的值（删 Cookie 的 Max-Age=0 不算）。"""
    try:
        items = headers.get_all("Set-Cookie") or []
    except Exception:
        items = []
    for sc in items:
        for part in str(sc).split(","):
            kv = part.strip().split(";", 1)[0]
            if not kv.startswith("zc_sess="):
                continue
            val = kv.split("=", 1)[1].strip()
            if "max-age=0" in str(sc).lower() or not val:
                continue
            _SEEN["token"] = val


def _persist_token(d: dict) -> dict:
    if _SEEN["token"]:
        d["token"] = _SEEN["token"]
    return d


def _req_one(b: str, path: str, body=None, method="POST") -> dict:
    url = b + path
    data = None
    headers = {"User-Agent": "ZhenCang/%s" % getattr(lic, "APP_VERSION", "0")}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    t = token()
    if t:
        headers["Cookie"] = "zc_sess=" + t
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            # 中心用 Set-Cookie 发 zc_sess，这里必须捞出来存住，
            # 否则「登录成功但没有 token」，后面 me/心跳全变成 401。
            _grab_cookie(r.headers)
            raw = r.read().decode("utf-8", "replace")
            try:
                return json.loads(raw) if raw else {"ok": True}
            except Exception:
                return {"ok": True, "raw": raw[:200]}
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8", "replace")).get("detail")
        except Exception:
            detail = ""
        if e.code == 401:
            return {"ok": False, "error": detail or "登录已失效", "unauth": True}
        return {"ok": False, "error": detail or ("中心返回 %s" % e.code)}
    except Exception as e:
        return {"ok": False, "error": "连不上账号中心（%s）" % str(e)[:60], "unreachable": True}


def _req(path: str, body=None, method="POST") -> dict:
    """先打首选地址（域名），彻底连不上才退回备用地址（IP），正常时零额外开销。"""
    b = base()
    if not b:
        return {"ok": False, "error": "还没有配置账号中心地址", "unreachable": True, "nobase": True}
    tries = [b]
    alt = (getattr(lic, "CENTER_URL_BACKUP", "") or "").rstrip("/")
    if alt and alt != b:
        tries.append(alt)
    r = {}
    for u in tries:
        r = _req_one(u, path, body, method)
        if not r.get("unreachable"):
            return r
    return r


# ---------------------------------------------------------------- 账号动作
def login(username: str, password: str) -> dict:
    r = _req("/api/auth/login", {"username": (username or "").strip(), "password": password or ""})
    if not r.get("ok"):
        return r
    d = state()
    d.update({"base": base(), "username": r.get("username") or username,
              "cloud_uid": r.get("uid") or 0, "verified_at": time.time(),
              "days_left": r.get("days_left"), "is_admin": bool(r.get("is_admin"))})
    _save_state(_persist_token(d))
    return r


def register(username: str, password: str, invite: str = "", email: str = "") -> dict:
    r = _req("/api/auth/register", {"username": (username or "").strip(), "password": password or "",
                                    "invite": (invite or "").strip(), "email": email or ""})
    if not r.get("ok"):
        return r
    d = state()
    d.update({"base": base(), "username": r.get("username") or username,
              "cloud_uid": r.get("uid") or 0, "verified_at": time.time(),
              "days_left": r.get("days_left"), "is_admin": False})
    _save_state(_persist_token(d))
    return r


def me() -> dict:
    return _req("/api/auth/me", method="GET")


def my_ref() -> dict:
    """我的邀请码 / 邀请链接 / 已邀人数与累计奖励天数。"""
    return _req("/api/auth/ref", method="GET")


def logout() -> dict:
    r = _req("/api/auth/logout", {})
    _SEEN["token"] = ""
    d = state()
    d["token"] = ""
    d["verified_at"] = 0
    _save_state(d)
    return r


def password(old: str, new: str) -> dict:
    return _req("/api/auth/password", {"old": old or "", "new": new or ""})


def profile(nickname=None, email=None) -> dict:
    body = {}
    if nickname is not None:
        body["nickname"] = nickname
    if email is not None:
        body["email"] = email
    return _req("/api/auth/profile", body)


def redeem(code: str) -> dict:
    return _req("/api/auth/redeem", {"code": (code or "").strip()})


def devices() -> dict:
    return _req("/api/auth/devices", method="GET")


def heartbeat(machine_id: str = "", app_version: str = "", os_name: str = "") -> dict:
    """上报一次「这台机器还在用」。断网就静默失败，绝不挡人。"""
    if not token():
        return {"ok": False, "error": "not_login"}
    try:
        import platform
        os_name = os_name or ("%s %s" % (platform.system(), platform.release()))
    except Exception:
        pass
    try:
        mid = machine_id or lic.machine_id()
    except Exception:
        mid = ""
    r = _req("/api/device/heartbeat", {"machine_id": mid,
                                       "app_version": app_version or getattr(lic, "APP_VERSION", ""),
                                       "os": os_name})
    if r.get("ok"):
        d = state()
        d["verified_at"] = time.time()
        if r.get("days_left") is not None:
            d["days_left"] = r.get("days_left")
        if r.get("expire_at") is not None:
            d["expire_at"] = r.get("expire_at")
        _save_state(d)
    return r
