"""本机 HTTP 客户端：助手要动的东西一律走 API，和界面上点按钮走同一条路。

这样后端加接口时助手自动就有，不用再抄一份函数调用逻辑。
端口取 GALLERY_PORT（客户端 8948 / 源码 8848 或自定义）。
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

_COOKIE = {"v": ""}


def set_cookie(raw: str):
    """多用户模式下把当前会话的 Cookie 带进来，其余模式留空即可。"""
    _COOKIE["v"] = raw or ""


def base() -> str:
    return "http://127.0.0.1:%d" % int(os.environ.get("GALLERY_PORT") or 8848)


def post_form(path: str, fields: dict, timeout: int = 40):
    """少数接口吃 form-data（例如收录链接），这里单独走一条。"""
    data = urllib.parse.urlencode(fields).encode("utf-8")
    headers = {"Accept": "application/json",
               "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"}
    if _COOKIE["v"]:
        headers["Cookie"] = _COOKIE["v"]
    req = urllib.request.Request(base() + path, data=data, headers=headers, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            body = r.read()
            try:
                return json.loads(body.decode("utf-8"))
            except Exception:
                return {"raw": body[:300].decode("utf-8", "ignore")}
    except urllib.error.HTTPError as e:
        return {"_error": "HTTP %d %s" % (e.code, e.read()[:300].decode("utf-8", "ignore"))}
    except Exception as e:
        return {"_error": "%s" % e}


def call(method: str, path: str, payload=None, timeout: int = 40):
    url = base() + path
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if _COOKIE["v"]:
        headers["Cookie"] = _COOKIE["v"]
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            body = r.read()
            try:
                return json.loads(body.decode("utf-8"))
            except Exception:
                return {"raw": body[:300].decode("utf-8", "ignore")}
    except urllib.error.HTTPError as e:
        txt = e.read()[:300].decode("utf-8", "ignore")
        return {"_error": "HTTP %d %s" % (e.code, txt)}
    except Exception as e:
        return {"_error": "%s" % e}
