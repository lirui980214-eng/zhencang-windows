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
            "description": "在帧藏素材库里按关键词/类型搜索条目。用户问「有没有…」「找一下…」时用它。",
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


RUNNERS = {"search_items": search_items, "library_stats": library_stats}


def run(name: str, args: dict) -> dict:
    fn = RUNNERS.get(name)
    if not fn:
        return {"summary": "没有这个工具：%s" % name, "count": 0, "text": "", "error": True}
    try:
        return fn(**(args or {}))
    except TypeError:
        return {"summary": "参数不对：%s" % name, "count": 0, "text": "", "error": True}
