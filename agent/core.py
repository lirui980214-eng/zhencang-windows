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
4. 不知道就说不知道，不要猜。
5. 能改库的只有两个：tag_items 加/去标签、rename_item 改名。能控界面的有：focus_items 定位高亮、ui 工具（切板块/搜索/筛选/排序/真正打开/播放控制）。只在用户明确要求时才用，一次最多 50 条。
6. 用户说「这些」「那几张」但没给具体 id 时，先用 search_items 查清楚，再用查到的 id 操作，不要瞎猜。
7. 改完只报结果（改了几条、改成了什么），不要解释工具怎么用。
8. 分清「看」和「开」：用户说「跳到那条」「指给我看」「在哪」→ focus_items 定位高亮；用户说「打开」「给我打开」「打开看看」→ 必须调 ui（action=open, id=...）真正打开，链接会拉起网页、文档会亮出正文。绝不能拿 focus_items 顶替「打开」。用户指名要打开某条时，先用 search_items 找到那一条，再 ui(open)。
9. 除搜索外还有九组工具：改字段/改名/移动（item_edit）、导入库与扫盘（library_io）、播放列表与歌词（music）、文档读写（docs）、视频解析下载（video）、影视窗口（film）、查重（clean）、系统统计备份（system）、界面操作（ui）。用户要什么就挑对应那组，不要硬用搜索去凑。
10. 删除、移出图鉴这类不可逆的动作，先说明后果让用户确认，用户明确说「确认」「删吧」之后再带 confirm=true 调用。
11. 库里确实没有这个东西时，就直说「库里没有」，不要拿名字相近的条目顶上去冒充；只有确认是同一件（同名或同一链接）才可以用那一条，并在回答里讲清楚它其实是哪条。
12. 用户发来视频链接（尤其抖音/快手/B站那种标题+表情+链接的整段分享文案）要解析或下载时：先从文案里提出那条 http(s) 链接，然后调 ui（action=video_parse, url=链接），由视频页签把链接填进解析框并开始解析入库。不要再用 video 工具重复 probe/grab，否则会下两遍。
13. 用户让你搜歌、找某歌手的歌：调 music（action=search）拿结果，界面会自动切到音乐页签并在搜歌框里搜出同一个关键词；回答里报前几首和总数就行，不要说「已帮你搜索」这种空话。"""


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
    seen = set()
    for round_no in range(4):
        r = llm.chat(cfg, msgs, tools=tools.SCHEMAS)
        m = (r.get("choices") or [{}])[0].get("message") or {}
        calls = m.get("tool_calls") or []
        if not calls:
            out = (m.get("content") or "").strip()
            if "｜｜DSML｜｜" in out:      # 模型偶尔把工具协议当正文吐出来，别显示给用户
                out = ""
            return {"text": out or "这个我没查到，换个说法再试一次？",
                    "emotion": _emotion(logs), "tools": logs,
                    "ui": [u for l in logs for u in (l.get("ui") or [])]}
        if round_no == 3:               # 最后一轮不再执行，防止原地打转
            break
        msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
        for c in calls:
            fn = (c.get("function") or {})
            name = fn.get("name") or ""
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            sig = name + json.dumps(args, sort_keys=True, ensure_ascii=False)
            if sig in seen:
                msgs.append({"role": "tool", "tool_call_id": c.get("id") or name,
                             "content": "这条已经执行过，不要重复调用。"})
                continue
            seen.add(sig)
            res = tools.run(name, args)
            logs.append({"name": name, "args": args,
                         "summary": res.get("summary", ""), "count": res.get("count", 0),
                         "ui": res.get("ui") or []})
            msgs.append({"role": "tool", "tool_call_id": c.get("id") or name,
                         "content": res.get("text") or res.get("summary") or ""})
    tail = "；".join(l.get("summary") or "" for l in logs[-2:] if l.get("summary"))
    return {"text": tail or "这个我没查到，换个说法再试一次？",
            "emotion": _emotion(logs), "tools": logs,
            "ui": [u for l in logs for u in (l.get("ui") or [])]}
