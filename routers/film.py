"""帧藏路由 · 影视面板（B站宿主 / 红果 / 动漫页）

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


BILI_LOCK = threading.Lock()
BILI_BEAT = {k: 0.0 for k in EMBED_SITES}       # 各站点页面最近一次心跳
BILI_MODE = {k: "hidden" for k in EMBED_SITES}  # hidden / docked / float
BILI_RECT_FAIL = {k: 0.0 for k in EMBED_SITES}  # 贴位失败退避，别对着死掉的宿主每帧撞
BILI_WATCH = {}                                 # 各站点的看门狗线程


def _bili_alive(site="bili"):
    BILI_BEAT[site] = time.time()


def _bili_send_hide(site="bili"):
    """直接发 HIDE，不再先 PING（PING 超时会把收起悄悄跳过去，窗口就赖着不走）。"""
    try:
        r = _bili_cmd(site, "HIDE", 3.0)
        _bili_panel_log("[%s] HIDE -> %s" % (site, r))
        return r.startswith("OK")
    except Exception as e:
        _bili_panel_log("[%s] HIDE err %s" % (site, e.__class__.__name__))
        return False


def _bili_watch_loop(site):
    """只有「贴在板块里」这一种状态才归看门狗管：
    页面切走/刷新/关掉，心跳停了就把窗口收走；弹窗状态是用户在看，绝不自动收。"""
    while True:
        time.sleep(1.0)
        if BILI_MODE.get(site) != "docked":
            continue
        beat = BILI_BEAT.get(site) or 0.0
        if not beat or time.time() - beat < 6.0:
            continue
        if _bili_send_hide(site):
            BILI_BEAT[site] = 0.0
            BILI_MODE[site] = "hidden"
        else:
            time.sleep(2.0)


def _bili_watch_start(site="bili"):
    with BILI_LOCK:
        th = BILI_WATCH.get(site)
        if th is not None and th.is_alive():
            return
        th = threading.Thread(target=_bili_watch_loop, args=(site,), daemon=True)
        BILI_WATCH[site] = th
        th.start()


# ---- 窗口归属：同为原生客户端的动漫窗口，一次只服一个库页面 ----
# 同时开着两个库页面时，两边算出的板块矩形不一样，都发 DOCK 会把窗口来回拉，
# 看起来就是「窗口能乱跑」。谁最后点了「动漫」标签谁拥有，10 秒没动静才换人。
_ANIME_PAGE = {"cid": "", "ts": 0.0}


def _anime_claim(cid, claim):
    now = time.time()
    cur = _ANIME_PAGE.get("cid") or ""
    if claim or not cid or not cur or now - (_ANIME_PAGE.get("ts") or 0.0) > 10.0 or cid == cur:
        _ANIME_PAGE["cid"] = cid
        _ANIME_PAGE["ts"] = now
        return True
    return False


def _anime_owner_ok(cid):
    """这个页面有没有资格动动漫窗口：自己是主人，或者主人早就没动静了。"""
    cur = _ANIME_PAGE.get("cid") or ""
    idle = (time.time() - (_ANIME_PAGE.get("ts") or 0.0)) > 10.0
    return bool(not cid or not cur or cid == cur or idle)


_BILI_MARK = {"img": None, "t": 0.0}


@router.post("/api/panel/bili/mark")
def api_bili_mark(request: Request):
    """不闪校准的第一步：先把页面原样截一张存着，等会儿和刷色后的那张做差分"""
    check_auth(request)
    try:
        from PIL import ImageGrab
    except Exception:
        raise HTTPException(500, "缺少 Pillow，先装一下 pillow")
    _BILI_MARK["img"] = ImageGrab.grab(all_screens=True).convert("RGB")
    _BILI_MARK["t"] = time.time()
    return {"ok": True}


def _bili_find_rect(css_w, css_h):
    """整屏截图里找舞台，算出它在物理像素里的矩形。

    正常走差分：页面先截一张原样，再刷成和页面同色的色块（--bg）截一张，
    变化区域里「最大的一块」就是舞台 —— 肉眼看不到任何变色。
    没有前置截图时才退回按主题金找。
    """
    try:
        import ctypes
        from PIL import Image, ImageChops, ImageGrab
    except Exception:
        raise HTTPException(500, "缺少 Pillow，先装一下 pillow")
    img = ImageGrab.grab(all_screens=True).convert("RGB")
    before = _BILI_MARK["img"]
    fresh = (before is not None and before.size == img.size
             and (time.time() - _BILI_MARK["t"]) < 8.0)
    if fresh:
        # 不闪的校准：页面先截一张原样，再刷成和页面同色的色块截一张，
        # 两张做差分，变化最大的那一块就是舞台（肉眼看不到任何变色）
        _BILI_MARK["img"] = None
        d = ImageChops.difference(before, img)
        dr, dg, db = d.split()
        dm = ImageChops.lighter(ImageChops.lighter(dr, dg), db)
        mask = dm.point(lambda v: 255 if v >= 6 else 0)
    else:
        # 兜底：没有前置截图就还按主题金找
        r, g, b = img.split()
        mask = ImageChops.multiply(
            r.point(lambda v: 255 if 185 <= v <= 245 else 0),
            ImageChops.multiply(
                g.point(lambda v: 255 if 130 <= v <= 200 else 0),
                b.point(lambda v: 255 if 45 <= v <= 125 else 0)))
    # 粗网格找最大连通块，再回原图取精确边界
    step = 8
    sw, sh = max(1, img.size[0] // step), max(1, img.size[1] // step)
    small = mask.resize((sw, sh), Image.BOX).point(lambda v: 255 if v >= 165 else 0)
    px = list(small.getdata())
    seen = bytearray(sw * sh)
    best = None
    best_n = 0
    for i0 in range(sw * sh):
        if not px[i0] or seen[i0]:
            continue
        stack = [i0]
        seen[i0] = 1
        n = 0
        x0 = x1 = i0 % sw
        y0 = y1 = i0 // sw
        while stack:
            cur = stack.pop()
            n += 1
            cx = cur % sw
            cy = cur // sw
            if cx < x0: x0 = cx
            if cx > x1: x1 = cx
            if cy < y0: y0 = cy
            if cy > y1: y1 = cy
            if cx > 0:
                j = cur - 1
                if px[j] and not seen[j]: seen[j] = 1; stack.append(j)
            if cx + 1 < sw:
                j = cur + 1
                if px[j] and not seen[j]: seen[j] = 1; stack.append(j)
            if cy > 0:
                j = cur - sw
                if px[j] and not seen[j]: seen[j] = 1; stack.append(j)
            if cy + 1 < sh:
                j = cur + sw
                if px[j] and not seen[j]: seen[j] = 1; stack.append(j)
        if n > best_n:
            best_n = n
            best = (x0, y0, x1, y1)
    if not best:
        raise HTTPException(409, "屏幕上没找到对齐标记：确认页面在前台、板块没被别的窗口挡住")
    crop = mask.crop((best[0] * step, best[1] * step,
                      min(img.size[0], (best[2] + 1) * step),
                      min(img.size[1], (best[3] + 1) * step)))
    bb = crop.getbbox()
    if not bb:
        raise HTTPException(409, "屏幕上没找到对齐标记：确认页面在前台、板块没被别的窗口挡住")
    box = (best[0] * step + bb[0], best[1] * step + bb[1],
           best[0] * step + bb[2], best[1] * step + bb[3])
    w = box[2] - box[0]
    h = box[3] - box[1]
    if w < 200 or h < 120:
        raise HTTPException(409, "对齐标记太小了，先把影视板块完整露出来")
    sx = w / max(1.0, float(css_w or 0))
    sy = h / max(1.0, float(css_h or 0))
    if max(sx, sy) > 1.35 * max(1e-6, min(sx, sy)):
        raise HTTPException(409, "对齐标记比例不对，屏幕上可能还有别的同色元素")
    u = ctypes.windll.user32
    vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
    return {"x": box[0] + vx, "y": box[1] + vy, "w": w, "h": h,
            "scale": round((sx + sy) / 2.0, 4)}


class PanelBoxIn(BaseModel):
    x: float = 0
    y: float = 0
    w: float = 0
    h: float = 0
    owner: int = 0
    cid: str = ""
    claim: bool = False


@router.post("/api/panel/bili/calibrate")
def api_bili_calibrate(body: PanelBoxIn, request: Request):
    """前端把舞台刷成洋红后调这里：返回舞台在屏幕上的物理像素矩形。"""
    check_auth(request)
    return {"ok": True, "rect": _bili_find_rect(body.w, body.h)}


@router.post("/api/panel/bili/show")
def api_bili_show(body: PanelBoxIn, request: Request, site: str = "bili"):
    check_auth(request)
    cfg = _embed(site)
    if cfg.get("native") and not _anime_claim(body.cid, body.claim):
        # 别一个库页面还占着这块窗口，这次就不抢，免得两边把窗口拉来拉去
        return {"ok": True, "owned": False}
    _bili_start(site)
    x, y = int(round(body.x)), int(round(body.y))
    w, h = max(320, int(round(body.w))), max(240, int(round(body.h)))
    # 原生客户端直接传主窗口 HWND；旧浏览器模式仍由宿主按几何位置反查。
    r = _bili_cmd(site, "DOCK %d %d %d %d %d" % (x, y, w, h, int(body.owner or 0)))
    if not r.startswith("OK"):
        raise HTTPException(500, "贴位失败：%s" % r)
    BILI_MODE[site] = "docked"
    _bili_watch_start(site)
    _bili_alive(site)
    _bili_panel_log("[%s] SHOW %d,%d %dx%d" % (site, x, y, w, h))
    return {"ok": True}


@router.post("/api/panel/bili/rect")
def api_bili_rect(body: PanelBoxIn, request: Request, site: str = "bili"):
    """布局/滚动过程中的轻量贴位：只转发一条 DOCK。

    页面每帧算出来的矩形走这里，不重复走 show 那套「起进程 / 起看门狗 / 写日志」，
    否则滚动时贴片只能一秒半跳一次，看着就像跟不上页面。
    """
    check_auth(request)
    now = time.time()
    if now - BILI_RECT_FAIL.get(site, 0) < 2.0:
        return {"ok": False, "skip": True}
    x, y = int(round(body.x)), int(round(body.y))
    w, h = max(320, int(round(body.w))), max(240, int(round(body.h)))
    try:
        r = _bili_cmd(site, "DOCK %d %d %d %d %d" % (x, y, w, h, int(body.owner or 0)), 0.6)
    except Exception:
        BILI_RECT_FAIL[site] = now
        return {"ok": False}
    ok = r.startswith("OK")
    if not ok:
        BILI_RECT_FAIL[site] = now
    return {"ok": ok}


@router.post("/api/panel/bili/float")
def api_bili_float(body: PanelBoxIn, request: Request, site: str = "bili"):
    """切到别的标签时不收起，改成可拖动的画中画弹窗，继续播。"""
    check_auth(request)
    _embed(site)
    BILI_MODE[site] = "float"
    BILI_BEAT[site] = 0.0
    x, y = int(round(body.x)), int(round(body.y))
    w, h = max(320, int(round(body.w))), max(200, int(round(body.h)))
    r = "ERR no-host"
    try:
        r = _bili_cmd(site, "FLOAT %d %d %d %d" % (x, y, w, h), 3.0)
    except Exception as e:
        r = "ERR " + e.__class__.__name__
    _bili_panel_log("[%s] FLOAT -> %s" % (site, r))
    return {"ok": True, "r": r}


@router.post("/api/panel/bili/nav")
def api_bili_nav(request: Request, site: str = "bili", url: str = ""):
    """把一条地址丢给宿主窗口自己跳（B站从主界面里抛出来的顶层跳转走这里）。"""
    check_auth(request)
    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "只接受 http/https 地址")
    try:
        _bili_cmd(site, "NAV " + url, 3.0)
    except Exception:
        pass
    return {"ok": True}


@router.get("/api/panel/bili/playing")
def api_bili_playing(request: Request, site: str = "bili"):
    """窗口里是不是正在播（带进度和静音状态）：页面判断「真在看还是首页浏览」用它。"""
    check_auth(request)
    try:
        r = _bili_cmd(site, "PLAYING", 1.5)
        parts = (r or "").split()
        playing = len(parts) >= 2 and parts[1].endswith("1")
        pos = -1.0
        muted = False
        user = None                    # 宿主不报就是 None：前端退回进度判断
        if len(parts) >= 4:
            try:
                pos = float(parts[2])
            except Exception:
                pos = -1.0
            muted = parts[3] == "1"
        if len(parts) >= 5:
            user = parts[4] == "1"
        return {"playing": playing, "pos": pos, "muted": muted, "user": user}
    except Exception:
        return {"playing": False, "pos": -1.0, "muted": False, "user": None}


@router.post("/api/panel/bili/pause")
def api_bili_pause(request: Request, site: str = "bili"):
    """音乐开播时把站内播放按停。"""
    check_auth(request)
    try:
        _bili_cmd(site, "PAUSE", 3.0)
    except Exception:
        pass
    return {"ok": True}


@router.post("/api/panel/bili/beat")
def api_bili_beat(request: Request, site: str = "bili"):
    """页面每 1.5 秒报一次「我还在影视板块里」。"""
    check_auth(request)
    _bili_alive(site)
    return {"ok": True}


@router.post("/api/panel/bili/hide")
def api_bili_hide(request: Request, site: str = "bili", body: PanelBoxIn = None):
    check_auth(request)
    cfg = _embed(site)
    cid = request.query_params.get("cid") or ((body.cid if body else "") or "")
    if cfg.get("native") and not _anime_owner_ok(cid):
        # 另一个库页面（刷新/切走）在收窗口：别把用户这边正在看的动漫窗收掉
        _bili_panel_log("[%s] HIDE skip（非归属页面）" % site)
        return {"ok": True, "skip": True}
    BILI_BEAT[site] = 0.0
    BILI_MODE[site] = "hidden"
    _bili_send_hide(site)
    return {"ok": True}


@router.post("/api/panel/bili/close")
def api_bili_close(request: Request, site: str = "bili"):
    check_auth(request)
    if _bili_running(site):
        try:
            _bili_cmd(site, "CLOSE", 2.0)
        except Exception:
            pass
    return {"ok": True}


@router.get("/api/panel/bili/status")
def api_bili_status(request: Request, site: str = "bili"):
    check_auth(request)
    if not _bili_running(site):
        return {"ok": True, "running": False}
    raw = _bili_cmd(site, "STATUS")
    if not raw.startswith("OK "):
        return {"ok": True, "running": True}
    try:
        st = json.loads(raw[3:])
    except Exception:
        st = {}
    st["running"] = True
    st["ok"] = True
    return st


# 客户端内核用 --proxy-pac-url 指向这里：由我们自己决定「哪些域名直连、哪些走本机代理」，
# 不再依赖 Windows 系统代理的绕过规则（实测那条规则对内嵌页不生效，请求会被 Clash 截走）。
# 现在四个内嵌站（豆包 / 扣子 / DeepSeek / 椒图）全部直连，PAC 只负责「把系统代理按掉」，
# 免得 Clash 截走内嵌页的请求；GPT 板块下线后已经没有任何需要走代理的域名。
_ZC_PAC = """function FindProxyForURL(url, host) {
  return "DIRECT";
}
"""


@router.get("/zc.pac")
async def zc_pac():
    return Response(content=_ZC_PAC, media_type="application/x-ns-proxy-autoconfig",
                    headers={"Cache-Control": "no-store"})
