"""帧藏路由 · 站内代理（椒图资源）

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


# ---------------------------------------------------------------- 椒图根相对资源
# 椒图前端把一堆资源写成根相对地址（/assets/xxx.webp、/follow.jpg 之类），
# 而它的页面挂在 /api/proxy/jiaotu/ 下，这些请求会打到帧藏自己的根目录变成 404，
# 表现为「图片空白、logo 没了」。这里把这几条固定路径原样转给椒图上游。
_JT_ROOT = "https://www.jiaotuai.cn/"
_JT_SKIP_HEADERS = {"host", "content-length", "connection", "keep-alive",
                    "transfer-encoding", "upgrade", "proxy-connection", "te", "trailer"}


async def _jt_root_fetch(path: str, request: Request):
    url = _JT_ROOT + path.lstrip("/")
    if request.url.query:
        url += "?" + str(request.url.query)
    headers = {"User-Agent": _PROXY_UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    for k, v in request.headers.items():
        if k.lower() in _JT_SKIP_HEADERS:
            continue
        headers[k] = v
    up = await run_in_threadpool(_proxy_upstream_request, request.method, url, headers, None, "jiaotu")
    out_headers = {}
    for k, v in up.headers.items():
        if k.lower() in ("transfer-encoding", "content-length", "connection",
                         "content-encoding", "content-security-policy", "x-frame-options"):
            continue
        out_headers[k] = v

    def _iter():
        try:
            for chunk in up.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            up.close()

    return StreamingResponse(_iter(), status_code=up.status_code, headers=out_headers,
                             media_type=up.headers.get("Content-Type") or "application/octet-stream")


@router.api_route("/assets/{sub:path}", methods=["GET", "HEAD"])
async def jiaotu_root_assets(sub: str, request: Request):
    return await _jt_root_fetch("assets/" + sub, request)


@router.api_route("/follow.jpg", methods=["GET", "HEAD"])
@router.api_route("/vipprotocol.html", methods=["GET", "HEAD"])
async def jiaotu_root_file(request: Request):
    return await _jt_root_fetch(request.url.path, request)
