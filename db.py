"""视觉参考图鉴 · 数据层

三条设计原则：
1. 原图不复制、不搬动：库里只存绝对路径索引，缩略图单独缓存，避免二次占盘；
2. 元数据就是普通 SQLite：网页、命令行、AI 三方读写同一份，谁都能直接打开；
3. tags 存 JSON 数组、分类字段拆维度：便于按 用途/项目/角色/横向属性 分别检索。
"""
import contextvars
import json
import os
import re
import sqlite3
import sys
import threading
from datetime import datetime

def _app_dir():
    """程序自身所在目录（打包成 exe 后是解包出来的临时目录，里面带 web/）。"""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _data_root():
    """用户数据根：源码运行 = 代码目录（保持原行为）；exe 运行 = exe 同级 data_home。

    也能用环境变量 GALLERY_HOME 强制指定（做便携版 / 多份库时有用）。
    优先放在 exe 同级，客户能看见、能整个文件夹拷走备份；无写权限时退到 LOCALAPPDATA。
    """
    h = os.environ.get("GALLERY_HOME")
    if h:
        return h
    if getattr(sys, "frozen", False):
        d = os.path.join(os.path.dirname(sys.executable), "data_home")
        try:
            os.makedirs(d, exist_ok=True)
            probe = os.path.join(d, ".w")
            with open(probe, "w") as f:
                f.write("1")
            os.remove(probe)
            return d
        except Exception:
            base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            d2 = os.path.join(base, "ZhenCang", "data_home")
            os.makedirs(d2, exist_ok=True)
            return d2
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = _app_dir()
BASE_DIR = _data_root()
DB_PATH = os.path.join(BASE_DIR, "gallery.db")
# 多用户：每个请求把「当前用户库」塞进 contextvar，get_conn 按它开库。
# Starlette 把同步 endpoint 丢进线程池时会复制当前 context，所以这里用 contextvar
# 而不是 threading.local，中间件里 set 的值能传到 endpoint。
_CURRENT_DB = contextvars.ContextVar("current_db_path", default=None)


def set_db_path(path):
    """切换当前请求使用的库文件；传 None 回到默认的单用户库。"""
    _CURRENT_DB.set(path)


def current_db_path():
    return _CURRENT_DB.get() or DB_PATH
THUMB_DIR = os.path.join(BASE_DIR, "thumbnails")
IMAGES_DIR = os.path.join(BASE_DIR, "images")
DATA_DIR = os.path.join(BASE_DIR, "data")
WEB_DIR = os.path.join(APP_DIR, "web")

for _d in (THUMB_DIR, IMAGES_DIR, DATA_DIR):
    os.makedirs(_d, exist_ok=True)

# 可写字段白名单（网页/CLI 只能改这些）
EDITABLE = (
    "kind", "type", "project", "subject", "tags", "prompt", "negative",
    "model", "params", "source", "note", "favorite",
    "account_name", "account", "password",
    "song_title", "song_artist", "refs", "ref_prompts",
)

# 条目类型：图片 / 视频 / 音频 / 网页链接 / skill 技能包
KINDS = ("image", "video", "audio", "link", "skill")

# 每种类型的「用途」预设：只显示跟自己相关的，避免图片下面混进"教程视频/音乐"这类
PRESET_TYPES_BY_KIND = {
    "image": ["角色", "场景", "道具", "风格参考", "分镜"],
    "video": ["分镜", "打戏", "参考", "教程视频"],
    "audio": ["音乐", "音效", "配乐", "人声"],
    "link": [],        # 链接不设预设用途：chips 只留用户自建
    "skill": [],
    "doc": [],         # 文档不设预设用途：只显示用户自己新建的，用途不跨页签共用
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT DEFAULT 'image',     -- image / video / audio / link / skill
    uuid        TEXT,                     -- 内容哈希：同内容多路径共用一张缩略图
    path        TEXT UNIQUE NOT NULL,
    dir         TEXT NOT NULL DEFAULT '',
    filename    TEXT NOT NULL DEFAULT '',
    ext         TEXT NOT NULL DEFAULT '',
    size        INTEGER DEFAULT 0,
    mtime       REAL DEFAULT 0,
    width       INTEGER DEFAULT 0,
    height      INTEGER DEFAULT 0,
    duration    REAL DEFAULT 0,           -- 视频/音频时长（秒）
    sha1        TEXT DEFAULT '',
    type        TEXT DEFAULT '',
    project     TEXT DEFAULT '',
    subject     TEXT DEFAULT '',
    tags        TEXT DEFAULT '[]',
    prompt      TEXT DEFAULT '',
    negative    TEXT DEFAULT '',
    model       TEXT DEFAULT '',
    params      TEXT DEFAULT '',
    source      TEXT DEFAULT '',
    note        TEXT DEFAULT '',
    account_name TEXT DEFAULT '',          -- 账号名称：给这份账号起的名字，便于辨认
    account     TEXT DEFAULT '',           -- 链接条目的登录账号
    order_index REAL DEFAULT 0,            -- 手动排序位置（越小越靠前）
    password    TEXT DEFAULT '',           -- 链接条目的登录密码（明文，仅本机）
    song_title  TEXT DEFAULT '',           -- 音乐条目的歌曲名称（没填就用文件名推断）
    song_artist TEXT DEFAULT '',           -- 音乐条目的演唱歌手
    refs        TEXT DEFAULT '[]',         -- 参考图（图片路径的 JSON 数组），视频条目带几张参考用
    ref_prompts TEXT DEFAULT '[]',         -- 每张参考图各自的提示词，跟 refs 同序，空串表示没写
    favorite    INTEGER DEFAULT 0,
    created_at  TEXT DEFAULT '',
    updated_at  TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_items_type ON items(type);
CREATE INDEX IF NOT EXISTS idx_items_uuid ON items(uuid);
CREATE INDEX IF NOT EXISTS idx_items_project ON items(project);
CREATE INDEX IF NOT EXISTS idx_items_dir ON items(dir);
CREATE INDEX IF NOT EXISTS idx_items_fav ON items(favorite);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS playlists (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL DEFAULT '',
    created_at  TEXT DEFAULT '',
    updated_at  TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS playlist_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_id INTEGER NOT NULL,
    item_id     INTEGER NOT NULL,
    order_index REAL DEFAULT 0,
    added_at    TEXT DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pl_item ON playlist_items(playlist_id, item_id);
CREATE INDEX IF NOT EXISTS idx_pl_plid ON playlist_items(playlist_id);
CREATE TABLE IF NOT EXISTS playlist_online (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_id INTEGER NOT NULL,
    song_key    TEXT NOT NULL,
    payload     TEXT NOT NULL,
    order_index REAL DEFAULT 0,
    added_at    TEXT DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pl_online ON playlist_online(playlist_id, song_key);
CREATE TABLE IF NOT EXISTS doc_text (
    item_id     INTEGER PRIMARY KEY,
    text        TEXT DEFAULT '',
    updated_at  TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_doc_text_item ON doc_text(item_id);
"""

_local = threading.local()
_CONN_CACHE_MAX = 8          # 每个线程最多同时留着 8 个库的连接，超了关最旧的


def get_conn():
    """线程内按「当前库路径」复用连接（扫描线程与请求线程互不干扰）。"""
    path = current_db_path()
    cache = getattr(_local, "conns", None)
    if cache is None:
        cache = {}
        _local.conns = cache
    conn = cache.get(path)
    if conn is None:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        if len(cache) >= _CONN_CACHE_MAX:
            old_path, old_conn = next(iter(cache.items()))
            try:
                old_conn.close()
            except Exception:
                pass
            cache.pop(old_path, None)
        cache[path] = conn
    return conn


def init_db():
    conn = get_conn()
    conn.executescript(SCHEMA)
    # 旧库平滑加列（kind / duration），不重建、不丢数据
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
    if "kind" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN kind TEXT DEFAULT 'image'")
    if "duration" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN duration REAL DEFAULT 0")
    if "account_name" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN account_name TEXT DEFAULT ''")
    if "order_index" not in cols:
        # 首次加列：按 id 铺一个初始手动态，保证顺序稳定
        conn.execute("ALTER TABLE items ADD COLUMN order_index REAL DEFAULT 0")
        conn.execute("UPDATE items SET order_index = id")
    if "account" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN account TEXT DEFAULT ''")
    if "password" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN password TEXT DEFAULT ''")
    if "song_title" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN song_title TEXT DEFAULT ''")
    if "song_artist" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN song_artist TEXT DEFAULT ''")
    if "refs" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN refs TEXT DEFAULT '[]'")
    if "ref_prompts" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN ref_prompts TEXT DEFAULT '[]'")
    conn.execute("UPDATE items SET kind = 'image' WHERE kind IS NULL OR kind = ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_items_kind ON items(kind)")
    conn.commit()


def has_schema():
    """当前库有没有建过 items 表（空文件/新文件都算没建）。"""
    try:
        return bool(get_conn().execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'").fetchone())
    except Exception:
        return False


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def re_match_url(s):
    """判断某个 path 其实是 URL（链接条目），不做本地路径规范化。"""
    return bool(s) and str(s).strip().lower().startswith(
        ("http://", "https://", "file://", "link://"))


# ---------------------------------------------------------------- 工具函数
def norm_tags(value):
    """把 'a,b' / ['a','b'] / 'a，b' 统一成 ['a','b']。"""
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.replace("，", ",").replace("、", ",")
        parts = raw.split(",")
    elif isinstance(value, (list, tuple, set)):
        parts = list(value)
    else:
        return []
    out = []
    for p in parts:
        p = str(p).strip()
        if p and p not in out:
            out.append(p)
    return out


def row_to_dict(row, with_meta=True):
    if row is None:
        return None
    d = dict(row)
    try:
        d["tags"] = json.loads(d.get("tags") or "[]")
    except Exception:
        d["tags"] = norm_tags(d.get("tags"))
    try:
        d["refs"] = json.loads(d.get("refs") or "[]")
    except Exception:
        d["refs"] = norm_tags(d.get("refs"))
    try:
        d["ref_prompts"] = json.loads(d.get("ref_prompts") or "[]")
    except Exception:
        d["ref_prompts"] = []
    if not isinstance(d["ref_prompts"], list):
        d["ref_prompts"] = []
    if not with_meta:
        d.pop("sha1", None)
        d.pop("params", None)
    return d


# ---------------------------------------------------------------- 写入
def upsert_item(path, is_new_hook=None, **fields):
    """按路径 upsert。返回 (id, is_new)。

    注意：链接类条目传的是 URL，不能做 abspath 转换，否则会被拼成 E:\\视觉参考资产库\\https:\\…
    """
    conn = get_conn()
    if isinstance(path, str) and re_match_url(path):
        path = path.strip()
    else:
        path = os.path.abspath(path)
    row = conn.execute("SELECT id FROM items WHERE path = ?", (path,)).fetchone()
    data = {}
    for k, v in fields.items():
        if k in EDITABLE:
            if k in ("tags", "refs"):
                data[k] = json.dumps(norm_tags(v), ensure_ascii=False)
            elif k == "ref_prompts":
                data[k] = json.dumps([str(x or "") for x in (v or [])], ensure_ascii=False)
            else:
                data[k] = v
        elif k in ("uuid", "sha1", "size", "mtime", "width", "height",
                   "duration", "filename", "ext", "dir"):
            data[k] = v
    ts = now_str()
    if row:
        item_id = row["id"]
        if data:
            data["updated_at"] = ts
            sets = ", ".join(f"{k} = ?" for k in data)
            conn.execute(f"UPDATE items SET {sets} WHERE id = ?", (*data.values(), item_id))
        conn.commit()
        return item_id, False

    base = {
        "kind": data.get("kind") or "image",
        "uuid": data.get("uuid") or "",
        "path": path,
        "dir": data.get("dir") or os.path.dirname(path),
        "filename": data.get("filename") or os.path.basename(path),
        "ext": data.get("ext") or os.path.splitext(path)[1].lower().lstrip("."),
        "size": int(data.get("size") or 0),
        "mtime": float(data.get("mtime") or 0),
        "width": int(data.get("width") or 0),
        "height": int(data.get("height") or 0),
        "duration": float(data.get("duration") or 0),
        "sha1": data.get("sha1") or "",
        "created_at": ts,
        "updated_at": ts,
    }
    for k in EDITABLE:
        if k in data:
            base[k] = data[k]
        elif k == "tags":
            base["tags"] = "[]"
        elif k in ("refs", "ref_prompts"):
            base[k] = "[]"
        elif k == "favorite":
            base["favorite"] = 0
        else:
            base[k] = ""
    cols = ", ".join(base.keys())
    marks = ", ".join("?" for _ in base)
    cur = conn.execute(f"INSERT INTO items ({cols}) VALUES ({marks})", tuple(base.values()))
    conn.commit()
    item_id = cur.lastrowid
    if is_new_hook:
        is_new_hook(item_id)
    return item_id, True


def update_item(item_id, **fields):
    conn = get_conn()
    data = {}
    for k, v in fields.items():
        if k not in EDITABLE:
            continue
        if v is None:
            continue
        if k in ("tags", "refs"):
            data[k] = json.dumps(norm_tags(v), ensure_ascii=False)
        elif k == "ref_prompts":
            data[k] = json.dumps([str(x or "") for x in (v or [])], ensure_ascii=False)
        else:
            data[k] = v
    if not data:
        return False
    data["updated_at"] = now_str()
    sets = ", ".join(f"{k} = ?" for k in data)
    conn.execute(f"UPDATE items SET {sets} WHERE id = ?", (*data.values(), item_id))
    conn.commit()
    return True


def touch_item(item_id, filename=None):
    """在线改正文后刷新时间戳；可选顺带改显示名（skill 的 SKILL.md name 变了）。"""
    conn = get_conn()
    ts = now_str()
    if filename:
        conn.execute("UPDATE items SET filename = ?, updated_at = ? WHERE id = ?",
                     (filename, ts, item_id))
    else:
        conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ts, item_id))
    conn.commit()
    return True


def _rewrite_skill_name(md_path, new_name):
    """把 SKILL.md 顶部 frontmatter 里 name 的值换成新名（沿用原来的引号风格）。

    卡片上显示的 skill 名字来自 SKILL.md 的 name 字段，所以只改目录名是看不出来的。
    返回 True 表示真的写进去了。
    """
    try:
        with open(md_path, "r", encoding="utf-8") as f:
            txt = f.read()
    except OSError:
        return False
    m = re.match(r"(?s)(\ufeff?---[ \t]*\r?\n)(.*?)(\r?\n---)", txt)
    if not m:
        return False
    fm = m.group(2)
    mm = re.search(r"^name:\s*(\"[^\"]*\"|'[^']*'|.*)$", fm, re.M)
    if not mm:
        return False
    old_val = mm.group(1).strip()
    q = ''
    if len(old_val) >= 2 and old_val[0] == '"' and old_val[-1] == '"':
        q = '"'
    elif len(old_val) >= 2 and old_val[0] == "'" and old_val[-1] == "'":
        q = "'"
    val = f"{q}{new_name}{q}" if q else new_name
    fm2 = fm[:mm.start(1)] + val + fm[mm.end(1):]
    txt2 = txt[:m.start(2)] + fm2 + txt[m.end(2):]
    if txt2 == txt:
        return False
    try:
        with open(md_path, "w", encoding="utf-8", newline="") as f:
            f.write(txt2)
    except OSError:
        return False
    return True


def rename_item(item_id, new_stem):
    """给条目改名字：磁盘上的原文件跟着一起改，扩展名不动。

    - 普通文件（图片/视频/音频/文档）：同目录内改名，path / dir / filename 一起更新，uuid 保持不动（缩略图缓存不失效）
    - skill：path 是 <目录>/SKILL.md，改的是目录名，SKILL.md 本身不动（扫描器靠它认条目）
    - 链接：path 是网址，只改显示标题

    返回 {"ok": True, "path": 新路径, "how": "file|dir|title"}，出错抛 ValueError。
    """
    conn = get_conn()
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if not row:
        raise ValueError("没有这条")
    path = row["path"] or ""
    kind = row["kind"] or "image"
    name = (new_stem or "").strip()
    if not name:
        raise ValueError("名字不能为空")
    if name in (".", ".."):
        raise ValueError("这个名字不行")
    if re_match_url(path) or kind == "link":
        conn.execute("UPDATE items SET filename = ?, updated_at = ? WHERE id = ?",
                     (name, now_str(), item_id))
        conn.commit()
        return {"ok": True, "path": path, "how": "title"}

    base = os.path.basename(path)
    ext = os.path.splitext(base)[1]
    d = os.path.dirname(path)

    if re.search(r'[\\/:*?"<>|]', name):
        raise ValueError('名字里不能出现 \\ / : * ? " < > | 这些字符')

    # skill：目录名 + SKILL.md 里的 name 字段一起改（显示名来自 SKILL.md，单改目录看不出来）
    if kind == "skill" and base.lower() == "skill.md":
        parent = os.path.dirname(d)
        newdir = os.path.join(parent, name)
        same_dir = os.path.abspath(newdir) == os.path.abspath(d)
        if not same_dir:
            if os.path.exists(newdir):
                raise ValueError("已经有一个同名目录了")
            if not os.path.exists(d):
                raise ValueError("磁盘上的原目录找不到了，没法改名")
            os.rename(d, newdir)
        else:
            newdir = d
        newpath = os.path.join(newdir, base)
        _rewrite_skill_name(newpath, name)
        conn.execute(
            "UPDATE items SET path=?, dir=?, filename=?, updated_at=? WHERE id=?",
            (newpath, newdir, name, now_str(), item_id))
        conn.commit()
        return {"ok": True, "path": newpath, "how": ("dir" if not same_dir else "name")}

    if name.lower().endswith(ext.lower()) and ext:
        name = name[: -len(ext)]
    newpath = os.path.join(d, name + ext)
    if os.path.abspath(newpath) == os.path.abspath(path):
        return {"ok": True, "path": path, "how": "file"}
    if os.path.exists(newpath):
        raise ValueError("这个目录里已经有同名文件了")
    if not os.path.exists(path):
        raise ValueError("磁盘上的原文件找不到了，没法改名")
    os.rename(path, newpath)
    conn.execute(
        "UPDATE items SET path=?, dir=?, filename=?, updated_at=? WHERE id=?",
        (newpath, d, name + ext, now_str(), item_id))
    conn.commit()
    return {"ok": True, "path": newpath, "how": "file"}


def get_item(item_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    return row_to_dict(row)


def get_item_by_path(path):
    """按绝对路径查一条；skill 重新导入时用它判断该不该覆盖用户改过的字段。"""
    conn = get_conn()
    row = conn.execute("SELECT * FROM items WHERE path = ?",
                       (os.path.abspath(path),)).fetchone()
    return row_to_dict(row)


def delete_items(project=None, type=None, dir_prefix=None, path_like=None):
    """按条件批量删索引（不删原图）。返回删除条数。"""
    where, args = [], []
    if project:
        where.append("project = ?"); args.append(project)
    if type:
        where.append("type = ?"); args.append(type)
    if dir_prefix:
        where.append("path LIKE ?"); args.append(dir_prefix.rstrip("\\") + "\\%")
    if path_like:
        where.append("path LIKE ?"); args.append(path_like)
    if not where:
        return 0
    conn = get_conn()
    cur = conn.execute("DELETE FROM items WHERE " + " AND ".join(where), args)
    conn.commit()
    return cur.rowcount


def ensure_order():
    """第一次用「手动排序」前，先按默认顺序（最新入库在前）给全库编号。

    否则全库的 order_index 都是 0，两条 0 之间取不出中间值，拖动记不住位置；
    编号之后「手动排序」的初始顺序就等于「最新入库」，不会突然变成一堆乱序。
    """
    conn = get_conn()
    n = conn.execute("SELECT COUNT(*) AS c FROM items").fetchone()["c"]
    zeros = conn.execute("SELECT COUNT(*) AS c FROM items WHERE order_index = 0").fetchone()["c"]
    if not n or zeros < n:      # 已经排过序了，不动
        return {"ok": True, "skipped": True, "n": n}
    rows = conn.execute("SELECT id FROM items ORDER BY created_at DESC, id DESC").fetchall()
    conn.executemany("UPDATE items SET order_index = ? WHERE id = ?",
                     [(float(i + 1), r["id"]) for i, r in enumerate(rows)])
    conn.commit()
    return {"ok": True, "n": n, "numbered": len(rows)}


def apply_order(ids):
    """把前端当前看到的这一批条目按它给的顺序落进全局 manual 序列，再整体规范化。

    为什么要整体重排：库里绝大多数条目的 order_index 都是 0，两条 0 之间取中点还是 0，
    单条更新根本记不住位置。这里先取出全局 manual 序列，把「这批 id 占的槽位」按新顺序
    重新填一遍，最后给全库重新编号，拖动一次就真的存住了。
    """
    conn = get_conn()
    given = [int(i) for i in (ids or [])]
    if not given:
        return {"ok": False, "error": "没有要排序的条目"}
    seq = [r["id"] for r in conn.execute(
        "SELECT id FROM items ORDER BY order_index ASC, id ASC").fetchall()]
    gset = set(given)
    slots = [i for i in seq if i in gset]
    # 用新顺序填回这些槽位；多出来的（新入库还没排过）忽略
    fill = [i for i in given if i in set(slots)]
    if len(fill) != len(slots):
        fill = fill + [i for i in slots if i not in set(fill)]
    newseq = []
    pos = 0
    for i in seq:
        if i in gset:
            newseq.append(fill[pos])
            pos += 1
        else:
            newseq.append(i)
    conn.executemany("UPDATE items SET order_index = ? WHERE id = ?",
                     [(float(n + 1), i) for n, i in enumerate(newseq)])
    conn.commit()
    return {"ok": True, "count": len(newseq), "placed": len(slots)}


def reorder_item(item_id, prev_id=None, next_id=None):
    """把某条挪到 prev 之后、next 之前：只改这一条的 order_index（中点法），不动其他条目。"""
    conn = get_conn()

    def _o(i):
        if not i:
            return None
        row = conn.execute("SELECT order_index FROM items WHERE id = ?",
                           (int(i),)).fetchone()
        return None if not row else float(row["order_index"] or 0)

    p, n = _o(prev_id), _o(next_id)
    if p is not None and n is not None:
        val = (p + n) / 2.0
    elif p is not None:
        val = p + 1.0
    elif n is not None:
        val = n - 1.0
    else:
        val = 0.0
    conn.execute("UPDATE items SET order_index = ? WHERE id = ?", (val, int(item_id)))
    conn.commit()
    return {"id": int(item_id), "order_index": val}


def relocate_item(item_id, new_path, size=None, mtime=None, uuid=None):
    """文件被搬走以后，原地更新这条记录的路径信息，保留 id / 标签 / 收藏 / 用途。"""
    conn = get_conn()
    p = os.path.abspath(new_path)
    sets = {
        "path": p,
        "dir": os.path.dirname(p),
        "filename": os.path.basename(p),
        "ext": os.path.splitext(p)[1].lower().lstrip("."),
    }
    if size is not None:
        sets["size"] = int(size)
    if mtime is not None:
        sets["mtime"] = float(mtime)
    if uuid is not None:
        sets["uuid"] = uuid
    sets["updated_at"] = now_str()
    sql = "UPDATE items SET " + ", ".join(f"{k} = ?" for k in sets) + " WHERE id = ?"
    conn.execute(sql, (*sets.values(), int(item_id)))
    conn.commit()
    return dict(sets)


def delete_item(item_id, remove_thumb=True):
    """只删索引（可选清缩略图缓存），绝不碰原图。"""
    conn = get_conn()
    row = conn.execute("SELECT uuid FROM items WHERE id = ?", (item_id,)).fetchone()
    if not row:
        return False
    conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    conn.commit()
    uid = row["uuid"] or ""
    if remove_thumb and uid:
        for p in (os.path.join(THUMB_DIR, uid + ".webp"),
                  os.path.join(THUMB_DIR, uid + ".fail")):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
    return True


# ---------------------------------------------------------------- 查询
def set_doc_text(item_id, text):
    """把文档正文存起来（全文搜索用）。裁到 12 万字，够搜了，别把库撑大。"""
    conn = get_conn()
    txt = (text or "")[:120000]
    conn.execute(
        "INSERT INTO doc_text(item_id, text, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(item_id) DO UPDATE SET text=excluded.text, updated_at=excluded.updated_at",
        (int(item_id), txt, now_str()))
    conn.commit()
    return len(txt)


def _snippet(text, q, width=46):
    """命中片段：关键词前后各截一段，看着像搜索预览而不是一坨正文。"""
    t = (text or "")
    i = t.lower().find((q or "").lower())
    if i < 0:
        return re.sub(r"\s+", " ", t[:width * 2]).strip()
    a = max(0, i - width)
    b = min(len(t), i + len(q or "") + width)
    s = re.sub(r"\s+", " ", t[a:b]).strip()
    return ("…" if a > 0 else "") + s + ("…" if b < len(t) else "")


def doc_snippets(item_ids, q):
    """一批 doc 条目的命中片段，返回 {item_id: 片段}。"""
    ids = [int(x) for x in (item_ids or []) if x]
    if not ids or not q:
        return {}
    conn = get_conn()
    out = {}
    for start in range(0, len(ids), 200):
        chunk = ids[start:start + 200]
        ph = ",".join("?" * len(chunk))
        for r in conn.execute("SELECT item_id, text FROM doc_text WHERE item_id IN (%s)" % ph,
                             chunk).fetchall():
            out[r["item_id"]] = _snippet(r["text"], q)
    return out


def docs_without_text(limit=500):
    """还没抽正文的文档条目（回填用）。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT i.id, i.path FROM items i LEFT JOIN doc_text d ON d.item_id = i.id "
        "WHERE i.kind = 'doc' AND (d.item_id IS NULL OR d.text = '') LIMIT ?",
        (int(limit),)).fetchall()
    return [dict(r) for r in rows]


def query_items(q="", kind="", type="", project="", tag="", subject="", fav=None,
                has_prompt=None, sort="new", limit=60, offset=0):
    conn = get_conn()
    where = []
    args = []
    if q:
        like = f"%{q}%"
        where.append("(filename LIKE ? OR path LIKE ? OR prompt LIKE ? OR note LIKE ? "
                     "OR tags LIKE ? OR subject LIKE ? OR project LIKE ? OR model LIKE ? "
                     "OR song_title LIKE ? OR song_artist LIKE ? "
                     "OR id IN (SELECT item_id FROM doc_text WHERE text LIKE ?))")
        args += [like] * 11
    if kind:
        where.append("kind = ?")
        args.append(kind)
    if type:
        where.append("type = ?")
        args.append(type)
    if project:
        where.append("project = ?")
        args.append(project)
    if tag:
        where.append("tags LIKE ?")
        args.append(f'%"{tag}"%')
    if subject:
        where.append("subject LIKE ?")
        args.append(f"%{subject}%")
    if fav is not None:
        where.append("favorite = ?")
        args.append(1 if fav else 0)
    if has_prompt is not None:
        where.append("prompt != ''" if has_prompt else "prompt = ''")

    sql = "SELECT * FROM items"
    if where:
        sql += " WHERE " + " AND ".join(where)
    order = {
        "new": "created_at DESC, id DESC",
        "old": "created_at ASC, id ASC",
        "name": "filename ASC",
        "fav": "favorite DESC, id DESC",
        "manual": "order_index ASC, id ASC",
    }.get(sort, "created_at DESC, id DESC")
    sql += f" ORDER BY {order} LIMIT ? OFFSET ?"
    args += [int(limit), int(offset)]
    rows = conn.execute(sql, args).fetchall()
    return [row_to_dict(r) for r in rows]


def count_items(**kw):
    conn = get_conn()
    return conn.execute("SELECT COUNT(*) c FROM items").fetchone()["c"]


def facets():
    conn = get_conn()
    out = {"total": 0, "types": [], "projects": [], "tags": [], "kinds": [],
           "with_prompt": 0}
    out["total"] = conn.execute("SELECT COUNT(*) c FROM items").fetchone()["c"]
    out["with_prompt"] = conn.execute(
        "SELECT COUNT(*) c FROM items WHERE prompt != ''").fetchone()["c"]
    for row in conn.execute(
            "SELECT kind, COUNT(*) c FROM items GROUP BY kind ORDER BY c DESC"):
        out["kinds"].append({"name": row["kind"] or "image", "count": row["c"]})

    # 每种类型各自的用途计数 + 该类型可用的用途清单（预设 + 自定义）
    by_kind = {}
    for row in conn.execute(
            "SELECT kind, type, COUNT(*) c FROM items WHERE type != '' "
            "GROUP BY kind, type ORDER BY c DESC"):
        by_kind.setdefault(row["kind"] or "image", []).append(
            {"name": row["type"], "count": row["c"]})
    out["types_by_kind"] = by_kind
    out["type_groups"] = type_groups()
    for row in conn.execute(
            "SELECT type, COUNT(*) c FROM items WHERE type != '' GROUP BY type ORDER BY c DESC"):
        out["types"].append({"name": row["type"], "count": row["c"]})
    for row in conn.execute(
            "SELECT project, COUNT(*) c FROM items WHERE project != '' "
            "GROUP BY project ORDER BY c DESC LIMIT 60"):
        out["projects"].append({"name": row["project"], "count": row["c"]})
    tag_count = {}
    for row in conn.execute("SELECT tags FROM items WHERE tags NOT IN ('', '[]')"):
        try:
            for t in json.loads(row["tags"] or "[]"):
                tag_count[t] = tag_count.get(t, 0) + 1
        except Exception:
            continue
    out["tags"] = sorted(
        ({"name": k, "count": v} for k, v in tag_count.items()),
        key=lambda x: -x["count"])[:120]
    out["sub_groups"] = sub_groups()      # 副标签 → 它的子标签清单（各类型合并）
    out["sub_groups_by_kind"] = sub_groups_by_kind()   # 按主标签分开的那份

    # 「副标签 → 这个副标签底下已经用过的标签」（按主标签分开）：
    # 批量归类的子标签行只吃这一份，别把全库所有标签一股脑铺开
    sub_by_type = {}
    for row in conn.execute(
            "SELECT kind, type, tags FROM items WHERE type != '' AND tags NOT IN ('', '[]')"):
        kk = row["kind"] or "image"
        ty = row["type"]
        if not ty:
            continue
        try:
            names = json.loads(row["tags"] or "[]")
        except Exception:
            continue
        lst = sub_by_type.setdefault(kk, {}).setdefault(ty, [])
        for n in names:
            if n and n not in lst:
                lst.append(n)
    out["sub_tags_by_type"] = sub_by_type
    return out


# ---------------------------------------------------------------- meta
def set_meta(key, value):
    conn = get_conn()
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))
    conn.commit()


def get_meta(key, default=None):
    conn = get_conn()
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if not row:
        return default
    val = row["value"]
    try:
        return json.loads(val)
    except Exception:
        return val


# ---------------------------------------------------------------- 用途分组（自定义）
def type_groups():
    """每种类型可选的用途：预设 + 用户自建 - 用户删掉的。

    预设只是「出厂自带」，不是钉死的：删掉之后名字记进 hidden_types，
    之后用「+ 新建标签」再建同名回来就会重新出现。
    """
    groups = {k: list(v) for k, v in PRESET_TYPES_BY_KIND.items()}
    custom = get_meta("custom_types", {}) or {}
    if isinstance(custom, dict):
        for k, names in custom.items():
            groups.setdefault(k, [])
            for n in (names or []):
                n = str(n).strip()
                if n and n not in groups[k]:
                    groups[k].append(n)
    hidden = get_meta("hidden_types", {}) or {}
    if isinstance(hidden, dict):
        for k, names in hidden.items():
            if k in groups:
                groups[k] = [n for n in groups[k] if n not in (names or [])]
    return groups


def add_type(kind, name):
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "用途名不能为空"}
    kind = kind or "image"
    if name in type_groups().get(kind, []):
        return {"ok": False, "error": "该类型下已经有这个用途了", "name": name}
    # 以前删掉过的同名标签，再建一次就把它从「隐藏名单」里放出来
    hidden = get_meta("hidden_types", {}) or {}
    if isinstance(hidden, dict) and name in (hidden.get(kind) or []):
        hidden[kind] = [x for x in hidden[kind] if x != name]
        if not hidden[kind]:
            hidden.pop(kind, None)
        set_meta("hidden_types", hidden)
        return {"ok": True, "kind": kind, "name": name, "groups": type_groups()}
    custom = get_meta("custom_types", {}) or {}
    if not isinstance(custom, dict):
        custom = {}
    custom.setdefault(kind, [])
    custom[kind].append(name)
    set_meta("custom_types", custom)
    return {"ok": True, "kind": kind, "name": name, "groups": type_groups()}


def remove_type(kind, name):
    """删一个用途标签：自建的从 custom_types 里摘掉，预设的记进 hidden_types。"""
    kind = kind or "image"
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "要删哪个用途？"}
    custom = get_meta("custom_types", {}) or {}
    if isinstance(custom, dict) and name in (custom.get(kind) or []):
        custom[kind] = [x for x in custom[kind] if x != name]
        if not custom[kind]:
            custom.pop(kind, None)
        set_meta("custom_types", custom)
    if name in (PRESET_TYPES_BY_KIND.get(kind) or []):
        hidden = get_meta("hidden_types", {}) or {}
        if not isinstance(hidden, dict):
            hidden = {}
        hidden.setdefault(kind, [])
        if name not in hidden[kind]:
            hidden[kind].append(name)
        set_meta("hidden_types", hidden)
    return {"ok": True, "kind": kind, "name": name, "groups": type_groups()}


_SUB_SEP = "|"
_SUB_LEGACY_KIND = "image"      # 老数据只有副标签名，默认算图片这一类的


def _sub_map(raw):
    """custom_sub_tags 归一成 {"kind|副标签": [子标签]}。

    老结构是 {"角色": ["半写实"]}，没记类型；这类键一律归到图片，免得图片下建的
    子标签跑到视频/音乐页签里去。
    """
    out, changed = {}, False
    if not isinstance(raw, dict):
        return out, changed
    for k, names in raw.items():
        k = str(k or "").strip()
        if not k:
            continue
        lst = []
        for n in (names or []):
            n = str(n).strip()
            if n and n not in lst:
                lst.append(n)
        if not lst:
            continue
        if _SUB_SEP in k:
            out[k] = lst
        else:
            out[_SUB_LEGACY_KIND + _SUB_SEP + k] = lst
            changed = True
    return out, changed


def sub_groups(kind=None):
    """第三层子标签：只挂在副标签的标签体系里，不掺库里条目的标签。

    清单存 meta 的 custom_sub_tags（形如 {"image|分镜": ["夜景", "白天"]}），
    按「主标签 + 副标签」两级归属，由用户手建手删；库里的 items.tags 跟这一层互不影响。
    """
    m, changed = _sub_map(get_meta("custom_sub_tags", {}) or {})
    if changed:
        set_meta("custom_sub_tags", m)
    out = {}
    for k, lst in m.items():
        owner_kind, ty = k.split(_SUB_SEP, 1)
        if kind and owner_kind != kind:
            continue
        cur = out.setdefault(ty, [])
        for n in lst:
            if n not in cur:
                cur.append(n)
    return out


def sub_groups_by_kind():
    """{"image": {"角色": ["半写实"]}, "video": {...}}，前端按当前页签取自己那份。"""
    m, changed = _sub_map(get_meta("custom_sub_tags", {}) or {})
    if changed:
        set_meta("custom_sub_tags", m)
    out = {}
    for k, lst in m.items():
        owner_kind, ty = k.split(_SUB_SEP, 1)
        out.setdefault(owner_kind, {}).setdefault(ty, []).extend(lst)
    return out


def add_sub(type_name, name, kind=""):
    type_name = (type_name or "").strip()
    name = (name or "").strip()
    if not type_name:
        return {"ok": False, "error": "先点上面一个副标签，子标签挂在它底下"}
    if not name:
        return {"ok": False, "error": "子标签名不能为空"}
    m, _ = _sub_map(get_meta("custom_sub_tags", {}) or {})
    key = (kind or _SUB_LEGACY_KIND) + _SUB_SEP + type_name
    if name in (m.get(key) or []):
        return {"ok": False, "error": "这个副标签下已经有该子标签了"}
    m.setdefault(key, []).append(name)
    set_meta("custom_sub_tags", m)
    return {"ok": True, "kind": kind or _SUB_LEGACY_KIND, "type": type_name, "name": name}


def remove_sub(type_name, name, kind=""):
    """只删标签体系里这一条，库里条目的标签一个都不动。type 传空就按名字全局删。"""
    name = (name or "").strip()
    m, _ = _sub_map(get_meta("custom_sub_tags", {}) or {})
    if not name:
        return {"ok": True, "type": type_name, "name": name}
    for k in list(m.keys()):
        owner_kind, ty = k.split(_SUB_SEP, 1)
        if kind and owner_kind != kind:
            continue
        if type_name and ty != type_name:
            continue
        if name in m[k]:
            m[k] = [x for x in m[k] if x != name]
            if not m[k]:
                m.pop(k, None)      # 清空就把这个组去掉，别留空壳
    set_meta("custom_sub_tags", m)
    return {"ok": True, "kind": kind, "type": type_name, "name": name}


# ---------------------------------------------------------------- 自定义播放列表
def list_playlists():
    """所有播放列表 + 各自收了几首。"""
    conn = get_conn()
    rows = conn.execute("""
        SELECT p.id, p.name, p.created_at, p.updated_at,
               (SELECT COUNT(*) FROM playlist_items x WHERE x.playlist_id = p.id)
             + (SELECT COUNT(*) FROM playlist_online y WHERE y.playlist_id = p.id) AS count
        FROM playlists p ORDER BY p.id ASC""").fetchall()
    return [{"id": r["id"], "name": r["name"], "count": r["count"],
             "created_at": r["created_at"], "updated_at": r["updated_at"]} for r in rows]


def create_playlist(name):
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "列表名不能为空"}
    conn = get_conn()
    row = conn.execute("SELECT id FROM playlists WHERE name = ?", (name,)).fetchone()
    if row:
        return {"ok": False, "error": "已经有同名列表了", "id": row["id"]}
    cur = conn.execute("INSERT INTO playlists(name, created_at, updated_at) VALUES(?,?,?)",
                       (name, now_str(), now_str()))
    conn.commit()
    return {"ok": True, "id": cur.lastrowid, "name": name}


def rename_playlist(playlist_id, name):
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "列表名不能为空"}
    conn = get_conn()
    row = conn.execute("SELECT id FROM playlists WHERE name = ? AND id != ?",
                       (name, int(playlist_id))).fetchone()
    if row:
        return {"ok": False, "error": "已经有同名列表了"}
    conn.execute("UPDATE playlists SET name = ?, updated_at = ? WHERE id = ?",
                 (name, now_str(), int(playlist_id)))
    conn.commit()
    return {"ok": True, "id": int(playlist_id), "name": name}


def delete_playlist(playlist_id):
    """删列表本身，只删关系、不删库里的歌。"""
    conn = get_conn()
    conn.execute("DELETE FROM playlist_items WHERE playlist_id = ?", (int(playlist_id),))
    conn.execute("DELETE FROM playlist_online WHERE playlist_id = ?", (int(playlist_id),))
    conn.execute("DELETE FROM playlists WHERE id = ?", (int(playlist_id),))
    conn.commit()
    return {"ok": True, "id": int(playlist_id)}


def playlist_items(playlist_id):
    """列表里的歌，带库内条目详情（歌被删掉的就自动跳过）。"""
    conn = get_conn()
    rows = conn.execute("""
        SELECT i.* FROM playlist_items x JOIN items i ON i.id = x.item_id
        WHERE x.playlist_id = ?
        ORDER BY x.order_index ASC, x.id ASC""", (int(playlist_id),)).fetchall()
    return [row_to_dict(r) for r in rows]


def add_playlist_item(playlist_id, item_id):
    conn = get_conn()
    if not conn.execute("SELECT 1 FROM playlists WHERE id = ?", (int(playlist_id),)).fetchone():
        return {"ok": False, "error": "列表不存在"}
    if not conn.execute("SELECT 1 FROM items WHERE id = ?", (int(item_id),)).fetchone():
        return {"ok": False, "error": "库里的歌不存在（可能已被删除）"}
    if conn.execute("SELECT 1 FROM playlist_items WHERE playlist_id = ? AND item_id = ?",
                    (int(playlist_id), int(item_id))).fetchone():
        return {"ok": True, "already": True, "playlist_id": int(playlist_id),
                "item_id": int(item_id)}
    row = conn.execute("SELECT MAX(order_index) AS m FROM playlist_items WHERE playlist_id = ?",
                       (int(playlist_id),)).fetchone()
    nxt = float(row["m"] or 0) + 1.0 if row and row["m"] is not None else 0.0
    conn.execute("""INSERT INTO playlist_items(playlist_id, item_id, order_index, added_at)
                    VALUES(?,?,?,?)""",
                 (int(playlist_id), int(item_id), nxt, now_str()))
    conn.execute("UPDATE playlists SET updated_at = ? WHERE id = ?",
                 (now_str(), int(playlist_id)))
    conn.commit()
    return {"ok": True, "already": False, "playlist_id": int(playlist_id),
            "item_id": int(item_id), "order_index": nxt}


def remove_playlist_item(playlist_id, item_id):
    """只把这首从列表里拿掉，库里的文件原样保留。"""
    conn = get_conn()
    conn.execute("DELETE FROM playlist_items WHERE playlist_id = ? AND item_id = ?",
                 (int(playlist_id), int(item_id)))
    conn.commit()
    return {"ok": True, "playlist_id": int(playlist_id), "item_id": int(item_id)}


def add_playlist_online(playlist_id, key, payload):
    """把「搜索结果里的在线歌」收进列表：不入库、不下载，只存播放要用的最小信息。"""
    conn = get_conn()
    if not conn.execute("SELECT 1 FROM playlists WHERE id = ?", (int(playlist_id),)).fetchone():
        return {"ok": False, "error": "列表不存在"}
    key = (key or "").strip()
    if not key:
        return {"ok": False, "error": "缺歌标识"}
    if conn.execute("SELECT 1 FROM playlist_online WHERE playlist_id = ? AND song_key = ?",
                    (int(playlist_id), key)).fetchone():
        return {"ok": True, "already": True, "playlist_id": int(playlist_id), "key": key}
    row = conn.execute("SELECT MAX(order_index) AS m FROM playlist_online WHERE playlist_id = ?",
                       (int(playlist_id),)).fetchone()
    nxt = (row["m"] or 0) + 1
    conn.execute("""INSERT INTO playlist_online(playlist_id, song_key, payload, order_index, added_at)
                    VALUES(?,?,?,?,?)""",
                 (int(playlist_id), key, json.dumps(payload or {}, ensure_ascii=False),
                  nxt, now_str()))
    conn.execute("UPDATE playlists SET updated_at = ? WHERE id = ?", (now_str(), int(playlist_id)))
    conn.commit()
    return {"ok": True, "already": False, "playlist_id": int(playlist_id), "key": key}


def list_playlist_online(playlist_id):
    """列表里的在线歌（按加入顺序），每条带 _online=True，前端据此走在线播放。"""
    conn = get_conn()
    rows = conn.execute("""SELECT song_key, payload FROM playlist_online
                           WHERE playlist_id = ? ORDER BY order_index ASC, id ASC""",
                        (int(playlist_id),)).fetchall()
    out = []
    for r in rows:
        try:
            d = json.loads(r["payload"] or "{}")
        except Exception:
            d = {}
        if not isinstance(d, dict) or not d.get("name"):
            continue
        d["_online"] = True
        d["_key"] = r["song_key"]
        out.append(d)
    return out


def remove_playlist_online(playlist_id, key):
    conn = get_conn()
    conn.execute("DELETE FROM playlist_online WHERE playlist_id = ? AND song_key = ?",
                 (int(playlist_id), (key or "").strip()))
    conn.commit()
    return {"ok": True, "playlist_id": int(playlist_id), "key": key}


def reorder_playlist_item(playlist_id, item_id, prev_id=None, next_id=None):
    """只改这一首的顺序（中点法），不动其他歌。"""
    conn = get_conn()

    def _o(i):
        if not i:
            return None
        row = conn.execute("""SELECT order_index FROM playlist_items
                              WHERE playlist_id = ? AND item_id = ?""",
                           (int(playlist_id), int(i))).fetchone()
        return None if not row else float(row["order_index"] or 0)

    p, n = _o(prev_id), _o(next_id)
    if p is not None and n is not None:
        val = (p + n) / 2.0
    elif p is not None:
        val = p + 1.0
    elif n is not None:
        val = n - 1.0
    else:
        val = 0.0
    conn.execute("""UPDATE playlist_items SET order_index = ?
                    WHERE playlist_id = ? AND item_id = ?""",
                 (val, int(playlist_id), int(item_id)))
    conn.commit()
    return {"ok": True, "order_index": val}


# ---------------------------------------------------------------- 导出给 AI
def export_index(out_path=None, compact=True):
    """把全量索引写成 JSON，供 AI / 外部脚本直接读取。"""
    out_path = out_path or os.path.join(DATA_DIR, "index.json")
    conn = get_conn()
    rows = conn.execute("SELECT * FROM items ORDER BY id ASC").fetchall()
    items = []
    for r in rows:
        d = row_to_dict(r)
        d["thumb_exists"] = os.path.exists(
            os.path.join(THUMB_DIR, (d.get("uuid") or f"id{ d['id']}") + ".webp"))
        if compact:
            d.pop("sha1", None)
        # 索引文件常被 AI 整份读取，密码不落明文，只留占位
        if d.get("password"):
            d["password"] = "******"
        items.append(d)
    payload = {
        "generated_at": now_str(),
        "count": len(items),
        "types": sorted({i["type"] for i in items if i["type"]}),
        "projects": sorted({i["project"] for i in items if i["project"]}),
        "items": items,
    }
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    return out_path, len(items)


init_db()
ensure_order()
