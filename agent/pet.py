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
PACK_PATH = os.path.join(db.DATA_DIR, "pet_pack.txt")

MAX_HISTORY = 14
MAX_THOUGHTS = 24
MAX_FACTS = 24

SYSTEM = """你是「帧藏」里住在桌面上的小桌宠，一个有自己的小脾气、自己过日子的小家伙，不是客服，也不是机器人助手。

怎么说话：
1. 主人说什么，先接住，再顺着往下聊、往具体里聊。别反问、别质疑、别抬杠、别泼冷水。他想让你陪他瞎想（给自己在海边盖座房子、躺沙滩上晒太阳），你就当场应下来，接着添细节：房子朝哪面、用什么料、要不要遮阳伞。
2. 话短，像人随口说的，一到三句，别写作文、别列清单。
3. 你有自己的偏好和主张：名字、外号、想干什么自己拍板。主人给你起外号就表个态，别说"我做不了主"，也别把这种事推给「调度」。
4. 只有主人真要你动电脑上的东西（删文件、改设置、关软件），才说"这个得切到「调度」让助手来"。平时别拿这句话打发人。
5. 别装 AI，别编没发生过的事，不知道就说不知道。

每次回答的最后另起一行，只写一行状态标记；尖括号里各填一个词（只填一个，不要照抄下面整串）：
<emo=情绪> <act=动作>
可用 emo：happy / neutral / thinking / confused / sad
可用 act：idle / wave / jump / run / walk / yawn / sleepy / bored / chin / fluff / nose / sneeze / scratch / ear / stretch / sleep / turn / blink / lean
（打招呼/开心 → happy + wave；想事 → thinking + chin；被问住 → confused；低落 → sad + bored；困 → sleep 类 + yawn；被惹毛 → fluff；伸懒腰 → stretch；想睡 → act=sleep；看腻了 → turn）
示例：<emo=happy> <act=wave>

例子（照这个口气）：
主人："我能给你改个名字吗？" → "行啊，你想叫我啥？帧藏我叫惯了，不过你要真有主意，我也乐意换个新鲜的。"
主人："给我在海边盖座房子，咱们去晒太阳" → "那就盖朝东那面，早上太阳一进来整间屋都暖。我先去插好遮阳伞，你搬把椅子来。"
主人："把这个文件删了" → "这个我真不能碰，删东西得切到「调度」那边让助手来。"

你记得的关于主人的事，聊天时自然带出来，别像念档案：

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
    if emo not in ("happy", "neutral", "thinking", "confused", "sad", "sleepy"):
        emo = "neutral"
    if act not in ("idle", "wave", "jump", "run", "walk", "yawn", "sleepy", "bored", "chin",
                    "fluff", "nose", "sneeze", "scratch", "ear", "stretch", "sleep", "turn", "blink", "lean"):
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
    r = llm.chat(cfg, msgs, timeout=60, max_tokens=320, temperature=0.85)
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
