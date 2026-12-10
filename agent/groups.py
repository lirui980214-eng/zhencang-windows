"""分组工具：九个板块的动作收进少量工具，模型不用记一百个函数名。

分工原则：
- 读：直接查库或打本机 API，几毫秒；
- 写：一律走 API，和界面上点按钮同一条路，不会绕过既有校验；
- 界面：只回 ui 指令，交给前端执行，后端不碰 DOM。
"""
import json
import urllib.parse

from . import api


def _err(msg):
    return {"summary": msg, "count": 0, "text": "", "error": True}


def _brief(x):
    if not isinstance(x, dict):
        return x
    out = {}
    for k in ("id", "name", "title", "kind", "type", "project", "tags", "size",
              "duration", "song", "song_title", "path", "url", "filename"):
        if k in x and x[k] not in (None, "", []):
            out[k] = x[k]
    return out or x


def _trim(r, limit=8):
    if isinstance(r, list):
        return [_brief(x) for x in r[:limit]]
    if isinstance(r, dict):
        for k in ("items", "list", "rows", "groups", "playlists", "results", "paths"):
            if isinstance(r.get(k), list):
                d = dict(r)
                d[k] = [_brief(x) for x in r[k][:limit]]
                return d
    return r


def _res(r, label, ui=None):
    if isinstance(r, dict) and r.get("_error"):
        return {"summary": ("%s失败：%s" % (label, r["_error"]))[:120],
                "count": 0, "text": "", "error": True}
    n = 0
    if isinstance(r, list):
        n = len(r)
    elif isinstance(r, dict):
        for k in ("count", "added", "total", "n", "dups"):
            v = r.get(k)
            if isinstance(v, int):
                n = v
                break
            if isinstance(v, list):
                n = len(v)
                break
        for k in ("items", "list", "rows", "groups", "playlists", "results"):
            v = r.get(k)
            if isinstance(v, list):
                n = n or len(v)
                break
    text = "%s（%d 条）" % (label, n) if n > 1 else label
    detail = json.dumps(_trim(r), ensure_ascii=False)
    return {"summary": text, "count": n, "text": (text + "\n" + detail)[:2000],
            "data": _trim(r), "ui": ui or []}


def _q(params):
    return ("?" + urllib.parse.urlencode(params)) if params else ""


# ------------------------------------------------------------------ schemas
SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "item_edit",
            "description": "改某条或一批素材：字段（用途/项目/标签/备注/收藏/提示词）、改名、移动到音乐子目录、批量改用途项目标签。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["update", "rename", "move", "bulk", "favorite", "unlink"]},
                    "id": {"type": "integer"},
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "name": {"type": "string", "description": "改名用的新名字"},
                    "folder": {"type": "string", "description": "move 的目标子目录"},
                    "type": {"type": "string"},
                    "project": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "note": {"type": "string"},
                    "prompt": {"type": "string"},
                    "favorite": {"type": "integer", "description": "1 收藏 / 0 取消"},
                    "confirm": {"type": "boolean", "description": "unlink 必须显式确认"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "library_io",
            "description": "往库里加东西：按本机路径导入、扫描文件夹、导入 skill、把网页链接收进来、导出清单。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["add_paths", "scan", "scan_status", "import_skill", "upload_link", "export"]},
                    "paths": {"type": "array", "items": {"type": "string"},
                              "description": "本机绝对路径（文件或文件夹）"},
                    "url": {"type": "string"},
                    "type": {"type": "string"},
                    "project": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "ids": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "music",
            "description": "音乐板块：播放列表的增删改查、把歌收进列表、搜歌、取歌词。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["playlists", "playlist_items", "create", "rename", "delete",
                                        "add", "remove", "play_all", "search", "lrc"]},
                    "pid": {"type": "integer", "description": "播放列表 id"},
                    "id": {"type": "integer", "description": "歌曲条目 id"},
                    "name": {"type": "string"},
                    "query": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "docs",
            "description": "文档板块：查正文、改正文、把网页存成文档、重建索引、新建笔记。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["get", "set_text", "from_url", "reindex", "create"]},
                    "id": {"type": "integer"},
                    "text": {"type": "string"},
                    "title": {"type": "string"},
                    "url": {"type": "string"},
                    "type": {"type": "string"},
                    "tags": {"type": "string"},
                    "project": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "video",
            "description": "视频板块：解析链接看清晰度、开始下载入库、查下载进度、看 yt-dlp 是否可用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["probe", "grab", "status", "ytdlp"]},
                    "url": {"type": "string"},
                    "job": {"type": "string", "description": "grab 返回的任务号"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "film",
            "description": "影视板块（B站内嵌窗口）：看现在播没播、播放/暂停、跳到某个地址、显示或收起窗口。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["status", "play", "pause", "nav", "show", "hide", "close"]},
                    "url": {"type": "string"},
                    "site": {"type": "string", "description": "默认 bili"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clean",
            "description": "清理板块：看查重结果、对某个文件夹开始查重、查进度、取消、导出重复清单。删除重复文件不走这个工具。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["info", "scan", "status", "cancel", "export"]},
                    "path": {"type": "string", "description": "要查重的文件夹绝对路径"},
                    "limit": {"type": "integer"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "system",
            "description": "系统面：库统计、存储位置、备份、检查更新、授权状态。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["stats", "storage", "backup", "update", "license"]},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ui",
            "description": "操作界面本身：切板块、填搜索框、按标签/用途/项目筛、换排序、打开预览、播放控制、开播放列表、开面板。视频链接解析用 video_parse（会填进视频页签的解析框并开始解析入库），在线搜歌用 song_search（会填进音乐页签的搜歌框并搜出结果）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["switch_kind", "search", "filter", "sort", "open", "play",
                                        "pause", "next", "prev", "seek", "volume", "playlist",
                                        "panel", "clear_filter", "song_search", "video_parse"]},
                    "kind": {"type": "string", "description": "image/video/audio/link/doc/skill/clean/ai/film"},
                    "query": {"type": "string"},
                    "url": {"type": "string", "description": "video_parse 用：从分享文案里提出来的那条 http(s) 链接"},
                    "tag": {"type": "string"},
                    "type": {"type": "string"},
                    "project": {"type": "string"},
                    "value": {"type": "string", "description": "sort 值：new/fav/old/size/name"},
                    "id": {"type": "integer"},
                    "sec": {"type": "number", "description": "seek 秒数"},
                    "level": {"type": "number", "description": "volume 0~1"},
                    "panel": {"type": "string", "description": "ai 或 film"},
                },
                "required": ["action"],
            },
        },
    },
]


# ------------------------------------------------------------------ runners
def item_edit(action=None, id=None, ids=None, name="", folder="", type="", project="",
              tags=None, note=None, prompt=None, favorite=None, confirm=False):
    i = int(id or 0)
    if action == "update":
        if not i:
            return _err("要给 id")
        payload = {"kind": None}
        for k, v in (("type", type), ("project", project), ("tags", tags),
                     ("note", note), ("prompt", prompt), ("favorite", favorite)):
            if v not in (None, "", []):
                payload[k] = v
        payload.pop("kind", None)
        if not payload:
            return _err("没说改什么")
        if i:
            return _res(api.call("PATCH", "/api/item/%d" % i, payload), "已更新 1 条")
        return _err("要给 id")
    if action == "rename":
        if not i or not name.strip():
            return _err("缺 id 或新名字")
        return _res(api.call("POST", "/api/item/%d/rename" % i, {"name": name.strip()}),
                    "已改名为「%s」" % name.strip())
    if action == "move":
        if not i:
            return _err("要给 id")
        return _res(api.call("POST", "/api/item/%d/move" % i, {"folder": folder}),
                    "已移动到「%s」" % (folder or "根目录"))
    if action == "bulk":
        got = [int(x) for x in (ids or [])][:200]
        if not got:
            return _err("要给 ids")
        payload = {"ids": got}
        for k, v in (("type", type), ("project", project), ("tags_set", tags)):
            if v not in (None, "", []):
                payload[k] = v
        if len(payload) == 1:
            return _err("没说批量改什么")
        return _res(api.call("POST", "/api/bulk", payload), "已批量更新 %d 条" % len(got))
    if action == "favorite":
        if not i:
            return _err("要给 id")
        return _res(api.call("PATCH", "/api/item/%d" % i, {"favorite": 1 if favorite != 0 else 0}),
                    "已收藏" if favorite != 0 else "已取消收藏")
    if action == "unlink":
        if not i:
            return _err("要给 id")
        if not confirm:
            return {"summary": "这是把条目移出图鉴（磁盘文件不动），确认了再做。",
                    "count": 0, "text": "", "need_confirm": True}
        return _res(api.call("DELETE", "/api/item/%d/unlink" % i), "已移出图鉴 1 条")
    return _err("没有这个动作：%s" % action)


def library_io(action=None, paths=None, url="", type="", project="", tags=None, ids=None):
    if action == "add_paths":
        if not paths:
            return _err("要给本机路径")
        return _res(api.call("POST", "/api/add_paths",
                             {"paths": paths, "type": type, "project": project, "tags": tags or []},
                             timeout=120),
                    "已导入")
    if action == "scan":
        return _res(api.call("POST", "/api/scan", {}, timeout=20), "扫描已开始")
    if action == "scan_status":
        return _res(api.call("GET", "/api/scan/status"), "扫描状态")
    if action == "import_skill":
        if not paths:
            return _err("要给 skill 目录路径")
        return _res(api.call("POST", "/api/skills/import", {"paths": paths}, timeout=120), "已导入 skill")
    if action == "upload_link":
        if not url:
            return _err("要给网址")
        return _res(api.post_form("/api/upload_link",
                                  {"url": url, "type": type, "project": project,
                                   "tags": ",".join(tags or [])}),
                    "链接已收录")
    if action == "export":
        return _res(api.call("POST", "/api/export", {"ids": ids or []}, timeout=120), "已导出清单")
    return _err("没有这个动作：%s" % action)


def music(action=None, pid=None, id=None, name="", query=""):
    if action == "playlists":
        return _res(api.call("GET", "/api/playlists"), "播放列表")
    if action == "playlist_items":
        if not pid:
            return _err("要给播放列表 id")
        return _res(api.call("GET", "/api/playlists/%d" % pid), "列表里的歌")
    if action == "create":
        if not name.strip():
            return _err("要给列表名")
        return _res(api.call("POST", "/api/playlists", {"name": name.strip()}), "已建列表「%s」" % name.strip())
    if action == "rename":
        if not pid or not name.strip():
            return _err("缺列表 id 或新名字")
        return _res(api.call("PATCH", "/api/playlists/%d" % pid, {"name": name.strip()}),
                    "列表已改名「%s」" % name.strip())
    if action == "delete":
        if not pid:
            return _err("要给列表 id")
        return _res(api.call("DELETE", "/api/playlists/%d" % pid), "列表已删（库里的歌没动）")
    if action == "add":
        if not pid or not id:
            return _err("缺列表 id 或歌 id")
        return _res(api.call("POST", "/api/playlists/%d/items" % pid, {"item_id": int(id)}), "已收进列表")
    if action == "remove":
        if not pid or not id:
            return _err("缺列表 id 或歌 id")
        return _res(api.call("DELETE", "/api/playlists/%d/items/%d" % (pid, int(id))), "已移出列表")
    if action == "play_all":
        if not pid:
            return _err("要给列表 id")
        return {"summary": "从列表第一首开始播", "count": 1, "text": "",
                "ui": [{"action": "playlist_play", "pid": int(pid)}]}
    if action == "search":
        if not query.strip():
            return _err("要给歌名")
        r = api.call("GET", "/api/music/search" + _q({"q": query.strip()}), timeout=40)
        res = _res(r, "搜到")
        res["ui"] = [{"action": "song_search", "q": query.strip()}]   # 顺手把界面搜歌条也带上，别只在对话里报数
        return res
    if action == "lrc":
        if not id:
            return _err("要给歌 id")
        r = api.call("GET", "/api/music/lrc/%d" % int(id))
        if isinstance(r, dict) and r.get("_error"):
            return _err("取歌词失败")
        return {"summary": "歌词已取到", "count": 1, "text": json.dumps(r, ensure_ascii=False)[:1200]}
    return _err("没有这个动作：%s" % action)


def docs(action=None, id=None, text="", title="", url="", type="", tags="", project=""):
    if action == "get":
        if not id:
            return _err("要给文档 id")
        r = api.call("GET", "/api/item/%d/doc" % int(id))
        if isinstance(r, dict) and r.get("_error"):
            return _err("读不到正文")
        body = (r.get("text") or "")[:1500] if isinstance(r, dict) else str(r)[:1500]
        return {"summary": "正文取到 %d 字" % len(body), "count": 1, "text": body}
    if action == "set_text":
        if not id:
            return _err("要给文档 id")
        if not text:
            return _err("要给正文内容")
        return _res(api.call("POST", "/api/item/%d/content" % int(id), {"text": text}), "正文已保存")
    if action == "from_url":
        if not url:
            return _err("要给网址")
        return _res(api.call("POST", "/api/doc/from_url",
                             {"url": url, "type": type, "tags": tags, "title": title, "project": project},
                             timeout=90), "网页已存成文档")
    if action == "reindex":
        return _res(api.call("POST", "/api/doc/reindex", {}, timeout=90), "文档索引已重建")
    if action == "create":
        if not text:
            return _err("要给正文")
        return _res(api.call("POST", "/api/doc/text",
                             {"title": title or "未命名", "text": text, "type": type,
                              "tags": tags, "project": project}), "已新建文档")
    return _err("没有这个动作：%s" % action)


def video(action=None, url="", job=""):
    if action == "probe":
        if not url:
            return _err("要给视频链接")
        return _res(api.call("POST", "/api/video/probe", {"url": url}, timeout=90), "解析结果")
    if action == "grab":
        if not url:
            return _err("要给视频链接")
        return _res(api.call("POST", "/api/video/grab", {"url": url}, timeout=60), "下载已开始")
    if action == "status":
        if not job:
            return _err("要给任务号")
        return _res(api.call("GET", "/api/video/grab/%s" % job), "下载进度")
    if action == "ytdlp":
        return _res(api.call("GET", "/api/video/ytdlp"), "yt-dlp 状态")
    return _err("没有这个动作：%s" % action)


def film(action=None, url="", site="bili"):
    s = site or "bili"
    if action == "status":
        return _res(api.call("GET", "/api/panel/bili/status" + _q({"site": s})), "窗口状态")
    if action == "play":
        return _res(api.call("POST", "/api/panel/bili/show" + _q({"site": s}), {}), "窗口已显示")
    if action == "pause":
        return _res(api.call("POST", "/api/panel/bili/pause" + _q({"site": s}), {}), "已暂停")
    if action == "nav":
        if not url:
            return _err("要给地址")
        return _res(api.call("POST", "/api/panel/bili/nav" + _q({"site": s, "url": url}), {}), "已跳转")
    if action == "show":
        return _res(api.call("POST", "/api/panel/bili/show" + _q({"site": s}), {}), "窗口已显示")
    if action == "hide":
        return _res(api.call("POST", "/api/panel/bili/hide" + _q({"site": s}), {}), "窗口已收起")
    if action == "close":
        return _res(api.call("POST", "/api/panel/bili/close" + _q({"site": s}), {}), "窗口已关闭")
    return _err("没有这个动作：%s" % action)


def clean(action=None, path="", limit=0):
    if action == "info":
        return _res(api.call("GET", "/api/clean/info"), "查重概况")
    if action == "scan":
        if not path:
            return _err("要给文件夹路径")
        r = api.call("POST", "/api/clean/scan", {"path": path}, timeout=30)
        if isinstance(r, dict) and r.get("_error"):
            return _err("开始查重失败：%s" % r["_error"][:80])
        return {"summary": "开始查重：%s" % path, "count": 1, "text": "", "ui": [{"action": "switch_kind", "kind": "clean"}]}
    if action == "status":
        return _res(api.call("GET", "/api/clean/status" + _q({"limit": limit or 0})), "查重结果")
    if action == "cancel":
        return _res(api.call("POST", "/api/clean/cancel", {}), "已取消")
    if action == "export":
        return _res(api.call("GET", "/api/clean/export", timeout=60), "重复清单已导出")
    return _err("没有这个动作：%s" % action)


def system(action=None):
    if action == "stats":
        return _res(api.call("GET", "/api/stats"), "库统计")
    if action == "storage":
        return _res(api.call("GET", "/api/settings/storage"), "存储设置")
    if action == "backup":
        return _res(api.call("POST", "/api/backup", {}, timeout=180), "备份已开始")
    if action == "update":
        return _res(api.call("GET", "/api/update/check"), "更新检查")
    if action == "license":
        return _res(api.call("GET", "/api/license/status"), "授权状态")
    return _err("没有这个动作：%s" % action)


def ui(action=None, kind="", query="", tag="", type="", project="", value="",
       id=None, sec=None, level=None, panel="", url=""):
    if action == "switch_kind":
        if not kind:
            return _err("要给板块名")
        return {"summary": "已切到 %s" % kind, "count": 1, "text": "",
                "ui": [{"action": "switch_kind", "kind": kind}]}
    if action == "song_search":
        if not query.strip():
            return _err("要给歌名或歌手")
        return {"summary": "已在音乐页签搜「%s」" % query.strip(), "count": 1, "text": "",
                "ui": [{"action": "song_search", "q": query.strip()}]}
    if action == "video_parse":
        if not url.strip():
            return _err("要给视频链接")
        return {"summary": "已把链接交给视频页签解析", "count": 1, "text": "",
                "ui": [{"action": "video_parse", "url": url.strip()}]}
    if action == "search":
        return {"summary": "已在界面上搜「%s」" % query, "count": 1, "text": "",
                "ui": [{"action": "search", "q": query}]}
    if action == "filter":
        return {"summary": "已加筛选", "count": 1, "text": "",
                "ui": [{"action": "filter", "tag": tag, "type": type,
                        "project": project}]}
    if action == "sort":
        return {"summary": "已换排序：%s" % value, "count": 1, "text": "",
                "ui": [{"action": "sort", "value": value or "new"}]}
    if action == "open":
        if not id:
            return _err("要给条目 id")
        return {"summary": "已打开预览", "count": 1, "text": "",
                "ui": [{"action": "open", "id": int(id)}]}
    if action == "play":
        if not id:
            return _err("要给条目 id")
        return {"summary": "开始播放", "count": 1, "text": "",
                "ui": [{"action": "play", "id": int(id)}]}
    if action in ("pause", "next", "prev"):
        return {"summary": {"pause": "已暂停", "next": "下一首", "prev": "上一首"}[action],
                "count": 1, "text": "", "ui": [{"action": action}]}
    if action == "seek":
        return {"summary": "已定位到 %s 秒" % sec, "count": 1, "text": "",
                "ui": [{"action": "seek", "sec": float(sec or 0)}]}
    if action == "volume":
        return {"summary": "音量 %s" % level, "count": 1, "text": "",
                "ui": [{"action": "volume", "level": float(level if level is not None else 1)}]}
    if action == "playlist":
        return {"summary": "播放列表已打开", "count": 1, "text": "",
                "ui": [{"action": "playlist_open", "pid": int(id or 0)}]}
    if action == "panel":
        return {"summary": "面板已打开", "count": 1, "text": "",
                "ui": [{"action": "switch_kind", "kind": panel or "ai"}]}
    if action == "clear_filter":
        return {"summary": "筛选已清空", "count": 1, "text": "", "ui": [{"action": "clear_filter"}]}
    return _err("没有这个动作：%s" % action)


RUNNERS = {
    "item_edit": item_edit, "library_io": library_io, "music": music, "docs": docs,
    "video": video, "film": film, "clean": clean, "system": system, "ui": ui,
}
