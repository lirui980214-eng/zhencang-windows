"""帧藏路由 · 内置 Agent（对话 / 配置 / 探活 / 桌宠）

一条 WebSocket 通道、一份本地加密的 key、一个能真查库的搜索工具；
桌宠另有一条自己的通道与人格，互不影响。
"""
import asyncio
import io
import os

from fastapi import APIRouter, File, UploadFile, WebSocket, WebSocketDisconnect

from zc_core import *  # noqa: F401,F403

from agent import api, core, llm, pet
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


# ---------------------------------------------------------------- 桌宠
@router.get("/api/pet/state")
def pet_state():
    return pet.state()


@router.post("/api/pet/avatar")
async def pet_avatar(file: UploadFile = File(...)):
    """换形象：只认图，攒成统一规格的透明立绘，桌面小人立刻跟着变。"""
    raw = await file.read()
    if not raw:
        return {"ok": False, "msg": "没收到图片"}
    if len(raw) > 8 * 1024 * 1024:
        return {"ok": False, "msg": "图太大了，8MB 以内"}
    try:
        from PIL import Image, ImageChops, ImageFilter
        im = Image.open(io.BytesIO(raw)).convert("RGBA")
    except Exception:
        return {"ok": False, "msg": "这张图读不出来，换个 png/jpg 试试"}

    # 四角都是透明的当成已经抠好的图；否则把纯色背景按四角采样抠掉
    corners = [im.getpixel((0, 0)), im.getpixel((im.width - 1, 0)),
               im.getpixel((0, im.height - 1)), im.getpixel((im.width - 1, im.height - 1))]
    opaque = [c for c in corners if c[3] > 12]
    if opaque:
        bg = Image.new("RGB", im.size, opaque[0][:3])
        diff = ImageChops.difference(im.convert("RGB"), bg).convert("L")
        mask = diff.point(lambda v: 0 if v < 26 else 255).filter(ImageFilter.GaussianBlur(1))
        im.putalpha(mask)

    bbox = im.getbbox()
    if not bbox:
        return {"ok": False, "msg": "整张图是空白的"}
    im = im.crop(bbox)
    target_h = 512
    scale = float(target_h) / im.height
    w = max(1, int(im.width * scale))
    im = im.resize((w, target_h), Image.LANCZOS)
    canvas = Image.new("RGBA", (384, 512), (0, 0, 0, 0))
    if w > 384:
        im = im.crop(((w - 384) // 2, 0, (w + 384) // 2, target_h))
        w = 384
    canvas.alpha_composite(im, ((384 - w) // 2, 0))
    os.makedirs(os.path.dirname(pet.AVATAR_PATH), exist_ok=True)
    canvas.save(pet.AVATAR_PATH, "PNG", optimize=True)
    return {"ok": True, "size": os.path.getsize(pet.AVATAR_PATH)}


@router.post("/api/pet/avatar/reset")
def pet_avatar_reset():
    try:
        if os.path.exists(pet.AVATAR_PATH):
            os.remove(pet.AVATAR_PATH)
    except Exception:
        pass
    return {"ok": True}


# 桌宠角色包：内置几套形象，换的是长相，脑子还是同一个它
def _pet_base():
    from zc_core import db as _db
    return os.path.join(_db.WEB_DIR, "pet")


def _pet_packs():
    base = _pet_base()
    out = []
    if os.path.exists(os.path.join(base, "neutral.png")):
        out.append({"id": "", "name": "睡衣女孩", "url": "/static/pet/neutral.png"})
    pdir = os.path.join(base, "packs")
    if os.path.isdir(pdir):
        for d in sorted(os.listdir(pdir)):
            dp = os.path.join(pdir, d)
            if not (os.path.isdir(dp) and os.path.exists(os.path.join(dp, "neutral.png"))):
                continue
            name = d
            pj = os.path.join(dp, "pack.json")
            if os.path.exists(pj):
                try:
                    import json
                    with open(pj, encoding="utf-8") as fh:
                        name = json.load(fh).get("name") or d
                except Exception:
                    pass
            out.append({"id": d, "name": name, "url": "/static/pet/packs/%s/neutral.png" % d})
    return out


def _pet_pack_current():
    try:
        if os.path.exists(pet.PACK_PATH):
            with open(pet.PACK_PATH, encoding="utf-8") as fh:
                return fh.read().strip()
    except Exception:
        pass
    return ""


@router.get("/api/pet/packs")
def pet_packs():
    return {"ok": True, "current": _pet_pack_current(), "packs": _pet_packs()}


@router.post("/api/pet/pack")
def pet_pack_set(payload: dict):
    pid = str((payload or {}).get("id", "")).strip()
    if pid:
        dp = os.path.join(_pet_base(), "packs", pid)
        if not (os.path.isdir(dp) and os.path.exists(os.path.join(dp, "neutral.png"))):
            return {"ok": False, "msg": "没有这套角色"}
    os.makedirs(os.path.dirname(pet.PACK_PATH), exist_ok=True)
    with open(pet.PACK_PATH, "w", encoding="utf-8") as fh:
        fh.write(pid)
    # 选了内置角色就等于放弃自定义单图，否则那张图会盖住整套动作
    try:
        if os.path.exists(pet.AVATAR_PATH):
            os.remove(pet.AVATAR_PATH)
    except Exception:
        pass
    return {"ok": True, "current": pid}


_pet_socks = []
_pet_loop_task = None


async def _pet_reflect_loop():
    """玩家没盯着的时候它也在想事情：每 5 分钟探一次，真正频率由 reflect 自己节流。"""
    while True:
        try:
            got = await asyncio.to_thread(pet.reflect)
        except Exception:
            got = {}
        if got and got.get("thought"):
            for ws in list(_pet_socks):
                try:
                    await ws.send_json({"type": "thought", "thought": got["thought"],
                                        "at": got.get("at")})
                except Exception:
                    pass
        await asyncio.sleep(300)


def _ensure_pet_loop():
    global _pet_loop_task
    if _pet_loop_task is None or _pet_loop_task.done():
        _pet_loop_task = asyncio.create_task(_pet_reflect_loop())


@router.websocket("/ws/pet")
async def ws_pet(ws: WebSocket):
    await ws.accept()
    api.set_cookie(ws.headers.get("cookie", ""))
    _pet_socks.append(ws)
    _ensure_pet_loop()
    try:
        while True:
            msg = await ws.receive_json()
            if (msg or {}).get("type") != "chat":
                continue
            text = (msg.get("text") or "").strip()
            if not text:
                continue
            await ws.send_json({"type": "status", "text": "它想了想…"})
            try:
                res = await asyncio.to_thread(pet.run_chat, text)
            except pet.NeedKey:
                await ws.send_json({"type": "need_key",
                                    "msg": "桌宠也得有脑子：先去「设置 · AI 服务」填 API Key"})
                continue
            except llm.LLMError as e:
                await ws.send_json({"type": "error", "msg": str(e), "emotion": "sad"})
                continue
            except Exception as e:
                await ws.send_json({"type": "error", "msg": "它卡住了：%s" % (e,), "emotion": "sad"})
                continue
            await ws.send_json({"type": "done", **res})
    except WebSocketDisconnect:
        pass
    finally:
        try:
            _pet_socks.remove(ws)
        except ValueError:
            pass
