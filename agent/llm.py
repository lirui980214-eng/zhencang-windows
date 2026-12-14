"""大模型调用层：只用 OpenAI 兼容协议，换服务商就是换 base_url / model / key。

- DeepSeek 官方：        https://api.deepseek.com/v1/chat/completions
- 火山方舟（豆包）：      https://ark.cn-beijing.volces.com/api/v3/chat/completions
- 自定义 / 本地 Ollama：   http://127.0.0.1:11434/v1/chat/completions

本机是 WebView2 客户端，走系统代理容易踩坑，这里一律直连。
"""
import json
import urllib.error
import urllib.request

ENDPOINTS = {
    "deepseek": "https://api.deepseek.com/v1/chat/completions",
    "ark": "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
    "ollama": "http://127.0.0.1:11434/v1/chat/completions",
}


class LLMError(Exception):
    """带用户能看懂的中文原因，前端直接显示，不用再翻译状态码。"""


_HINTS = {
    401: "Key 不对，或者被停用了",
    402: "账号余额不足，去控制台充一下",
    403: "这个账号没有该模型的权限",
    404: "模型名不对，或者方舟里还没开通这个模型",
    429: "请求太频繁，歇几秒再试",
}

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def chat(cfg: dict, messages: list, tools=None, timeout=90, max_tokens=800, temperature=None) -> dict:
    key = (cfg.get("key") or "").strip()
    if not key:
        raise LLMError("还没配置 API Key")
    url = (cfg.get("base_url") or "").strip() or ENDPOINTS.get(cfg.get("provider"), ENDPOINTS["deepseek"])
    body = {"model": cfg.get("model") or "deepseek-flash",
            "messages": messages, "max_tokens": max_tokens, "stream": False}
    if temperature is not None:
        body["temperature"] = temperature
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    # 方舟默认开着深度思考，问一句「库里有多少」也要等十几秒；素材库这种短问答用不上，默认关掉
    if cfg.get("provider") == "ark":
        body["thinking"] = {"type": "enabled" if cfg.get("thinking") else "disabled"}
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        raw = _OPENER.open(req, timeout=timeout).read()
    except urllib.error.HTTPError as e:
        msg = _HINTS.get(e.code, "请求失败")
        try:
            detail = json.loads(e.read().decode("utf-8", "replace"))
            msg = (detail.get("error") or {}).get("message") or msg
            if e.code == 404 and detail.get("error", {}).get("code") == "ModelNotOpen":
                msg = "这个模型还没在方舟控制台开通，先去开通模型服务"
        except Exception:
            pass
        raise LLMError("%s（HTTP %s）" % (msg, e.code))
    except urllib.error.URLError as e:
        raise LLMError("连不上模型服务：%s" % (getattr(e, "reason", e),))
    return json.loads(raw.decode("utf-8"))


def test(cfg: dict, timeout=30) -> dict:
    """连通性探活：只要一次极小的请求，通了就返回模型回的字。"""
    r = chat(cfg, [{"role": "user", "content": "回一个字：好"}], timeout=timeout, max_tokens=8)
    msg = (r.get("choices") or [{}])[0].get("message") or {}
    return {"model": r.get("model"), "reply": (msg.get("content") or "")[:20]}
