"""Agent 的工具集。

原则：
- 工具直接调 Python 函数（db.query_items 等），不走自己的 HTTP——省一次鉴权，出错栈也干净。
- 每个工具都返回"给模型看的小摘要"和"给界面看的数据"，模型上下文别被一堆字段撑爆。
- 写操作分低危/高危两级；高危工具（purge 等）本轮先不挂，等确认流做好再上。
"""
import json

import db

# ---------------------------------------------------------------- 工具定义
SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "search_items",
            "description": "在帧藏素材库里按关键词/类型搜索条目。用户问「有没有…」「找一下…」时用它。用户是要「听/放某首歌」的，别用它，改调 ui（action=song_search）：那个会先查库、库里有就直接播。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "关键词，多个词用空格分开"},
                    "kind": {"type": "string",
                             "enum": ["image", "video", "audio", "doc", "link", "skill"],
                             "description": "限定板块；用户没说就留空"},
                    "limit": {"type": "integer", "description": "返回条数，默认 15，最多 50"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "library_stats",
            "description": "查看素材库总量：各板块有多少条、占用多少空间。用户问「库里有多少」时用它。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_item",
            "description": "看某一条素材的详情（名称、板块、标签、大小）。用户说「这条是什么」时用。",
            "parameters": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "tag_items",
            "description": "给素材批量加标签或去掉标签。用户说「把这几张打个分镜标签」「把这个标签去掉」时用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "ids": {"type": "array", "items": {"type": "integer"}, "description": "要改的条目 id，最多 50 条"},
                    "add": {"type": "array", "items": {"type": "string"}, "description": "要加的标签"},
                    "remove": {"type": "array", "items": {"type": "string"}, "description": "要去掉的标签"},
                },
                "required": ["ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rename_item",
            "description": "给某一条素材改名（磁盘原文件跟着改、扩展名不动；链接只改显示标题）。",
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "name": {"type": "string"}},
                "required": ["id", "name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "focus_items",
            "description": "把界面切到对应板块、滚动定位到这些条目。用户说「打开给我看看」「跳到那条」时用。",
            "parameters": {
                "type": "object",
                "properties": {"ids": {"type": "array", "items": {"type": "integer"}}},
                "required": ["ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_audio",
            "description": "播放库里某一首音乐。用户说「放这首」「听一下」时用。",
            "parameters": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
        },
    },
]

KINDS = {"image": "图片", "video": "视频", "audio": "音乐", "doc": "文档", "link": "链接", "skill": "skill"}


# ---------------------------------------------------------------- 工具实现
def _brief(it: dict) -> dict:
    return {
        "id": it.get("id"),
        "name": it.get("filename") or it.get("path", "").replace("\\", "/").split("/")[-1],
        "kind": it.get("kind"),
        "size_mb": round((it.get("size") or 0) / 1048576.0, 1),
        "tags": (json.loads(it.get("tags") or "[]") if isinstance(it.get("tags"), str) else it.get("tags")) or [],
        "song": it.get("song_title") or "",
        "thumb": "/thumb/%s" % it.get("id"),
    }


def search_items(query="", kind="", limit=15):
    n = min(max(int(limit or 15), 1), 50)
    items = db.query_items(q=(query or "").strip(), kind=kind or "", sort="new", limit=n)
    rows = [_brief(it) for it in items]
    summary = "没找到「%s」" % query if not rows else "找到 %d 条（%s）" % (len(rows), query)
    return {"summary": summary, "count": len(rows), "items": rows,
            "text": json.dumps([{"id": r["id"], "name": r["name"], "kind": r["kind"]} for r in rows],
                               ensure_ascii=False)}


def library_stats():
    try:
        total = len(db.query_items(limit=10 ** 9))
    except Exception:
        total = 0
    per = {}
    for it in db.query_items(limit=10 ** 9) or []:
        k = it.get("kind") or "image"
        per[k] = per.get(k, 0) + 1
    text = "，".join("%s %d" % (KINDS.get(k, k), v) for k, v in sorted(per.items())) or "库里还没有素材"
    return {"summary": "共 %d 条" % total, "count": total, "per_kind": per,
            "text": "共 %d 条：%s" % (total, text)}


def get_item(id=None):
    it = db.get_item(int(id or 0))
    if not it:
        return {"summary": "没有这条：%s" % id, "count": 0, "text": "", "error": True}
    b = _brief(it)
    text = "%s（%s，%.1f MB，标签：%s）" % (b["name"], KINDS.get(b["kind"], b["kind"]),
                                        b["size_mb"], "、".join(b["tags"]) or "无")
    return {"summary": text, "count": 1, "text": text, "item": b}


def _ids(v, cap=50):
    out = []
    for raw in (v or []):
        try:
            n = int(raw)
        except (TypeError, ValueError):
            continue
        if n > 0 and n not in out:
            out.append(n)
        if len(out) >= cap:
            break
    return out


def tag_items(ids=None, add=None, remove=None, tag=None, tags=None):
    ids = _ids(ids)
    extra = []
    for v in (tag, tags):
        if isinstance(v, str):
            extra.append(v)
        elif isinstance(v, (list, tuple)):
            extra.extend([str(x) for x in v])
    add = [str(t).strip() for t in (list(add or []) + extra) if str(t).strip()]
    add = list(dict.fromkeys(add))[:8]
    rem = [str(t).strip() for t in (remove or []) if str(t).strip()][:8]
    if not ids:
        return {"summary": "没给条目 id", "count": 0, "text": "", "error": True}
    if not add and not rem:
        return {"summary": "没说要加还是去哪个标签", "count": 0, "text": "", "error": True}
    ok = 0
    changed = []
    for i in ids:
        it = db.get_item(i)
        if not it:
            continue
        raw = it.get("tags")
        if isinstance(raw, list):
            cur = list(raw)
        else:
            try:
                cur = json.loads(raw or "[]")
            except Exception:
                cur = []
        keep = [t for t in cur if t not in rem and t not in add]
        db.update_item(i, tags=keep + add)
        ok += 1
        changed.append(i)
    parts = []
    if add:
        parts.append("加上「%s」" % "、".join(add))
    if rem:
        parts.append("去掉「%s」" % "、".join(rem))
    summary = "已给 %d 条%s" % (ok, "，".join(parts))
    return {"summary": summary, "count": ok, "text": summary,
            "ui": [{"action": "refresh", "ids": changed}]}


def rename_item(id=None, name=""):
    item_id = int(id or 0)
    new = (name or "").strip()
    if not item_id or not new:
        return {"summary": "缺 id 或新名字", "count": 0, "text": "", "error": True}
    try:
        db.rename_item(item_id, new)
    except ValueError as e:
        return {"summary": "改名失败：%s" % e, "count": 0, "text": "", "error": True}
    it = db.get_item(item_id) or {}
    summary = "已改名为「%s」" % (it.get("filename") or new)
    return {"summary": summary, "count": 1, "text": summary,
            "ui": [{"action": "refresh", "ids": [item_id]}]}


def focus_items(ids=None):
    ids = _ids(ids, cap=20)
    if not ids:
        return {"summary": "没给条目 id", "count": 0, "text": "", "error": True}
    first = db.get_item(ids[0]) or {}
    kind = first.get("kind") or "image"
    summary = "已跳到那 %d 条" % len(ids)
    return {"summary": summary, "count": len(ids), "text": summary,
            "ui": [{"action": "focus", "kind": kind, "ids": ids}]}


def play_audio(id=None):
    item_id = int(id or 0)
    it = db.get_item(item_id)
    if not it or (it.get("kind") or "") != "audio":
        return {"summary": "这条不是音乐", "count": 0, "text": "", "error": True}
    name = it.get("song_title") or it.get("filename") or ""
    summary = "开始播放《%s》" % name
    return {"summary": summary, "count": 1, "text": summary, "ui": [{"action": "play", "id": item_id}]}


RUNNERS = {"search_items": search_items, "library_stats": library_stats, "get_item": get_item,
           "tag_items": tag_items, "rename_item": rename_item,
           "focus_items": focus_items, "play_audio": play_audio}


def run(name: str, args: dict) -> dict:
    fn = RUNNERS.get(name)
    if not fn:
        return {"summary": "没有这个工具：%s" % name, "count": 0, "text": "", "error": True}
    try:
        return fn(**(args or {}))
    except TypeError:
        return {"summary": "参数不对：%s" % name, "count": 0, "text": "", "error": True}

# 分组工具：各板块的动作收在里面，SCHEMAS / RUNNERS 在这里合并
from .groups import SCHEMAS as _G_SCHEMAS, RUNNERS as _G_RUNNERS  # noqa: E402
SCHEMAS = SCHEMAS + _G_SCHEMAS
RUNNERS.update(_G_RUNNERS)
