"""帧藏路由 · 内置 Agent（对话 / 配置 / 探活）

M0 只做三件事：一条 WebSocket 通道、一份本地加密的 key、一个能真查库的搜索工具。
后面加工具、加界面指令、加桌宠情绪，都在这条通道上扩，结构不再动。
"""
import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from zc_core import *  # noqa: F401,F403

from agent import api, core, llm
from agent import secrets as store
from agent import tools as toolkit

router = APIRouter()


# ---------------------------------------------------------------- 配置
@router.get("/api/agent/config")
def agent_config():
    cfg = store.load()
    return {"provider": cfg["provider"], "model": cfg["model"],
            "base_url": cfg.get("base_url", ""),
            "has_key": bool(cfg.get("key")), "key_masked": store.masked(cfg),
            "providers": {"deepseek": "DeepSeek", "ark": "火山方舟（豆包）", "ollama": "本地 Ollama"}}


@router.post("/api/agent/config")
def agent_config_save(body: dict):
    patch = {k: body.get(k) for k in ("provider", "model", "base_url", "key", "thinking") if body.get(k) is not None}
    cfg = store.save(**patch)
    return {"ok": True, "provider": cfg["provider"], "model": cfg["model"],
            "has_key": bool(cfg.get("key")), "key_masked": store.masked(cfg)}


@router.post("/api/agent/test")
def agent_test(body: dict):
    """填了还没保存也能测：body 里带的 key/model 临时覆盖当前配置。"""
    cfg = store.load()
    for k in ("provider", "model", "base_url", "key"):
        if (body or {}).get(k):
            cfg[k] = str(body[k]).strip()
    try:
        return {"ok": True, **llm.test(cfg)}
    except llm.LLMError as e:
        return {"ok": False, "msg": str(e)}


# ---------------------------------------------------------------- 对话
@router.websocket("/ws/agent")
async def ws_agent(ws: WebSocket):
    await ws.accept()
    api.set_cookie(ws.headers.get("cookie", ""))     # 多用户模式下把会话带进内部 API 调用
    try:
        while True:
            msg = await ws.receive_json()
            if (msg or {}).get("type") != "chat":
                continue
            text = (msg.get("text") or "").strip()
            if not text:
                continue
            await ws.send_json({"type": "status", "text": "想一下…"})
            try:
                cfg = store.load()
                res = await asyncio.to_thread(core.run_turn, text, cfg)
            except core.NeedKey:
                await ws.send_json({"type": "need_key",
                                    "msg": "先去「设置 · AI 服务」填自己的 API Key"})
                continue
            except llm.LLMError as e:
                await ws.send_json({"type": "error", "msg": str(e), "emotion": "sad"})
                continue
            except Exception as e:                       # 兜底：别让一条异常把连接打死
                await ws.send_json({"type": "error", "msg": "出了点问题：%s" % (e,), "emotion": "sad"})
                continue
            await ws.send_json({"type": "done", **res})
    except WebSocketDisconnect:
        return


@router.get("/api/agent/tools")
def agent_tools():
    """给界面看"它现在会什么"，也方便你以后核对工具面。"""
    return {"tools": [{"name": t["function"]["name"], "desc": t["function"]["description"]}
                      for t in toolkit.SCHEMAS]}
