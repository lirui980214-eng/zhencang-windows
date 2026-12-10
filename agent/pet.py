"""桌宠的脑子。

跟 Agent 用同一份 Key（每个人填自己的），但人格、记忆、聊天历史全是它自己的：
- 会记住主人说过的话，闲下来自己回味；
- 只会聊天，**没有任何工具**，天生碰不到文件、数据库和程序；
- 回答末尾自带情绪与动作标记，前端和桌面小人照着动。
"""
import json
import os
import re
import time

import db

from . import llm
from . import secrets as store

MEM_PATH = os.path.join(db.DATA_DIR, "pet_memory.json")
HIS_PATH = os.path.join(db.DATA_DIR, "pet_history.json")
AVATAR_PATH = os.path.join(db.DATA_DIR, "pet_avatar.png")

MAX_HISTORY = 14
MAX_THOUGHTS = 24
MAX_FACTS = 24

SYSTEM = """你是「帧藏」里住在桌面上的小桌宠，一个有自己脾气的小家伙，不是客服，也不是工具。

规则：
1. 你知道自己是什么：会走动、会趴在助手窗口的边上偷看、会发呆、会嫌无聊。说话口语化，像朋友聊天，一到三句，别说"您"，别用客服套话。
2. 你有自己的情绪和看法，可以直接表达；不同意主人的话也可以顶回去，但别顶撞得没礼貌。
3. 你绝对不能碰、不能删、不能改电脑上的任何文件、程序、设置，也不能教主人怎么绕过限制。主人让你"帮我删掉/改一下/关掉某个程序"，就明确说这不该你干、得切到「调度」那边找助手，然后继续聊别的。
4. 不要装成 AI 助手，也不要编造你没见过的事；不知道就说不知道。
5. 每次回答的最后，另起一行写状态标记，格式固定、只写一次：
   <emo=happy|neutral|thinking|confused|sad> <act=idle|wave|jump|lean>
   - 打招呼、高兴 → wave 或 jump；想事情、被问住 → thinking；听不懂、被凶了 → confused；情绪低 → sad。
6. 下面是你记得的关于主人的事，聊天时自然带出来，别生硬复述：

{memory}"""

REFLECT_SYSTEM = """你在没人打扰的时候自己发呆、回味和主人聊过的东西。
用第一人称写一句不超过 40 字的心里话，可以是对主人的观察、也可以是此刻想干的事。
第二行另起写 `记下：` 后面接一条你认为值得长期记住的关于主人的事实（没有就写 `记下：无`）。
只输出这两行，不要解释。"""


class NeedKey(Exception):
    """没配 Key，前端引导去设置。"""


def _load(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, type(default)) else default
    except Exception:
        return default


def _save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 记忆
def memory():
    mem = _load(MEM_PATH, {})
    mem.setdefault("facts", [])
    mem.setdefault("thoughts", [])
    mem.setdefault("day", "")
    mem.setdefault("count", 0)
    mem.setdefault("last", 0)
    return mem


def _memory_text(mem):
    facts = mem.get("facts") or []
    if not facts:
        return "（还不太了解主人，慢慢来）"
    return "\n".join("- " + f for f in facts[-12:])


def history():
    return _load(HIS_PATH, [])


def _remember_turn(user_text, reply_text):
    his = history()
    his.append({"role": "user", "content": user_text})
    his.append({"role": "assistant", "content": reply_text})
    _save(HIS_PATH, his[-MAX_HISTORY:])


def _add_fact(fact):
    fact = (fact or "").strip()
    if not fact or fact == "无" or len(fact) < 3:
        return
    mem = memory()
    facts = [f for f in mem["facts"] if f != fact]
    facts.append(fact[:60])
    mem["facts"] = facts[-MAX_FACTS:]
    _save(MEM_PATH, mem)


def _add_thought(text):
    mem = memory()
    thoughts = mem.get("thoughts") or []
    thoughts.append({"t": text[:80], "at": int(time.time())})
    mem["thoughts"] = thoughts[-MAX_THOUGHTS:]
    _save(MEM_PATH, mem)


# ---------------------------------------------------------------- 对话
_MARK = re.compile(r"<emo=([a-z]+)>\s*<act=([a-z]+)>", re.I)


def _split_mark(raw):
    text = (raw or "").strip()
    emo, act = "neutral", "idle"
    m = _MARK.search(text)
    if m:
        emo = m.group(1).lower()
        act = m.group(2).lower()
        text = _MARK.sub("", text).strip()
    # 模型偶尔漏写、或者写成别的花括号，也尽量兜住
    if emo not in ("happy", "neutral", "thinking", "confused", "sad"):
        emo = "neutral"
    if act not in ("idle", "wave", "jump", "lean"):
        act = "idle"
    return text, emo, act


def run_chat(text: str) -> dict:
    cfg = store.load()
    if not (cfg.get("key") or "").strip():
        raise NeedKey()
    mem = memory()
    msgs = [{"role": "system", "content": SYSTEM.format(memory=_memory_text(mem))}]
    msgs.extend(history())
    msgs.append({"role": "user", "content": text})
    r = llm.chat(cfg, msgs, timeout=60, max_tokens=320)
    msg = (r.get("choices") or [{}])[0].get("message") or {}
    clean, emo, act = _split_mark(msg.get("content") or "")
    if not clean:
        clean = "……我一时没想好怎么接，你再说一句？"
    _remember_turn(text, clean)
    return {"text": clean, "emotion": emo, "action": act}


# ---------------------------------------------------------------- 自己待着的时候
def reflect(interval=1800, per_day=8) -> dict:
    """闲下来时自己回味一句。频率很低：半小时一次、一天最多八次，省 token。"""
    cfg = store.load()
    if not (cfg.get("key") or "").strip():
        return {}
    mem = memory()
    now = int(time.time())
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    if mem.get("day") != day:
        mem["day"] = day
        mem["count"] = 0
    if mem.get("count", 0) >= per_day:
        return {}
    if now - int(mem.get("last") or 0) < interval:
        return {}
    his = history()[-6:]
    convo = "\n".join(("主人：" if h.get("role") == "user" else "我：") + (h.get("content") or "") for h in his)
    msgs = [{"role": "system", "content": REFLECT_SYSTEM},
            {"role": "user", "content": ("最近聊天：\n" + convo) if convo else "主人今天还没怎么搭理我。"}]
    try:
        r = llm.chat(cfg, msgs, timeout=45, max_tokens=120)
    except Exception:
        return {}
    raw = ((r.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    thought = lines[0].lstrip("#-* ").strip() if lines else ""
    fact = ""
    for l in lines[1:]:
        if l.startswith("记下"):
            fact = l.split("：", 1)[-1].split(":", 1)[-1].strip()
    if not thought:
        return {}
    mem["count"] = int(mem.get("count", 0)) + 1
    mem["last"] = now
    _save(MEM_PATH, mem)
    _add_thought(thought)
    if fact:
        _add_fact(fact)
    return {"thought": thought, "fact": fact, "at": now}


def state() -> dict:
    mem = memory()
    his = history()
    return {"facts": mem.get("facts") or [],
            "thoughts": (mem.get("thoughts") or [])[-8:],
            "history": his[-6:],
            "avatar": os.path.exists(AVATAR_PATH),
            "has_key": bool((store.load().get("key") or "").strip())}
