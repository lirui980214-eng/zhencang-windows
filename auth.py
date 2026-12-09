"""多用户账号体系：账号 / 邀请码 / 兑换码 / 会话 / 用量。

独立库：data/auth.db（跟 gallery.db 分开，避免用户数据和素材数据搅在一起）
每个用户的数据目录：data/users/u<id>/（里面再分 library.db 和 素材库/）
"""

import hashlib
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
AUTH_DB = os.path.join(DATA_DIR, "auth.db")
USERS_ROOT = os.path.join(DATA_DIR, "users")

PBKDF2_ROUNDS = 200_000
DEFAULT_QUOTA = 2 * 1024 * 1024 * 1024      # 2 GB
SESSION_DAYS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  username    TEXT UNIQUE NOT NULL,
  pass_hash   TEXT NOT NULL,
  display     TEXT DEFAULT '',
  status      TEXT DEFAULT 'active',
  plan        TEXT DEFAULT 'trial',
  expires_at  TEXT DEFAULT '',
  quota_bytes INTEGER DEFAULT 2147483648,
  is_admin    INTEGER DEFAULT 0,
  created_at  TEXT DEFAULT '',
  last_login  TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS invites(
  code        TEXT PRIMARY KEY,
  days        INTEGER DEFAULT 30,
  quota_bytes INTEGER DEFAULT 2147483648,
  used_by     INTEGER DEFAULT 0,
  used_at     TEXT DEFAULT '',
  note        TEXT DEFAULT '',
  created_at  TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS codes(
  code        TEXT PRIMARY KEY,
  days        INTEGER DEFAULT 30,
  quota_bytes INTEGER DEFAULT 0,
  used_by     INTEGER DEFAULT 0,
  used_at     TEXT DEFAULT '',
  note        TEXT DEFAULT '',
  created_at  TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sessions(
  token      TEXT PRIMARY KEY,
  user_id    INTEGER NOT NULL,
  created_at TEXT DEFAULT '',
  expires_at TEXT DEFAULT '',
  ip         TEXT DEFAULT '',
  ua         TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS usage(
  user_id    INTEGER PRIMARY KEY,
  items      INTEGER DEFAULT 0,
  bytes      INTEGER DEFAULT 0,
  updated_at TEXT DEFAULT ''
);
"""

_local = threading.local()


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def conn():
    c = getattr(_local, "conn", None)
    if c is None:
        os.makedirs(DATA_DIR, exist_ok=True)
        c = sqlite3.connect(AUTH_DB, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        _local.conn = c
    return c


def init():
    c = conn()
    c.executescript(SCHEMA)
    c.commit()
    os.makedirs(USERS_ROOT, exist_ok=True)


# ------------------------------------------------------------------ 密码
def hash_password(pwd: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ROUNDS)
    return f"pbkdf2${PBKDF2_ROUNDS}${salt}${dk.hex()}"


def verify_password(pwd: str, stored: str) -> bool:
    try:
        algo, rounds, salt, hexdk = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), salt.encode("utf-8"), int(rounds))
        return secrets.compare_digest(dk.hex(), hexdk)
    except Exception:
        return False


# ------------------------------------------------------------------ 目录
def user_dir(user_id: int) -> str:
    d = os.path.join(USERS_ROOT, f"u{user_id}")
    os.makedirs(d, exist_ok=True)
    return d


def user_paths(user_id: int) -> dict:
    d = user_dir(user_id)
    lib = os.path.join(d, "素材库")
    os.makedirs(lib, exist_ok=True)
    return {
        "root": d,
        "db": os.path.join(d, "library.db"),
        "lib": lib,
    }


# ------------------------------------------------------------------ 用户
def create_user(username, password, days=30, quota=None, invite_code=None, is_admin=False):
    """返回 (ok, msg, user)。

    邀请码给出时先校验并标记已用；管理员建号可以不填邀请码。
    """
    username = (username or "").strip()
    if not (3 <= len(username) <= 32):
        return False, "账号要 3–32 个字符", None
    if not username.replace("_", "").replace("-", "").isalnum():
        return False, "账号只能用字母、数字、下划线、短横线", None
    if len(password or "") < 8:
        return False, "密码至少 8 位", None
    c = conn()
    if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        return False, "这个账号已经被用了", None

    if invite_code:
        inv = c.execute("SELECT * FROM invites WHERE code=?", (invite_code.strip(),)).fetchone()
        if not inv:
            return False, "邀请码无效", None
        if inv["used_by"]:
            return False, "这个邀请码已经被用过了", None
        days = inv["days"]
        quota = inv["quota_bytes"]

    quota = DEFAULT_QUOTA if quota is None else int(quota)
    created = now_str()
    expires = (datetime.now() + timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M:%S") if days else ""
    cur = c.execute(
        "INSERT INTO users(username, pass_hash, display, plan, expires_at, quota_bytes, is_admin, created_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (username, hash_password(password), username, "trial", expires, quota, 1 if is_admin else 0, created),
    )
    uid = cur.lastrowid
    if invite_code:
        c.execute("UPDATE invites SET used_by=?, used_at=? WHERE code=?", (uid, created, invite_code.strip()))
    c.execute("INSERT OR REPLACE INTO usage(user_id, items, bytes, updated_at) VALUES(?,0,0,?)", (uid, created))
    c.commit()
    user_paths(uid)     # 建好目录
    return True, "开通成功", dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())


def get_user(user_id):
    row = conn().execute("SELECT * FROM users WHERE id=?", (int(user_id),)).fetchone()
    return dict(row) if row else None


def find_user(username):
    row = conn().execute("SELECT * FROM users WHERE username=?", ((username or "").strip(),)).fetchone()
    return dict(row) if row else None


def _test_phase() -> bool:
    """测试阶段（license.TEST_PHASE）不按到期锁人。"""
    try:
        import license as _lic
        return bool(getattr(_lic, "TEST_PHASE", True))
    except Exception:
        return True


def user_state(user):
    """返回 {ok, reason, days_left}，用来判断还能不能用。"""
    if not user:
        return {"ok": False, "reason": "没有这个账号", "days_left": 0}
    if user.get("is_admin"):
        return {"ok": True, "reason": "", "days_left": -1}
    if user.get("status") != "active":
        return {"ok": False, "reason": "账号已被停用", "days_left": 0}
    exp = user.get("expires_at") or ""
    if not exp:
        return {"ok": True, "reason": "", "days_left": -1}
    try:
        left = (datetime.strptime(exp, "%Y-%m-%d %H:%M:%S") - datetime.now()).days
    except Exception:
        left = 0
    if left < 0 and _test_phase():
        return {"ok": True, "reason": "", "days_left": 0}
    if left < 0:
        return {"ok": False, "reason": "已到期，功能已锁定，请联系管理员续费", "days_left": 0}
    return {"ok": True, "reason": "", "days_left": left}


def set_status(user_id, status):
    conn().execute("UPDATE users SET status=? WHERE id=?", (status, int(user_id)))
    conn().commit()


def set_display(user_id, name):
    """改昵称（只改显示名，登录账号不变）。"""
    name = (name or "").strip()[:24]
    conn().execute("UPDATE users SET display=? WHERE id=?", (name, int(user_id)))
    conn().commit()
    return True, name


def extend(user_id, days, quota_bytes=0):
    """续期：从「现在」和「原到期时间」里较晚的那个往后加。"""
    u = get_user(user_id)
    if not u:
        return False, "没有这个账号"
    base = datetime.now()
    if u.get("expires_at"):
        try:
            base = max(base, datetime.strptime(u["expires_at"], "%Y-%m-%d %H:%M:%S"))
        except Exception:
            pass
    new_exp = (base + timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M:%S")
    c = conn()
    if quota_bytes:
        c.execute("UPDATE users SET expires_at=?, quota_bytes=? WHERE id=?", (new_exp, int(quota_bytes), int(user_id)))
    else:
        c.execute("UPDATE users SET expires_at=? WHERE id=?", (new_exp, int(user_id)))
    c.commit()
    return True, new_exp


# ------------------------------------------------------------------ 会话
def login(username, password, ip="", ua=""):
    u = find_user(username)
    if not u or not verify_password(password, u["pass_hash"]):
        return None, "账号或密码不对"
    st = user_state(u)
    if not st["ok"]:
        return None, st["reason"]
    token = secrets.token_urlsafe(32)
    exp = (datetime.now() + timedelta(days=SESSION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    c = conn()
    c.execute(
        "INSERT INTO sessions(token, user_id, created_at, expires_at, ip, ua) VALUES(?,?,?,?,?,?)",
        (token, u["id"], now_str(), exp, ip[:64], (ua or "")[:200]),
    )
    c.execute("UPDATE users SET last_login=? WHERE id=?", (now_str(), u["id"]))
    c.commit()
    return token, ""


def upsert_center_user(username, display="", expires_at="", is_admin=False, quota_bytes=None):
    """云端账号落到本地的映射行。

    账号真实性由中心负责，本地 pass_hash 只写一个不可登录的哨兵值（"!center"），
    目的是保住 uid：素材库目录 data/users/u<uid>、头像、统计都挂在 uid 上。
    返回 (user, created)。
    """
    username = (username or "").strip()
    c = conn()
    row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    quota = DEFAULT_QUOTA if quota_bytes is None else int(quota_bytes)
    if row:
        # 本地原本是管理员的（老站长号），中心那边不是管理员也不能把他降权
        keep_admin = 1 if (is_admin or row["is_admin"]) else 0
        c.execute("UPDATE users SET display=?, expires_at=?, is_admin=?, quota_bytes=?,"
                  " status='active' WHERE id=?",
                  (display or row["display"] or username, expires_at or "",
                   keep_admin, quota, row["id"]))
        c.commit()
        return get_user(row["id"]), False
    created = now_str()
    cur = c.execute(
        "INSERT INTO users(username, pass_hash, display, plan, expires_at, quota_bytes, is_admin, created_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (username, "!center", display or username, "cloud", expires_at or "", quota,
         1 if is_admin else 0, created))
    uid = cur.lastrowid
    c.execute("INSERT OR REPLACE INTO usage(user_id, items, bytes, updated_at) VALUES(?,0,0,?)", (uid, created))
    c.commit()
    user_paths(uid)
    return get_user(uid), True


def set_expire(user_id, expires_at):
    """把中心的到期日同步到本地（只影响本地判断和界面显示）。"""
    conn().execute("UPDATE users SET expires_at=? WHERE id=?", (expires_at or "", int(user_id)))
    conn().commit()


def issue_session(user_id, ip="", ua=""):
    """只建会话、不校验密码——密码已经在中心校验过了。"""
    token = secrets.token_urlsafe(32)
    exp = (datetime.now() + timedelta(days=SESSION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    c = conn()
    c.execute(
        "INSERT INTO sessions(token, user_id, created_at, expires_at, ip, ua) VALUES(?,?,?,?,?,?)",
        (token, int(user_id), now_str(), exp, ip[:64], (ua or "")[:200]),
    )
    c.execute("UPDATE users SET last_login=? WHERE id=?", (now_str(), int(user_id)))
    c.commit()
    return token


def session_user(token):
    if not token:
        return None
    row = conn().execute("SELECT * FROM sessions WHERE token=?", (token,)).fetchone()
    if not row:
        return None
    try:
        if datetime.strptime(row["expires_at"], "%Y-%m-%d %H:%M:%S") < datetime.now():
            conn().execute("DELETE FROM sessions WHERE token=?", (token,))
            conn().commit()
            return None
    except Exception:
        pass
    return get_user(row["user_id"])


def logout(token):
    if token:
        c = conn()
        c.execute("DELETE FROM sessions WHERE token=?", (token,))
        c.commit()


# ------------------------------------------------------------------ 邀请码 / 兑换码
def _new_code(prefix):
    raw = secrets.token_hex(4).upper()          # 8 位，去掉易混字符
    for a, b in (("0", "2"), ("O", "Q"), ("I", "J"), ("1", "3")):
        raw = raw.replace(a, b)
    return f"{prefix}-{raw}"


def create_invite(days=30, quota_bytes=DEFAULT_QUOTA, note="", count=1):
    c = conn()
    out = []
    for _ in range(max(1, int(count))):
        code = _new_code("INV")
        c.execute(
            "INSERT INTO invites(code, days, quota_bytes, note, created_at) VALUES(?,?,?,?,?)",
            (code, int(days), int(quota_bytes), note, now_str()),
        )
        out.append(code)
    c.commit()
    return out


def create_code(days=30, quota_bytes=0, note="", count=1):
    c = conn()
    out = []
    for _ in range(max(1, int(count))):
        code = _new_code("RDM")
        c.execute(
            "INSERT INTO codes(code, days, quota_bytes, note, created_at) VALUES(?,?,?,?,?)",
            (code, int(days), int(quota_bytes), note, now_str()),
        )
        out.append(code)
    c.commit()
    return out


def redeem(user_id, code):
    code = (code or "").strip().upper()
    c = conn()
    row = c.execute("SELECT * FROM codes WHERE code=?", (code,)).fetchone()
    if not row:
        return False, "兑换码无效"
    if row["used_by"]:
        return False, "这个兑换码已经被用过了"
    ok, info = extend(user_id, row["days"], row["quota_bytes"])
    if not ok:
        return False, info
    c.execute("UPDATE codes SET used_by=?, used_at=? WHERE code=?", (int(user_id), now_str(), code))
    c.commit()
    return True, info


# ------------------------------------------------------------------ 管理员
def ensure_admin(username="admin", password=None):
    """没有管理员就建一个；密码没给就随机生成并存到 data/admin_password.txt。"""
    c = conn()
    init()
    row = c.execute("SELECT * FROM users WHERE is_admin=1").fetchone()
    if row:
        return dict(row), ""
    password = password or secrets.token_urlsafe(12)
    create_user(username, password, days=0, quota=10 << 40, is_admin=True)
    try:
        p = os.path.join(DATA_DIR, "admin_password.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"{username}\n{password}\n")
    except Exception:
        pass
    return find_user(username), password


def list_users(limit=200):
    rows = conn().execute(
        "SELECT u.*, s.items, s.bytes FROM users u LEFT JOIN usage s ON s.user_id=u.id"
        " ORDER BY u.id DESC LIMIT ?", (int(limit),)
    ).fetchall()
    return [dict(r) for r in rows]


def list_codes(limit=200, table="invites"):
    t = "invites" if table == "invites" else "codes"
    rows = conn().execute(f"SELECT * FROM {t} ORDER BY created_at DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(r) for r in rows]
