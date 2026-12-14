"""AI 引擎：豆包（火山方舟）、DeepSeek，都是在面板里填 API Key 的 OpenAI 兼容接口。

负责四件事：保存开关与连接信息、测一下能不能通、告诉界面每个引擎现在什么状态、
让已连接的引擎在扫描后逐项给建议。密钥只落在本机的 pulse_config.json，不回传给页面。
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

DOUBAO_HOME = "https://ark.cn-beijing.volces.com/api/v3"
DOUBAO_MODEL = "doubao-seed-2-1-pro-260915"     # 火山方舟现用的最新旗舰模型
DEEPSEEK_HOME = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"              # DeepSeek 最新模型（V4.1-Flash）
DEEPSEEK_OLD = ("deepseek-chat", "deepseek-reasoner", "deepseek-v4-flash")   # 已停用的旧名字
HOMES = {"doubao": DOUBAO_HOME, "deepseek": DEEPSEEK_HOME}
MODELS = {"doubao": DOUBAO_MODEL, "deepseek": DEEPSEEK_MODEL}

DEFAULT_CFG = {
    # 每个引擎右边的开关：打开且已连接，扫描完才让它判断
    "engines": {"doubao": False, "deepseek": False},
    # 每个引擎的连接信息
    "conn": {
        "doubao": {"baseUrl": DOUBAO_HOME, "key": "", "model": DOUBAO_MODEL},
        "deepseek": {"baseUrl": DEEPSEEK_HOME, "key": "", "model": DEEPSEEK_MODEL},
    },
    # 最近一次「测试连接」的结果
    "tested": {},
}
AUTH_WORDS = ("authentication required", "unauthorized",
              "invalid api key", "authentication_error", "authentication error", "登录", "未登录")

ENGINES = [
    {"id": "doubao", "name": "豆包", "vendor": "字节跳动",
     "desc": "填一个火山方舟的 API Key 就能用，按你账号的额度计费。"},
    {"id": "deepseek", "name": "DeepSeek", "vendor": "深度求索",
     "desc": "填一个 DeepSeek API Key 就能用，按你账号的额度计费。"},
]
TIERS = ("primary", "optional", "keep")
MAX_ASK = 80                       # 一次最多让 AI 看多少项
ASK_TIMEOUT = 240

PROMPT = """你是 Windows 磁盘清理顾问。下面是一份只读扫描得到的候选清单，请给每一项定档并写一句中文说明，帮用户决定要不要删。你不需要、也不能执行任何操作。

档位：
- primary（可直接清理）：删了不丢用户数据、不影响账号和设置，最多下次用的时候慢一点或重新下载。
- optional（需用户决定）：可以删但有代价或拿不准：用户自己的文件、重新下载很费事的东西、旧版本备份、可能含离线内容的应用缓存。
- keep（不清理）：删了会丢数据或让软件出问题，或者你判断不了用途。

必须遵守：
1. 只根据清单里给出的路径、体积、多久没用过来判断，不要编造清单里没有的信息。
2. 拿不准就往保守的档位放（primary → optional → keep）。
3. 用户自己的文件（kind 是 large-file 或 large-dir）最高只能是 optional。
4. 清单里标了 tier 的，是规则给的默认档位，没有充分理由不要往更激进的方向改。
5. C:\\Windows、Program Files、ProgramData 下的系统和软件本体文件，版本库（.git、.svn），正在进行的工程文件夹，一律 keep。
6. 安装包、录屏、下载目录里很久没看的视频，可以给 optional，并在说明里提醒确认。

每项输出：
- title：给普通用户看的名称，8～16 个字。
- reason：一句话，不超过 40 个字，说清「是什么 + 删了有什么影响」。
- category：浏览器 / 开发工具 / 应用缓存 / AI 工具 / 用户文件 / 系统 / 其他 之一。

只输出一个 JSON 对象，不要解释文字，不要代码块标记：
{"summary": "一句话总结（不超过 60 字）", "items": [{"id": "...", "tier": "primary", "title": "...", "reason": "...", "category": "..."}]}
items 必须覆盖候选清单里的每一个 id。

## 候选清单
"""


_DATA_DIR = ""
_CFG_PATH = ""
_CFG = json.loads(json.dumps(DEFAULT_CFG))


def init(data_dir):
    """读入本机保存的开关与连接信息；文件坏了或字段不对，一律回到默认值。"""
    global _DATA_DIR, _CFG_PATH
    _DATA_DIR = str(data_dir or "")
    _CFG_PATH = os.path.join(_DATA_DIR, "pulse_config.json")
    fresh = json.loads(json.dumps(DEFAULT_CFG))
    try:
        with open(_CFG_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            eng = raw.get("engines")
            if isinstance(eng, dict):
                for k, v in eng.items():
                    if k in fresh["engines"]:
                        fresh["engines"][k] = bool(v)
            for eid, fields in (raw.get("conn") or {}).items():
                if eid in fresh["conn"] and isinstance(fields, dict):
                    for k, v in fields.items():
                        if k in fresh["conn"][eid]:
                            fresh["conn"][eid][k] = str(v or "")[:300]
            if isinstance(raw.get("tested"), dict):
                fresh["tested"] = {k: v for k, v in raw["tested"].items() if k in fresh["engines"]}
    except Exception:
        pass
    # 以前默认填的是旧模型名，原样留着会调不通，换成现用的名字
    if fresh["conn"]["deepseek"]["model"] in DEEPSEEK_OLD:
        fresh["conn"]["deepseek"]["model"] = DEEPSEEK_MODEL
    _CFG.clear()
    _CFG.update(fresh)
    _save()


def _save():
    if not _CFG_PATH:
        return
    try:
        os.makedirs(os.path.dirname(_CFG_PATH), exist_ok=True)
        with open(_CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(_CFG, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def cfg():
    return {"engines": dict(_CFG["engines"])}


def set_engines(patch):
    for k, v in (patch or {}).items():
        if k in _CFG["engines"]:
            _CFG["engines"][k] = bool(v)
    _save()
    return dict(_CFG["engines"])


def _conn(engine):
    return dict(_CFG["conn"].get(engine) or {})


def set_conn(engine, patch):
    """保存某个引擎的连接信息。改了之后上一次的测试结果作废，要重新测。"""
    if engine not in _CFG["conn"] or not isinstance(patch, dict):
        return _conn(engine)
    for k in ("baseUrl", "key", "model"):
        if k in patch:
            _CFG["conn"][engine][k] = str(patch.get(k) or "").strip()[:300]
    if not _CFG["conn"][engine]["baseUrl"]:
        _CFG["conn"][engine]["baseUrl"] = HOMES[engine]
    _CFG["tested"].pop(engine, None)
    _save()
    return _conn(engine)


# ---------------------------------------------------------------- 调用

def _looks_unauthorized(text):
    t = (text or "").lower()
    return any(w in t for w in AUTH_WORDS)


class AuthError(RuntimeError):
    """密钥不对或没有权限。"""


def _ask_http(base_url, key, model, prompt, timeout):
    """OpenAI 兼容的对话接口。"""
    if not (base_url or "").startswith(("http://", "https://")):
        raise RuntimeError("接口地址要以 http:// 或 https:// 开头")
    if not key:
        raise AuthError("还没有填 API Key")
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    body = json.dumps({"model": model, "temperature": 0.1, "stream": False,
                       "messages": [{"role": "user", "content": prompt}]}).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(4 * 1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read(600).decode("utf-8", "replace")
        except Exception:
            pass
        if e.code in (401, 403):
            raise AuthError("密钥不对或没有权限（HTTP %d）" % e.code)
        raise RuntimeError("接口返回 %d：%s" % (e.code, (detail or e.reason)[-200:]))
    except urllib.error.URLError as e:
        raise RuntimeError("连不上接口：%s" % str(getattr(e, "reason", e))[:160])
    except OSError as e:
        raise RuntimeError("连不上接口：%s" % str(e)[:160])
    try:
        data = json.loads(raw)
        text = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise RuntimeError("接口返回的内容里没有回答：" + raw[-200:])
    if not (text or "").strip():
        raise RuntimeError("接口返回了空的回答")
    return text


def _ask(engine, prompt, timeout):
    """按引擎发一句话，返回 (回答, 用的模型)。"""
    c = _conn(engine)
    model = c.get("model") or MODELS[engine]
    return _ask_http(c.get("baseUrl") or HOMES[engine], c.get("key", ""), model, prompt, timeout), model


def missing(engine):
    """还缺什么才不能用；不缺返回空字符串。"""
    if not _conn(engine).get("key"):
        return "还没填 API Key"
    return ""


def _set_tested(engine, ok, model="", error="", auth=False):
    _CFG["tested"][engine] = {"ok": bool(ok), "model": model or "", "error": (error or "")[:200],
                              "auth": bool(auth), "at": time.time()}
    _save()


def state(engine):
    """引擎现在的状态。返回 (状态码, 给用户看的一句话)。

    状态码：unset 没填 / untested 还没测 / error 连不上（含密钥不对）/ ready 已连接
    """
    lack = missing(engine)
    if lack:
        return "unset", lack
    t = _CFG["tested"].get(engine) or {}
    if not t:
        return "untested", "还没测试连接"
    if t.get("ok"):
        return "ready", "已连接 · " + (t.get("model") or "")
    return "error", (t.get("error") or "连不上：原因不明")[:60]


def test(engine):
    """发一句很短的话，确认引擎能回话。返回 (成功, 用的模型, 错误说明)。"""
    if engine not in _CFG["engines"]:
        return False, "", "没有这个引擎"
    lack = missing(engine)
    if lack:
        _set_tested(engine, False, error=lack)
        return False, "", lack
    try:
        text, model = _ask(engine, "只回复两个字母：OK。不要执行任何命令。", 120)
    except AuthError as e:
        _set_tested(engine, False, error=str(e), auth=True)
        return False, "", str(e)
    except RuntimeError as e:
        _set_tested(engine, False, error=str(e))
        return False, "", str(e)
    text = (text or "").strip()
    if not text:
        _set_tested(engine, False, model=model, error="引擎没有返回任何内容")
        return False, model, "引擎没有返回任何内容"
    if _looks_unauthorized(text[:300]):
        _set_tested(engine, False, model=model, error=text[:200], auth=True)
        return False, model, text.splitlines()[0][:200]
    _set_tested(engine, True, model=model)
    return True, model, ""


def active_engine():
    """扫描后用谁来判断：已打开并且已连接的第一个引擎；没有就返回空字符串。"""
    for e in ENGINES:
        if _CFG["engines"].get(e["id"]) and state(e["id"])[0] == "ready":
            return e["id"]
    return ""


def engines_view():
    out = []
    for e in ENGINES:
        item = dict(e)
        item["on"] = bool(_CFG["engines"].get(e["id"]))
        item["code"], item["state"] = state(e["id"])
        out.append(item)
    return out


# ---------------------------------------------------------------- 让 AI 逐项判断

def _brief(it, now):
    home = os.path.expanduser("~")
    used = it.get("lastUsed")
    days = int((now - used) / 86400) if used else None
    size = int(it.get("sizeBytes") or 0)
    return {"id": it.get("id"), "path": str(it.get("path", "")).replace(home, "~"),
            "sizeMB": round(size / 1048576, 1), "kind": it.get("kind", ""), "tier": it.get("tier", ""),
            "ruleName": it.get("category", ""), "daysSinceUsed": days}


def _judge_rows(data, asked):
    """收下 AI 的判断，并把越界的档位拉回来。"""
    by_id = {str(x["id"]): x for x in asked}
    out = {}
    for row in (data.get("items") or []) if isinstance(data, dict) else []:
        if not isinstance(row, dict):
            continue
        rid = str(row.get("id") or "")
        it = by_id.get(rid)
        tier = row.get("tier")
        if not it or tier not in TIERS:
            continue
        if it.get("protected"):
            tier = "keep"                              # 保护名单永远优先于 AI
        if tier == "primary" and it.get("kind") in ("large-file", "large-dir"):
            tier = "optional"                          # 用户自己的文件不能由 AI 直接判成可清理
        out[rid] = {"tier": tier,
                    "title": str(row.get("title") or "")[:40],
                    "reason": str(row.get("reason") or "")[:120],
                    "category": str(row.get("category") or "")[:20]}
    return out


def judge(items):
    """让已连接的引擎逐项看一遍候选清单。只读清单、只给建议。

    返回 {ok, engine, model, summary, items: {id: {tier,title,reason,category}}, error}。
    """
    engine = active_engine()
    if not engine:
        return {"ok": False, "error": "没有「已打开且已连接」的 AI 引擎", "engine": "", "items": {}}
    asked = [it for it in items if not it.get("protected")][:MAX_ASK]
    if not asked:
        return {"ok": False, "error": "没有需要 AI 判断的项", "engine": engine, "items": {}}
    now = time.time()
    prompt = PROMPT + "```json\n" + json.dumps([_brief(it, now) for it in asked], ensure_ascii=False) + "\n```"
    try:
        text, model = _ask(engine, prompt, ASK_TIMEOUT)
    except (AuthError, RuntimeError) as e:
        return {"ok": False, "error": str(e)[:200], "engine": engine, "items": {}}
    m = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    rows = _judge_rows(data, asked)
    if not rows:
        return {"ok": False, "error": "AI 没有返回可用的判断，列表仍按规则档位显示",
                "engine": engine, "items": {}}
    name = next((e["name"] for e in ENGINES if e["id"] == engine), engine)
    return {"ok": True, "engine": name, "model": model,
            "summary": str((data or {}).get("summary") or "")[:120], "items": rows,
            "count": len(asked)}
