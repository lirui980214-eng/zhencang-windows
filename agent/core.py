"""一轮对话的编排：模型 → 调工具 → 回灌结果 → 再答一次。

只允许两轮，第二轮不再给工具，避免模型原地打转。
"""
import json

from . import llm, tools

SYSTEM = """你是「帧藏」里的助手，一个本机素材库的管家。

规则：
1. 只依据工具返回的数据说话，不许编造文件名、数量、标签。
2. 用户问库里有什么、找东西、问数量 → 先调工具，拿到结果再回答。
3. 中文回答，短，最多三句；条目多就列前三条再报总数。
4. 不知道就说不知道，不要猜。"""


class NeedKey(Exception):
    """没配 key：前端要引导用户去设置，而不是当成报错。"""


def _emotion(logs, error=False) -> str:
    if error:
        return "sad"
    if not logs:
        return "neutral"
    if any(l.get("count", 0) > 0 for l in logs):
        return "happy"
    return "confused"


def run_turn(text: str, cfg: dict) -> dict:
    if not (cfg.get("key") or "").strip():
        raise NeedKey()
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}]
    logs = []
    for round_no in range(2):
        r = llm.chat(cfg, msgs, tools=tools.SCHEMAS if round_no == 0 else None)
        m = (r.get("choices") or [{}])[0].get("message") or {}
        calls = m.get("tool_calls") or []
        if not calls:
            return {"text": (m.get("content") or "").strip() or "（模型没有给出回答）",
                    "emotion": _emotion(logs), "tools": logs}
        msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
        for c in calls:
            fn = (c.get("function") or {})
            name = fn.get("name") or ""
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            res = tools.run(name, args)
            logs.append({"name": name, "args": args,
                         "summary": res.get("summary", ""), "count": res.get("count", 0)})
            msgs.append({"role": "tool", "tool_call_id": c.get("id") or name,
                         "content": res.get("text") or res.get("summary") or ""})
    return {"text": "这个我还没想清楚，换个说法再试一次？",
            "emotion": _emotion(logs), "tools": logs}
