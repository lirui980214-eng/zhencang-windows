"""帧藏路由 · 视频解析 / 封面 / 抓取

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


FFMPEG_PATH = _ensure_ffmpeg_on_path()
import random


def _fit_name(folder, stem, ext, limit=230):
    """Windows 全路径上限 260：目录深的时候把文件名截短，别让 open() 死在最后一步。"""
    room = limit - len(os.path.join(folder, "")) - len(ext)
    return (stem or "file")[:max(16, room)] if room < len(stem) else stem

VIDEO_GRAB_DIR = UPLOAD_DIRS["video"]
VID_COVER_DIR = os.path.join(db.DATA_DIR, "vidcover")
YDL_PROXY_KEY = "ytdlp.proxy"
YDL_CK_KEY = "ytdlp.cookies"
VIDEO_JOBS = {}
VIDEO_JOBS_LOCK = threading.Lock()
VIDEO_HOST_TIMEOUT = 6

# 本机常见代理端口（Clash / v2ray / 迅雷 / SS 之类），自动探测用
_PROXY_PORTS = (7890, 7891, 7897, 10808, 10809, 1080, 1087, 8080, 8889, 20171, 33210, 4780)
_AUTO_PROXY_CACHE = {"ts": 0.0, "proxy": ""}

# 国内能直连、不用代理就通的站（先连域名做预检，省得 yt-dlp 干等几分钟）
_DOMESTIC_HOSTS = (
    "bilibili.com", "b23.tv", "douyin.com", "iesdouyin.com", "kuaishou.com",
    "ixigua.com", "xiaohongshu.com", "xhslink.com", "weibo.com", "huya.com",
    "douyu.com", "acfun.cn", "qq.com", "youku.com", "iqiyi.com", "mgtv.com",
    "bilibili.tv", "tiktok.com",
)


def _sys_proxy():
    """Windows 系统代理（系统设置 / 浏览器里开的那种），有就顺手用上。"""
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        try:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
            server = winreg.QueryValueEx(key, "ProxyServer")[0]
        finally:
            winreg.CloseKey(key)
        if not enabled or not server:
            return ""
        if "=" in server:      # http=127.0.0.1:7890;https=127.0.0.1:7890
            for part in server.split(";"):
                if part.lower().startswith("http="):
                    server = part.split("=", 1)[1]
                    break
        server = server.strip()
        if not server:
            return ""
        if not server.lower().startswith("http"):
            server = "http://" + server
        return server
    except Exception:
        return ""


def _proxy_works(proxy):
    """拿这个代理去要一个 204，能要到才算真能用（端口开着不代表是可用代理）。"""
    try:
        op = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        with op.open("http://www.gstatic.com/generate_204", timeout=3) as r:
            return r.status in (200, 204)
    except Exception:
        return False


def _auto_proxy():
    """本机常见代理端口挨个试一遍，找到能用的就自动用（60 秒内不重复探，免得每次解析都等）。"""
    now = time.time()
    if now - _AUTO_PROXY_CACHE["ts"] < 60:
        return _AUTO_PROXY_CACHE["proxy"]
    found = ""
    sys_p = _sys_proxy()
    if sys_p and _proxy_works(sys_p):
        found = sys_p
    if not found:
        for port in _PROXY_PORTS:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            except Exception:
                continue
            cand = "http://127.0.0.1:%d" % port
            if _proxy_works(cand):
                found = cand
                break
    _AUTO_PROXY_CACHE.update(ts=now, proxy=found)
    return found


_COOKIE_BORROW = {"ts": 0.0, "ok": False}


def _ensure_browser_cookies():
    """抖音 / 快手 / 小红书这类要浏览器 cookie 才肯给视频的站：没配 cookie 就自己去借一次。

    浏览器（Chrome 等）开着的时候 cookie 库被它独占，这一下借不到；等它退出之后
    下一次解析会自动借成功，用户不用点任何按钮。
    """
    if (db.get_meta(YDL_CK_KEY, "") or "").strip():
        return True
    now = time.time()
    if now - _COOKIE_BORROW["ts"] < 30:      # 借不到就别每次解析都白试一遍（浏览器退了很快会重试）
        return _COOKIE_BORROW["ok"]
    ok = False
    try:
        from yt_dlp.cookies import extract_cookies_from_browser
        for name in ("chrome", "edge", "firefox"):
            try:
                jar = extract_cookies_from_browser(name)
            except Exception:
                continue
            try:
                n = len(list(jar))
            except Exception:
                n = 0
            if not n:
                continue
            path = os.path.join(db.DATA_DIR, "cookies.txt")
            try:
                jar.save(path, ignore_discard=True, ignore_expires=False)
            except TypeError:
                jar.save(path)
            db.set_meta(YDL_CK_KEY, path)
            ok = True
            break
    except Exception:
        ok = False
    _COOKIE_BORROW.update(ts=now, ok=ok)
    return ok


def _ydl_cfg(no_auto=False):
    manual = (db.get_meta(YDL_PROXY_KEY, "") or "").strip()
    return {
        "proxy": manual,
        "auto_proxy": "" if (manual or no_auto) else _auto_proxy(),
        "cookies": (db.get_meta(YDL_CK_KEY, "") or "").strip(),
        "impersonate": YDL_IMPERSONATE,
    }


def _ydl_node():
    """yt-dlp 的 JS 挑战使用客户端内置 Node，不要求用户另外安装运行环境。"""
    cands = []
    if getattr(sys, "frozen", False):
        cands.append(os.path.join(os.path.dirname(sys.executable), "runtime", "node", "node.exe"))
    cands.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "runtime", "node", "node.exe"))
    for path in cands:
        if os.path.isfile(path):
            return path
    return shutil.which("node") or ""


def _ydl_opts(**kw):
    no_auto = bool(kw.pop("domestic", False)) or bool(kw.pop("no_auto", False))
    cfg = _ydl_cfg(no_auto=no_auto)
    opts = {
        "quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
        "socket_timeout": 15, "retries": 3, "extractor_retries": 2,
        "geo_bypass": True, "ignoreerrors": False,
        "remote_components": ["ejs:github"],
        "http_headers": {"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
    }
    node = _ydl_node()
    if node:
        opts["js_runtimes"] = {"node": {"path": node}}
    proxy = cfg["proxy"] or cfg["auto_proxy"]
    if proxy:
        opts["proxy"] = proxy
    if cfg["cookies"]:
        p = cfg["cookies"]
        if os.path.exists(p):
            opts["cookiefile"] = p
        else:
            opts["cookiesfrombrowser"] = (p,)
    if cfg["impersonate"]:
        opts["impersonate"] = cfg["impersonate"]
    if FFMPEG_PATH:
        opts["ffmpeg_location"] = FFMPEG_PATH
    opts.update(kw)
    return opts


def _ydl_used(**kw):
    """当前实际会走哪条代理（手动 > 自动探测 > 直连），给前端回显用。"""
    cfg = _ydl_cfg()
    return cfg["proxy"] or cfg["auto_proxy"] or ""


def _ydl_msg(e):
    """把 yt-dlp 那串 ERROR: [xxx] 前缀收拾成一句人话，并给出下一步该做什么。"""
    txt = str(e).replace("\n", " ").strip()
    txt = re.sub(r"^ERROR:\s*", "", txt)
    txt = re.sub(r"\s*;\s*Please report this issue.*$", "", txt)
    low = txt.lower()
    if "could not copy" in low or "cookie database" in low:
        return ("读不到浏览器的 cookie：Chrome 开着会锁住 cookie 库，先彻底关掉 Chrome 再试。"
                "当前版本不提供 cookies 配置入口，需要登录态的站点可能解析不了")
    if "fresh cookies" in low or "sign in to confirm" in low or "login required" in low \
            or "需要登录" in txt:
        return ("这个平台需要登录态（cookies）才肯给视频；当前版本不提供 cookies 配置，"
                "抖音/快手/小红书这类需登录的站点暂不支持")
    if "unsupported url" in low:
        return "这个站 yt-dlp 不认识，也找不到页面里的直链，暂时抓不了"
    if "unable to extract" in low or "no video formats" in low:
        return "站点改版了、解析规则对不上：先升级 yt-dlp（pip install -U --pre yt-dlp）再试"
    if "http error 403" in low or "403 forbidden" in low:
        return "被站点挡了（403）：多半要 Referer 或登录态，当前版本对需登录的站点支持有限"
    if "http error 429" in low or "too many requests" in low:
        return "请求太密被限流（429），等一两分钟再解析"
    if "http error 404" in low:
        return "链接指向的内容不在了（404），检查一下是不是被删了"
    if "not available in your country" in low or "geo" in low and "restrict" in low:
        return "这条有地区限制，得走对应地区的代理"
    if "drm" in low:
        return "这条是 DRM 加密的（Netflix / 部分爱奇艺腾讯会员片），拿不到可下载文件"
    if "private" in low or "unavailable" in low or "removed" in low:
        return "这条视频是私享/已删/不可见，没有 cookie 或权限就拿不到"
    if "timed out" in low or "connection" in low or "getaddrinfo" in low or "ssl" in low:
        return ("连不上这个站（超时 / DNS）：这台机器现在没有可用代理。"
                "YouTube / Vimeo / X / Instagram 这类通常要走代理；当前版本不提供代理配置入口，"
                "可先在本机把系统代理开好（程序会自动探测常见代理端口）再来")
    if "requested format is not available" in low:
        return "选的那个清晰度这条视频没有，换个档位再下"
    if isinstance(e, OSError) or "[errno" in low or "winerror" in low:
        if getattr(e, "errno", None) == 2 or "no such file or directory" in low:
            return ("写不进 素材库\\参考视频：目录不存在或没写权限（程序会自动补建，"
                    "还是失败就看看文件夹是不是只读、或路径太深超过 Windows 260 字符）")
        if getattr(e, "errno", None) == 28 or "no space" in low:
            return "磁盘满了：先清点空间再下"
        if getattr(e, "errno", None) in (13, 5) or "permission denied" in low:
            return "没有写权限：换个不设只读的位置放这个库，或用管理员开一次"
    return txt[:220]


def _sniff_page_media(url):
    """yt-dlp 认不出的站（快手、腾讯视频这些上游没有 extractor），最后一招：
    直接抓页面源码，从里面捞 mp4 / m3u8 直链。捞不到就返回空。
    """
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        })
        html = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "ignore")
    except Exception:
        return []

    cands = []
    pats = (
        r'"?(?:playUrl|play_url|mainPlayUrl|photoUrl|srcNoMark|fullUrl)"?\s*[:=]\s*"([^"]+?)"',
        r'<(?:video|source)[^>]+src="([^"]+)"',
        r'property="og:video(?::url)?"[^>]+content="([^"]+)"',
        r'(https?://[^\s"\'<>]+?\.(?:mp4|m3u8)[^\s"\'<>]*)',
    )
    for pat in pats:
        for m in re.finditer(pat, html):
            u = (m.group(1) or "").strip()
            if not re.match(r"^https?://", u):
                continue
            if not re.search(r"\.(mp4|m3u8)$|\.(mp4|m3u8)\?", u.split("#")[0], re.I):
                continue
            if u not in cands:
                cands.append(u)
    # m3u8 一般代表完整清晰度，优先；其余按长度挑一个最像成片的
    cands.sort(key=lambda u: (0 if ".m3u8" in u else 1, -len(u)))
    return cands[:6]


def _sniff_meta(url):
    """兜底抓取时顺手拿个标题和封面，好在结果行上有东西可看。"""
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
            "Accept-Language": "zh-CN,zh;q=0.9",
        })
        html = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "ignore")
    except Exception:
        return "", ""
    title = ""
    m = re.search(r'property="og:title"[^>]+content="([^"]+)"', html) or \
        re.search(r"<title[^>]*>(.*?)</title>", html, re.S)
    if m:
        title = re.sub(r"\s+", " ", m.group(1)).strip()[:80]
    thumb = ""
    m = re.search(r'property="og:image"[^>]+content="([^"]+)"', html)
    if m:
        thumb = m.group(1)
    return title, thumb


def _is_domestic(url):
    """国内站判定：这类站直连就行，不必去探本机代理，也别套 Chrome 指纹。"""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except Exception:
        host = ""
    return any(host == h or host.endswith("." + h) for h in _DOMESTIC_HOSTS)


# yt-dlp 解析结果缓存：同一条链接 3 分钟内再解析（比如解析完马上自动下载）不用重跑一遍
_YDL_INFO_CACHE = {}
_YDL_INFO_TTL = 180


def _info_cache_get(url):
    v = _YDL_INFO_CACHE.get(url)
    if v and (time.time() - v[0]) < _YDL_INFO_TTL:
        return v[1]
    return None


def _info_cache_put(url, info):
    try:
        if info:
            _YDL_INFO_CACHE[url] = (time.time(), info)
    except Exception:
        pass


_YDL_FMT_CACHE = {}          # (url, 档位表达式) → (时间, info)，给下载那一步复用解析结果


def _extract_info(url, **kw):
    """解析一次拿信息，两种请求模式都试。

    国内站（B站/抖音/快手…）先按原味 UA 走，它们反而认这个；
    国外站先上 Chrome 指纹，那边更容易被 TLS 指纹挡。
    哪条通就走哪条，不用白等一次超时。
    """
    hit = _info_cache_get(url)
    if hit:
        return hit, None
    domestic = _is_domestic(url)
    order = [None]
    if YDL_IMPERSONATE and not domestic:
        order = [YDL_IMPERSONATE, None]
    # 国内站不试 Chrome 指纹：B站/抖音 反而对 curl_cffi 那套指纹回 412 / 空，白等一轮
    last = None
    for imp in order:
        opts = _ydl_opts(skip_download=True, check_formats=False, playlistend=1,
                         domestic=domestic, **kw)
        opts.pop("impersonate", None)
        if imp:
            opts["impersonate"] = imp
        try:
            with yt_dlp.YoutubeDL(opts) as y:
                info = y.extract_info(url, download=False)
            if info:
                _info_cache_put(url, info)
                return info, imp
        except Exception as e:
            # 指纹那一路失败时消息常常是空的，别拿空消息把前一条有用的覆盖掉
            if str(e).strip() or last is None:
                last = e
    raise last if last else RuntimeError("没解析出东西")


def _host_reachable(url):
    """连一下域名看通不通。配了代理就直接放过，让 yt-dlp 走代理去试。"""
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except Exception:
        host = ""
    if not host:
        return False, "这串不像一个网址"
    if _ydl_used():
        # 手动填的或自动探到本机代理都算「配了代理」，直连 socket 探不通是正常的，
        # 直接交给 yt-dlp 走代理去试（以前只认手动代理，自动探到 10808 也不放行，
        # 结果 YouTube 链接一律在探测这一关被 502 拦掉）
        return True, ""
    if any(host == h or host.endswith("." + h) for h in _DOMESTIC_HOSTS):
        quick = True
    else:
        quick = False
    try:
        socket.create_connection((host, 443), timeout=VIDEO_HOST_TIMEOUT).close()
        return True, ""
    except Exception as e:
        if quick:
            return False, "连不上 %s（%s），检查一下网络" % (host, e.__class__.__name__)
        return False, ("连不上 %s。这台机器现在没有可用代理——把机场（Clash / V2Ray 之类）"
                       "开起来就行，本库会自己认出来，不用填地址") % host


_SNAPTIK_HINTS = ("douyin", "iesdouyin", "tiktok")
_SNAP_CACHE = {}          # url -> (时间戳, 结果)，同一链接短时间别再打人家接口
_SNAP_TTL = 300.0
# 解析出来的第三方直链 -> 标题，入库时按链接找回名字（直链本身带不出标题）
_DIRECT_CACHE = {}


def _snaptik_once(url, timeout, proxy=""):
    body = json.dumps({"url": url}).encode()
    req = urllib.request.Request(
        "https://snaptik.fi/api/tiktok", data=body,
        headers={"Content-Type": "application/json", "User-Agent": _SNAPTIK_UA,
                 "Referer": "https://snaptik.fi/zh", "Origin": "https://snaptik.fi"})
    if proxy:
        op = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        with op.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _snaptik_extract(url):
    """抖音 / TikTok：走 SnapTik 的解析接口拿无水印直链。

    本库 yt-dlp 解抖音现在必须借浏览器 cookie，借不到就整条废；SnapTik 这条
    几秒出结果，不用 cookie、不用代理。它自己偶尔抽风超时，所以同一条链接
    缓存 5 分钟，且第一次没回就再给一次机会。
    """
    now = time.time()
    hit = _SNAP_CACHE.get(url)
    if hit and now - hit[0] < _SNAP_TTL:
        return dict(hit[1])
    proxy = _auto_proxy()
    d, last = None, ""
    # 这条链路的毛病是 TLS 握手随机卡死：卡住的那次要等十几秒才报错，但换一条
    # 连接往往两三秒就通了。所以并发几路同时打，谁先回来用谁，不在一条线上死等。
    for n, tmo in ((3, 4), (2, 7)):
        futs = []
        pool = ThreadPoolExecutor(max_workers=n)
        try:
            for _ in range(n):
                futs.append(pool.submit(_snaptik_once, url, tmo, proxy))
            for f in as_completed(futs, timeout=tmo * 2 + 2):
                try:
                    d = f.result()
                    break
                except Exception as e:
                    last = "%s %s" % (type(e).__name__, str(e)[:60])
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        if d is not None:
            break
        time.sleep(0.3)
    if d is None:
        raise RuntimeError("SnapTik 没回应：" + last)
    dl = d.get("download_link") or {}
    link = (dl.get("no_watermark") or dl.get("watermark") or "").strip()
    if not link:
        raise RuntimeError("SnapTik 没给下载地址（status=%s）" % (d.get("status") or "?"))
    dur = d.get("duration") or 0
    if dur and dur > 3600:          # 它给的是毫秒
        dur = round(dur / 1000.0, 1)
    out = {
        "title": d.get("title") or d.get("description") or "",
        "id": str((d.get("statistics") or {}).get("aweme_id") or ""),
        "uploader": d.get("artist") or (d.get("author") or {}).get("nickname") or "",
        "duration": dur,
        "thumbnail": d.get("cover") or "",
        "webpage_url": link,
        "source_page": url,
        "extractor": "SnapTik 解析",
        "heights": [],
        "live": False,
        "impersonate": "off",
        "proxy": "",
        "fallback": True,
    }
    _SNAP_CACHE[url] = (time.time(), out)
    _DIRECT_CACHE[link] = {"title": out.get("title") or "", "id": out.get("id") or "",
                           "source": url}
    return dict(out)


# ---------------------------------------------------------------- 效率坊（xiaolvfang）
# 第三方在线解析：抖音/快手这类短链它直接给无水印原画直链（实测 1080p），
# 不用登录、不用代理。网页端有一套挑战签名，这里按同样算法在后台算。
_XLF_BASE = "https://www.xiaolvfang.com"
_XLF_UA = _SNAPTIK_UA
_XLF_FP = "zh-CN|480|1536x864|Win32"
_XLF_LOCK = threading.Lock()
_XLF_STATE = {"s": None, "ts": 0.0}
_XLF_TTL = 600.0


def _xlf_headers(session):
    import hashlib
    import hmac
    ch = session.cookies.get("anti_scrape_challenge") or ""
    tok = hmac.new(ch.encode(), (ch + "|" + _XLF_FP).encode(), hashlib.sha256).hexdigest() if ch else ""
    return {
        "X-CSRF-Token": session.cookies.get("csrf_token") or "",
        "X-Anti-Scrape-Token": tok,
        "X-Anti-Scrape-Fingerprint": _XLF_FP,
        "X-Anti-Scrape-PoW": "",
        "timestamg": str(int(time.time() * 1000)),
        "Referer": _XLF_BASE + "/",
        "Origin": _XLF_BASE,
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
    }


def _xlf_session():
    from curl_cffi import requests as cffi_requests
    with _XLF_LOCK:
        s = _XLF_STATE["s"]
        if s is not None and time.time() - _XLF_STATE["ts"] < _XLF_TTL:
            return s
        s = cffi_requests.Session(impersonate="chrome")
        s.headers.update({
            "User-Agent": _XLF_UA,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
        })
        s.get(_XLF_BASE + "/", timeout=20)
        _XLF_STATE.update(s=s, ts=time.time())
        return s


def _xlf_post(session, url):
    body = {"url": url}
    r = session.post(_XLF_BASE + "/api/url/parse", json=body,
                     headers=_xlf_headers(session), timeout=45)
    if r.status_code == 403:
        # 挑战过期：刷新后按网页端同样流程重试一次
        try:
            session.get(_XLF_BASE + "/api/url/challenge", timeout=15)
        except Exception:
            pass
        r = session.post(_XLF_BASE + "/api/url/parse", json=body,
                         headers=_xlf_headers(session), timeout=45)
    if r.status_code != 200:
        raise RuntimeError("效率坊没接上（HTTP %s）" % r.status_code)
    d = r.json()
    if int(d.get("status") or 0) != 200:
        raise RuntimeError("效率坊：%s" % str(d.get("message") or "解析失败")[:60])
    return d.get("data") or {}


def _xiaolvfang_extract(url):
    """效率坊直链：先到先用，画质由它给的原画直链决定。"""
    session = _xlf_session()
    try:
        data = _xlf_post(session, url)
    except Exception:
        # 会话失效就换一条新会话再试一次
        with _XLF_LOCK:
            _XLF_STATE.update(s=None, ts=0.0)
        data = _xlf_post(_xlf_session(), url)
    link = (data.get("video_url") or "").strip()
    if not link:
        raise RuntimeError("效率坊没给下载地址")
    title = (data.get("title") or data.get("description") or "").strip()
    title = re.sub(r"\s+", " ", title)[:120]
    out = {
        "title": title,
        "id": "",
        "uploader": "",
        "duration": int(data.get("duration") or 0),
        "thumbnail": data.get("thumbnail") or data.get("cover") or "",
        "webpage_url": link,
        "source_page": url,
        "extractor": "效率坊解析",
        "heights": [],
        "live": False,
        "impersonate": "off",
        "proxy": "",
        "fallback": True,
        "fallback_note": "效率坊给的是无水印原画直链，直接入库。",
    }
    _DIRECT_CACHE[link] = {"title": title, "id": "", "source": url}
    return out


# ---------------------------------------------------------------- 抖音官方最高码率
# 融入开源项目 video-parser 的做法：aweme/detail 接口 + a_bogus 签名，取 bit_rate[0]，
# 也就是该视频真正最高的一档（第三方解析有时只给标清）。需要浏览器里的抖音登录态。
def _node_bin():
    cands = []
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
        cands.append(os.path.join(base, "runtime", "node", "node.exe"))
        cands.append(os.path.join(getattr(sys, "_MEIPASS", ""), "runtime", "node", "node.exe"))
    cands.append(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "runtime", "node", "node.exe"))
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return shutil.which("node") or ""


def _cookie_header(path):
    """把 yt-dlp 的 cookies.txt 里某个域名的 cookie 拼回请求头。"""
    pairs = []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("#") or not line.strip():
                    continue
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 7 and "douyin" in parts[0]:
                    pairs.append(parts[5] + "=" + parts[6])
    except Exception:
        return ""
    return "; ".join(pairs)


def _short_to_aweme(url, session):
    m = re.search(r"/(?:video|note)/(\d{10,})", url)
    if m:
        return m.group(1)
    r = session.get(url, timeout=20, allow_redirects=True)
    m = re.search(r"/(?:video|note)/(\d{10,})", r.url)
    if m:
        return m.group(1)
    m = re.search(r'"aweme_id":"(\d{10,})"', r.text or "")
    return m.group(1) if m else ""


def _douyin_detail_extract(url):
    """抖音官方 detail 接口：能拿到 bit_rate 里最高的一档（无水印直链）。"""
    node = _node_bin()
    sign_js = os.path.join(_tool_dir("douyin"), "sign.js")
    ck_file = (db.get_meta(YDL_CK_KEY, "") or "").strip()
    if not node or not os.path.isfile(sign_js):
        raise RuntimeError("缺少签名组件")
    if not ck_file or not os.path.isfile(ck_file):
        raise RuntimeError("还没有抖音登录态")
    cookie = _cookie_header(ck_file)
    if "UIFID" not in cookie and "ttwid" not in cookie:
        raise RuntimeError("浏览器里没有抖音 cookie")

    from curl_cffi import requests as cffi_requests
    s = cffi_requests.Session(impersonate="chrome")
    aweme_id = _short_to_aweme(url, s)
    if not aweme_id:
        raise RuntimeError("认不出视频 ID")

    ua = _SNAPTIK_UA
    base = "ABCDEFGHIGKLMNOPQRSTUVWXYZabcdefghigklmnopqrstuvwxyz0123456789="
    ms = "".join(base[random.randint(0, len(base) - 1)] for _ in range(107))
    query = (
        "device_platform=webapp&aid=6383&channel=channel_pc_web&aweme_id=%s"
        "&update_version_code=170400&pc_client_type=1&version_code=190500"
        "&version_name=19.5.0&cookie_enabled=true&screen_width=1536&screen_height=864"
        "&browser_language=zh-CN&browser_platform=Win32&browser_name=Chrome"
        "&browser_version=127.0.0.0&browser_online=true&engine_name=Blink"
        "&engine_version=127.0.0.0&os_name=Windows&os_version=10&cpu_core_num=8"
        "&device_memory=8&platform=PC&downlink=1.25&effective_type=4g"
        "&round_trip_time=50&webid=7307457174287205926&msToken=%s"
    ) % (aweme_id, ms)
    out = subprocess.run([node, sign_js, query, ua], capture_output=True,
                         text=True, timeout=25)
    abogus = (out.stdout or "").strip()
    if not abogus:
        raise RuntimeError("签名没算出来")

    api = ("https://www.douyin.com/aweme/v1/web/aweme/detail/?" + query +
           "&a_bogus=" + urllib.parse.quote(abogus))
    r = s.get(api, timeout=25, headers={
        "User-Agent": ua,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": "https://www.douyin.com/video/%s" % aweme_id,
        "Cookie": cookie,
    })
    if r.status_code != 200:
        raise RuntimeError("抖音接口 %s" % r.status_code)
    d = r.json()
    detail = d.get("aweme_detail") or {}
    video = detail.get("video") or {}
    best = ""
    br = video.get("bit_rate") or []
    for item in br:
        urls = ((item.get("play_addr") or {}).get("url_list") or [])
        if urls:
            best = urls[0]
            break
    if not best:
        urls = (video.get("play_addr") or {}).get("url_list") or []
        best = urls[0] if urls else ""
    if not best:
        raise RuntimeError("接口没给播放地址")
    title = re.sub(r"\s+", " ", (detail.get("desc") or "")).strip()[:120]
    out_item = {
        "title": title,
        "id": aweme_id,
        "uploader": ((detail.get("author") or {}).get("nickname") or ""),
        "duration": int((video.get("duration") or 0) / 1000) or 0,
        "thumbnail": (((video.get("cover") or {}).get("url_list") or [""])[0]),
        "webpage_url": best,
        "source_page": url,
        "extractor": "抖音官方（最高码率）",
        "heights": [int((br[0].get("play_addr") or {}).get("height") or 0)] if br else [],
        "live": False,
        "impersonate": "off",
        "proxy": "",
        "fallback": True,
        "fallback_note": "官方 detail 接口返回的最高码率档。",
    }
    _DIRECT_CACHE[best] = {"title": title, "id": aweme_id, "source": url}
    return out_item


# ---------------------------------------------------------------- 星之阁（xingzhige）
# 免登录解析抖音，直接给抖音自家 CDN 的地址；再借播放接口把清晰度抬到 1080p。
# SnapTik 给的是它自己的中转口，实测只有几十 KB/s（9 分钟的视频要下半小时），
# 这里拿到的直链下载速度和网页上直接「另存为」一个水平（十几 MB/s）。
_XZG_API = "https://api.xingzhige.com/API/douyin/"
_XZG_CACHE = {}
_XZG_TTL = 300.0


def _xzg_best_link(item):
    """从接口给的播放地址里抠出 video_id，改用抖音播放接口要 1080p。"""
    ury = (item.get("ury") or item.get("url") or "")
    fallback = (item.get("url") or "").strip()
    m = re.search(r"video_id=([^&]+)", ury)
    if not m:
        return fallback
    vid = m.group(1)
    for ratio in ("1080p", "720p"):
        cand = ("https://api-play-hl.amemv.com/aweme/v1/play/?video_id=%s&line=0"
                "&ratio=%s&watermark=0&improve_bitrate=1" % (vid, ratio))
        try:
            req = urllib.request.Request(cand, headers={"User-Agent": _SNAPTIK_UA})
            with urllib.request.urlopen(req, timeout=8) as r:
                if int(r.headers.get("Content-Length") or 0) > 1024:
                    return cand
        except Exception:
            continue
    return fallback


def _xingzhige_extract(url):
    now = time.time()
    hit = _XZG_CACHE.get(url)
    if hit and now - hit[0] < _XZG_TTL:
        return dict(hit[1])
    api = _XZG_API + "?url=" + urllib.parse.quote(url, safe="")
    req = urllib.request.Request(api, headers={
        "User-Agent": _SNAPTIK_UA, "Referer": "https://api.xingzhige.com/"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    if int(d.get("code") or 0) != 0:
        raise RuntimeError("星之阁：%s" % str(d.get("msg") or "解析失败")[:40])
    data = d.get("data") or {}
    item = data.get("item") or {}
    link = _xzg_best_link(item)
    if not link:
        raise RuntimeError("星之阁没给下载地址")
    # 记下 video_id：入库时按用户选的档位重建链接（1080p/720p/540p 同一套接口）
    ury = (item.get("ury") or "")
    m = re.search(r"video_id=([^&]+)", ury)
    vid = m.group(1) if m else ""
    hs = []
    if vid:
        _PLAY_CACHE[link] = {"vid": vid}
        for ratio, h in (("1080p", 1080), ("720p", 720), ("540p", 540)):
            u = _PLAY_BASE % (vid, ratio)
            try:
                n, _r = _dl_size(u, _dl_headers(u), timeout=6)
                if n > 1024:
                    hs.append(h)
            except Exception:
                continue
    title = re.sub(r"\s+", " ", (item.get("title") or "")).strip()[:120]
    out = {
        "title": title,
        "id": str((data.get("jx") or {}).get("item_id") or ""),
        "uploader": ((data.get("author") or {}).get("name") or ""),
        "duration": int(float(item.get("duration") or 0)),
        "thumbnail": item.get("cover") or "",
        "webpage_url": link,
        "source_page": url,
        "extractor": "星之阁解析",
        "heights": hs or [1080, 720],
        "live": False,
        "impersonate": "off",
        "proxy": "",
        "fallback": True,
        "fallback_note": "抖音自家 CDN 直链，下载速度最快。",
    }
    _XZG_CACHE[url] = (time.time(), dict(out))
    _DIRECT_CACHE[link] = {"title": title, "id": out["id"], "source": url}
    return dict(out)


def _fmt_heights(info):
    hs = set()
    for f in (info.get("formats") or []):
        h = f.get("height")
        if h and f.get("vcodec") not in (None, "none"):
            hs.add(int(h))
    return sorted(hs, reverse=True)


def _fmt_expr(max_h):
    if max_h and int(max_h) > 0:
        h = int(max_h)
        return ("bv*[height<=%d]+ba/b[height<=%d]/b" % (h, h), h)
    return ("bv*+ba/b", 0)


class VideoLinkIn(BaseModel):
    url: str


class VideoCfgIn(BaseModel):
    proxy: Optional[str] = None
    cookies: Optional[str] = None


class VideoGrabIn(BaseModel):
    url: str
    height: int = 0
    type: str = ""


@router.get("/api/video/ytdlp")
def api_video_ytdlp(request: Request):
    """这个能力现在能不能用、版本号、ffmpeg 在不在、当前代理 / cookies 配置。"""
    check_auth(request)
    cfg = _ydl_cfg()
    return {"ok": YTDLP_OK, "version": YTDLP_VER,
            "ffmpeg": bool(shutil.which("ffmpeg") or FFMPEG_PATH),
            "impersonate": cfg["impersonate"] or "",
            "proxy": cfg["proxy"], "auto_proxy": cfg["auto_proxy"],
            "proxy_active": cfg["proxy"] or cfg["auto_proxy"],
            "cookies": cfg["cookies"],
            "dir": str(VIDEO_GRAB_DIR), "jobs": len(VIDEO_JOBS)}


@router.post("/api/video/ytdlp")
def api_video_ytdlp_set(body: VideoCfgIn, request: Request):
    check_auth(request)
    if body.proxy is not None:
        db.set_meta(YDL_PROXY_KEY, (body.proxy or "").strip())
    if body.cookies is not None:
        db.set_meta(YDL_CK_KEY, (body.cookies or "").strip())
    cfg = _ydl_cfg()
    return {"ok": True, "proxy": cfg["proxy"], "cookies": cfg["cookies"]}


@router.get("/api/video/cover")
def api_video_cover(url: str, request: Request):
    """代为抓取平台封面（B站这类图有 Referer 防盗链，浏览器直连会 403）。"""
    check_auth(request)
    if not re.match(r"^https?://", url or ""):
        raise HTTPException(400, "封面地址不对")
    os.makedirs(VID_COVER_DIR, exist_ok=True)
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
    path = os.path.join(VID_COVER_DIR, key + ".img")
    if not os.path.exists(path) or os.path.getsize(path) < 1024:
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": MUSIC_HDR["User-Agent"],
                "Referer": "https://www.bilibili.com/",
                "Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
            })
            proxy = _ydl_used()
            if proxy:
                # YouTube 这类封面在国内要过代理，跟解析用同一条
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
                resp = opener.open(req, timeout=20)
            else:
                resp = urllib.request.urlopen(req, timeout=15)
            with resp, open(path, "wb") as f:
                f.write(resp.read())
        except Exception as e:
            raise HTTPException(502, "封面抓不到：%s" % e.__class__.__name__)
    media = "image/jpeg"
    return FileResponse(path, media_type=media)


def _video_probe_log(url, result):
    """把每次解析的链接和结果记一行，出了「跑不通」能直接查到是哪条、错在哪。"""
    try:
        p = os.path.join(db.DATA_DIR, "video_probe.log")
        line = "%s\t%s\t%s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                 url, (result or "")[:400])
        with open(p, "a", encoding="utf-8") as f:
            f.write(line)
        if os.path.getsize(p) > 512 * 1024:      # 别无限长
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                keep = f.readlines()[-500:]
            with open(p, "w", encoding="utf-8") as f:
                f.writelines(keep)
    except Exception:
        pass


@router.post("/api/video/probe")
def api_video_probe(body: VideoLinkIn, request: Request):
    """解析链接：拿标题 / UP 主 / 时长 / 封面 / 可选清晰度，不下载。"""
    check_auth(request)
    if not YTDLP_OK:
        raise HTTPException(500, "这台机器没装 yt-dlp（pip install yt-dlp）")
    url = (body.url or "").strip()
    if not re.match(r"^https?://", url):
        raise HTTPException(400, "请粘贴完整的 http(s) 视频链接")
    ok, msg = _host_reachable(url)
    if not ok:
        _video_probe_log(url, "连不上：" + msg)
        raise HTTPException(502, msg)
    low_u = url.lower()
    snap_net = False
    # 需要登录态的站，先把浏览器 cookie 借来给 yt-dlp 用（借不到就算了，
    # 效率坊/SnapTik 那两路不依赖 cookie，会和 yt-dlp 同时跑）
    if any(k in low_u for k in ("douyin", "iesdouyin", "kuaishou", "xiaohongshu",
                                "xhslink", "tiktok", "weibo")):
        _ensure_browser_cookies()
    info, imp = None, None

    # 几套解析办法一起上：谁先解出来就用谁，界面只显示解出来的那一个。
    # 全都在后台跑，用户那边只会看到「解析中」和最后的结果。
    plans = [("默认", {})]
    low_url = url.lower()
    root = re.match(r"^https?://[^/]+", url)
    root = root.group(0) if root else ""
    if "youtube.com" in low_url or "youtu.be" in low_url:
        plans.append(("Android 客户端",
                      {"extractor_args": {"youtube": {"player_client": ["android", "web_safari"]}}}))
        plans.append(("iOS 客户端",
                      {"extractor_args": {"youtube": {"player_client": ["ios", "web_safari"]}}}))
    elif _is_domestic(url):
        # 国内站只带一个「像人」的头：桌面 Chrome UA + 本站 Referer。
        # B站 见到光秃秃的请求（无 Referer / UA 不像浏览器）会直接 412，
        # 同一台机器上命令行单发能过、接口三路并发就全挂，差别就在这些头上。
        hdr = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/124.0.0.0 Safari/537.36"),
               "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
               "Referer": (root + "/") if root else "https://" }
        plans = [("直连", {"no_auto": True, "http_headers": hdr}),
                 ("走代理", {"http_headers": hdr})]
    else:
        plans.append(("直连不走代理", {"no_auto": True}))
        plans.append(("换 UA 重试", {"http_headers": {
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                          "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
        }}))

    # 所有解析通道同时开跑，谁先出结果用谁：
    #   1) 效率坊（xiaolvfang）—— 短链免登录直接给无水印原画直链
    #   2) SnapTik —— 抖音 / TikTok 兜底
    #   3) yt-dlp 计划组 —— 档位最全，有登录态时能挑真正最高画质
    # 不同通道之间并行；同一站点内部仍一路一路来（并发抓同一页会被 412 挡）。
    alts = []
    # 抖音先试官方 detail（最高码率），没登录态会秒失败，交给下面两路
    if "douyin" in low_u or "iesdouyin" in low_u:
        alts.append(("抖音官方", _douyin_detail_extract))
        # 星之阁免登录直链：拿的是抖音自家 CDN，下载快得多
        alts.append(("星之阁", _xingzhige_extract))
    alts.append(("效率坊", _xiaolvfang_extract))
    if any(k in low_u for k in _SNAPTIK_HINTS):
        alts.append(("SnapTik", _snaptik_extract))

    def _run_alts():
        notes = []
        for name, fn in alts:
            try:
                return name, fn(url)
            except Exception as e:
                notes.append("%s：%s" % (name, str(e)[:80]))
        return "", notes

    def _run_plans():
        for name, p in plans:
            try:
                return _extract_info(url, **p)
            except Exception as e:
                fails.append("%s：%s" % (name, re.sub(
                    r"^ERROR:\s*", "", str(e).replace("\n", " ").strip())[:90]))
        return None, None

    fails = []
    result = None
    # 通道按「画质」排优先级，不是按「谁先回」：SnapTik 最快，但它给的是自己的
    # 中转口（几十 KB/s、而且只有一档画质），星之阁慢一两秒却是抖音 CDN 直链、
    # 1080p 原画、能 8 路并发。以前按先到先用，等于每次都被最快那条拖成龟速。
    _PRIO = {"抖音官方": 3, "星之阁": 2, "效率坊": 1, "SnapTik": 0}
    prio_val = -1
    pool = ThreadPoolExecutor(max_workers=1 + len(alts) + 1)
    try:
        fut_plan = pool.submit(_run_plans)
        alt_futs = {pool.submit(fn, url): name for name, fn in alts}
        deadline = time.time() + 95
        # 高优先级通道的宽限窗口：抖音官方没登录会秒挂，星之阁一般 2~4 秒回，
        # 给它 8 秒；窗口内它回来了就用它，没回来才退到手里已有的那条。
        grace = time.time() + 8.0
        plan_done = False
        while time.time() < deadline and (alt_futs or not plan_done):
            for f in list(alt_futs):
                if not f.done():
                    continue
                alt_name = alt_futs.pop(f)
                try:
                    alt_val = f.result()
                except Exception as e:
                    fails.append("%s：%s" % (alt_name, str(e)[:80]))
                    continue
                p = _PRIO.get(alt_name, 0)
                if alt_val and p >= prio_val:
                    result, prio_val = alt_val, p
            if result is not None and prio_val >= 2:
                break                     # 官方 / 星之阁到手，不再等中转
            if result is not None and time.time() > grace:
                break                     # 好通道没等到，用现有的，别让用户干等
            if not plan_done and fut_plan.done():
                plan_done = True
                try:
                    got_info, got_imp = fut_plan.result()
                except Exception:
                    got_info, got_imp = None, None
                if got_info and result is None:
                    info, imp = got_info, got_imp   # yt-dlp 拿到就是带多档清晰度的
                    break
            time.sleep(0.12)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if result is not None:
        _video_probe_log(url, "成功（%s）：%s" % (
            result.get("extractor") or "直链", (result.get("title") or "")[:40]))
        return result

    # 用户能看到的只有一句话。几路是怎么挂的、挂了什么，全丢到日志里，
    # 界面上绝不出现「试了 N 路」这种内部过程，也不提早已删掉的 cookies 入口。
    raw = " ".join((f.split("：", 1)[-1] if "：" in f else f) for f in fails).lower()
    # 先判「这条内容本身没了」，再判登录：不存在的 ID 也会被 yt-dlp 报成
    # "sign in to confirm" 之类，顺序反了就会把死链说成「要登录」
    if ("404" in raw or "not found" in raw or "removed" in raw
            or "不存在" in raw or "已删除" in raw
            or "incomplete youtube id" in raw or "does not exist" in raw
            or "video is unavailable" in raw or "video unavailable" in raw
            or "unavailable" in raw or "unplayable" in raw):
        why = "链接指向的内容不在了"
    elif ("cookie" in raw or "login" in raw or "sign in" in raw
            or "帐号" in raw or "登录" in raw):
        # 抖音这类：旁路解析没接上时，真正缺的是浏览器登录态，先解决它才能出最高画质
        why = ("这个平台的视频要浏览器里的登录态。把浏览器完全退出（连托盘图标一起退），"
               "再点一次解析，后台会自己去借，不用点别的按钮")
    elif snap_net:
        # 国内站本来就不用机场，别在这儿提代理，只让用户再点一次
        why = ("解析通道刚才没接上，再点一次解析就好" if _is_domestic(url)
               else "连不上这个平台，把机场（Clash / V2Ray 之类）开起来再解析")
    elif "private" in raw or "限制" in raw:
        why = "这是私有或被限制的视频"
    elif ("timed out" in raw or "timeout" in raw or "connection" in raw
          or "超时" in raw or "连接" in raw):
        why = "连不上这个平台，网络或代理挡着了"
    else:
        why = "这个链接解析不出来，换个链接试试"
    tried_note = why
    _video_probe_log(url, "失败详情：%s" % ("；".join(fails)[:200] or "无"))

    if not info:
        # 上游（yt-dlp）认不出这个站时，别直接判死：抓页面源码捞直链兜底
        cands = _sniff_page_media(url)
        if not cands:
            _video_probe_log(url, "失败：" + (tried_note or "没解析出东西"))
            raise HTTPException(502, tried_note or "没解析出东西，换个链接试试")
        title, thumb = _sniff_meta(url)
        _video_probe_log(url, "兜底直链：" + cands[0][:40])
        return {
            "title": title or "(页面里捞到的直链)",
            "id": "",
            "uploader": "",
            "duration": 0,
            "thumbnail": thumb,
            "webpage_url": cands[0],      # 直链给下载用，能少走一遍解析
            "source_page": url,
            "extractor": "通用抓取（页面直链）",
            "heights": [],
            "live": False,
            "impersonate": "off",
            "proxy": _ydl_used(),
            "fallback": True,
            "fallback_note": "yt-dlp 不认识这个站，这是从页面源码里捞到的直链，清晰度看页面给什么。",
        }
    if not info:
        raise HTTPException(502, "没解析出东西，换个链接试试")
    dur = info.get("duration") or 0
    _video_probe_log(url, "成功：%s | %s" % (
        info.get("extractor_key") or "?", (info.get("title") or "")[:30]))
    return {
        "title": info.get("title") or "",
        "id": info.get("id") or "",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": dur,
        "thumbnail": info.get("thumbnail") or "",
        "webpage_url": info.get("webpage_url") or url,
        "extractor": info.get("extractor_key") or info.get("extractor") or "",
        "heights": _fmt_heights(info),
        "live": bool(info.get("is_live")),
        "impersonate": imp or "off",
        "proxy": _ydl_used(),
    }


_DL_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
# 抖音播放接口 -> ratio 档位；数值是从实测 Content-Length 反推的，按水印关掉后取
_PLAY_BASE = ("https://api-play-hl.amemv.com/aweme/v1/play/"
              "?video_id=%s&line=0&ratio=%s&watermark=0&improve_bitrate=1")
_PLAY_CACHE = {}          # 直链 -> video_id，入库时按用户选的档位重建链接


def _dl_headers(link):
    """直链下载用的头。抖音 CDN 不带 Referer 会被拒；SnapTik 中转要它自己的 Referer。"""
    low = (link or "").lower()
    ref = ""
    if "douyin" in low or "douyinvod" in low or "amemv" in low:
        ref = "https://www.douyin.com/"
    elif "snaptik" in low:
        ref = "https://snaptik.fi/zh"
    h = {"User-Agent": _DL_UA, "Accept-Language": "zh-CN,zh;q=0.9",
         "Accept": "*/*", "Accept-Encoding": "identity"}
    if ref:
        h["Referer"] = ref
    return h


def _dl_direct(link):
    """这条直链该不该走代理。抖音自家 CDN 必须直连 —— 本地代理出口在境外，
    绕一圈能把 17MB/s 掉到 2MB/s（这正是「下载超级慢」的主因）。"""
    host = (urllib.parse.urlsplit(link).hostname or "").lower()
    if not host:
        return True
    if any(k in host for k in ("douyinvod", "amemv", "douyin", "iesdouyin", "zjcdn")):
        return True
    if any(host == h or host.endswith("." + h) for h in _DOMESTIC_HOSTS):
        return True
    return False


def _dl_opener(link):
    if _dl_direct(link):
        return urllib.request.build_opener()
    proxy = _ydl_used()
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


class _Stream:
    """把 urllib / curl_cffi 两种响应抹成同一个最小接口：read() + headers + status。"""
    __slots__ = ("headers", "status", "_read", "_close")

    def __init__(self, headers, status, read, close):
        self.headers, self.status, self._read, self._close = headers, status, read, close

    def read(self, n=262144):
        return self._read(n)

    def close(self):
        try:
            self._close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _dl_open(link, headers, timeout=30):
    """下载用的 HTTP 客户端按站点分流。

    国内站（含抖音 CDN）走 urllib 直连 —— B站 对 curl_cffi 的 Chrome 指纹会回 412。
    海外站走 curl_cffi 的 Chrome 指纹 + 代理：YouTube 对 python-urllib 这种客户端
    限速到 0.2MB/s，换成 Chrome 指纹后单连接 2MB/s、多路并发 8MB/s。
    """
    if _cffi_req is not None and not _dl_direct(link):
        proxy = _ydl_used()
        s = _cffi_req.Session(impersonate="chrome")
        r = s.get(link, headers=headers, stream=True, timeout=timeout,
                  proxies={"http": proxy, "https": proxy} if proxy else None)
        it = r.iter_content(262144)
        return _Stream(r.headers, r.status_code, lambda n=262144: next(it, b""), r.close)
    r = _dl_opener(link).open(urllib.request.Request(link, headers=headers), timeout=timeout)
    return _Stream(r.headers, getattr(r, "status", 200), r.read, r.close)


def _dl_size(link, headers, timeout=12):
    """拿 (总字节数, 支不支持 Range 分段)。用一个 1 字节的 Range 问，HEAD 有的站不给。"""
    h = dict(headers); h["Range"] = "bytes=0-0"
    try:
        with _dl_open(link, h, timeout) as r:
            m = re.search(r"/(\d+)\s*$", r.headers.get("Content-Range") or "")
            n = int(m.group(1)) if m else int(r.headers.get("Content-Length") or 0)
            ranged = (r.status == 206) or (r.headers.get("Accept-Ranges") or "").lower() == "bytes"
            return n, ranged
    except Exception:
        return 0, False


_SINGLE_FAST = 3 * 1048576     # 国内站单连接低于这个速度就换多路
_WATCH_AFTER = 2.5             # 跑这么久还没起来，就别等了


class _SlowLink(Exception):
    """单连接跑了一会儿还是很慢，交给多路分段。"""


def _dl_parts_hint(link):
    """这条直链该不该一上来就分段。

    抖音自家 CDN 单连接被限到 7~8MB/s（8 段 34MB/s）；海外站走代理单连接只有
    2MB/s 左右、googlevideo 音频流甚至 30KB/s（必须切）。这两类直接分段。
    其它国内站（B站 单连接 21MB/s）先单连接跑，慢了再切，别把能跑满的链路拆碎。
    """
    host = (urllib.parse.urlsplit(link).hostname or "").lower()
    if any(k in host for k in ("douyinvod", "amemv")):
        return "always"
    return "adaptive" if _dl_direct(link) else "always"


def _dl_stream(link, dest, headers, on_bytes, on_total=None, on_reset=None,
               cap_bytes=3 * 1024 ** 3):
    """把一条直链下到 dest，按链路情况自动决定单连接还是多路并发。返回 (总字节, 几路)。"""
    total, ranged = _dl_size(link, headers)
    if on_total:
        on_total(total)
    n_parts = 1

    def _sequential(start, mode, watch=False):
        h = dict(headers)
        if start:
            h["Range"] = "bytes=%d-" % start
        t0 = time.time()
        with _dl_open(link, h, 30) as r, open(dest, mode) as f:
            while True:
                chunk = r.read(1048576)
                if not chunk:
                    break
                f.write(chunk)
                on_bytes(len(chunk))
                size = os.path.getsize(dest)
                if size > cap_bytes:
                    raise RuntimeError("这个文件超过 3G，停下了")
                elapsed = time.time() - t0
                if (watch and elapsed >= _WATCH_AFTER and size < total // 2
                        and size / elapsed < _SINGLE_FAST):
                    raise _SlowLink()

    def _segmented():
        parts = int(min(8, max(2, total // 1048576)))
        step = total // parts
        lock = threading.Lock()
        done = []

        def _piece(i):
            start = i * step
            end = total - 1 if i == parts - 1 else (i + 1) * step - 1
            p = "%s.p%d" % (dest, i)
            h = dict(headers); h["Range"] = "bytes=%d-%d" % (start, end)
            with _dl_open(link, h, 30) as r, open(p, "wb") as f:
                while True:
                    c = r.read(262144)
                    if not c:
                        break
                    f.write(c)
                    with lock:
                        on_bytes(len(c))
            done.append(p)

        with ThreadPoolExecutor(max_workers=parts) as ex:
            list(ex.map(_piece, range(parts)))
        if len(done) != parts:
            for p in done:
                try: os.remove(p)
                except Exception: pass
            raise RuntimeError("分段下载没下全，重试一次")
        with open(dest, "wb") as out:
            for i in range(parts):
                p = "%s.p%d" % (dest, i)
                with open(p, "rb") as f:
                    shutil.copyfileobj(f, out, 1048576)
                try: os.remove(p)
                except Exception: pass
        if total and os.path.getsize(dest) != total:
            raise RuntimeError("分段拼接后大小不对（%d ≠ %d）" % (os.path.getsize(dest), total))
        return parts

    if not (total >= 524288 and ranged):
        _sequential(0, "wb")                 # 不支持分段，只能单路
    elif _dl_parts_hint(link) == "always":
        n_parts = _segmented()
    else:
        try:
            _sequential(0, "wb", watch=True)
        except _SlowLink:
            if on_reset:
                on_reset()                   # 前面那些字节算废了，进度清零再重下
            n_parts = _segmented()
    if not os.path.exists(dest) or os.path.getsize(dest) < 1024:
        try: os.remove(dest)
        except Exception: pass
        raise RuntimeError("拉下来是空文件，直链可能过期了")
    return (total or os.path.getsize(dest)), n_parts


def _fast_direct_download(link, job, title="", vid=""):
    """直链下载：能分段就多路并发抢带宽，不支持 Range 就单路大块读。"""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", (title or "抖音视频")).strip()[:70]
    name = name or "抖音视频"
    if vid:
        name += " [" + vid + "]"
    _ensure_lib_dirs()
    name = _fit_name(VIDEO_GRAB_DIR, name, ".mp4")
    dest = os.path.join(VIDEO_GRAB_DIR, name + ".mp4")
    headers = _dl_headers(link)
    job["stage"] = "下载中"
    t0 = time.time()

    def _tick(n):
        job["got"] = job.get("got", 0) + n
        dt = time.time() - t0
        if dt > 0.2:
            job["speed"] = "%.1f MB/s" % (job["got"] / 1048576.0 / dt)
        if job.get("total"):
            job["pct"] = round(job["got"] * 100.0 / job["total"], 1)

    def _set_total(total):
        job["total"] = total

    def _reset():
        job["got"] = 0

    total, n_parts = _dl_stream(link, dest, headers, _tick, _set_total, _reset)
    job["total"] = total
    job["pct"] = 100.0
    return {"title": title or name, "id": vid or "direct",
            "extractor_key": "直链下载（%d 路）" % n_parts}, dest


def _ydl_fast_grab(url, max_h, job):
    """非抖音站的快速下载：让 yt-dlp 只负责「解析出真实流地址」，下载由我们自己
    多路分段拉（它自带下载器是单连接，海外站 2MB/s、国内站也就十几 MB/s），
    视频+音频两路到手后用 ffmpeg 无重编码合并。

    任何一步不成立（HLS/DASH 清单、不支持 Range、多流太杂、没有 ffmpeg）都返回 None，
    调用方照旧走 yt-dlp 原生下载，不会把能下的视频弄成下不了。
    """
    if not FFMPEG_PATH:
        return None
    fmt = _fmt_expr(max_h)[0]
    # 解析刚跑过一般不到 3 分钟：这里按同一档位的解析结果直接复用，
    # 不再为下载多跑一遍 yt-dlp（那一步就是 2~4 秒的纯等待）。
    ck = (url, fmt)
    hit = _YDL_FMT_CACHE.get(ck)
    info = None
    if hit and (time.time() - hit[0]) < _YDL_INFO_TTL:
        info = hit[1]
    if info is None:
        opts = _ydl_opts(format=fmt, playlistend=1, domestic=_is_domestic(url))
        if _is_domestic(url):
            opts.pop("impersonate", None)   # 国内站套 Chrome 指纹反而被 412
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(url, download=False)
        if info:
            _YDL_FMT_CACHE[ck] = (time.time(), info)
    if not info or info.get("is_live"):
        return None
    rf = info.get("requested_formats") or [info]
    if not 1 <= len(rf) <= 2:
        return None
    for f in rf:
        u = (f.get("url") or "").lower()
        proto = (f.get("protocol") or "").lower()
        if not u.startswith("http") or "m3u8" in proto or "dash" in proto or "m3u8" in u:
            return None
    headers = []
    for f in rf:
        h = dict(f.get("http_headers") or {})
        h.setdefault("User-Agent", _DL_UA)
        h["Accept-Encoding"] = "identity"
        headers.append(h)

    title = info.get("title") or "视频"
    vid = info.get("id") or ""
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", title).strip()[:70] or "视频"
    if vid:
        stem += " [" + vid + "]"
    _ensure_lib_dirs()
    stem = _fit_name(VIDEO_GRAB_DIR, stem, ".mp4")
    dest = os.path.join(VIDEO_GRAB_DIR, stem + ".mp4")
    vpath = dest + ".fv" if len(rf) == 2 else dest
    apath = dest + ".fa" if len(rf) == 2 else ""

    job["stage"] = "下载中（%d 路分段）" % 1
    acc = {"got": 0, "total": 0, "parts": 1}
    t0 = time.time()
    lock = threading.Lock()

    def _tick(n):
        with lock:
            acc["got"] += n
            job["got"] = acc["got"]
            job["total"] = acc["total"]
            if acc["total"]:
                job["pct"] = round(acc["got"] * 100.0 / acc["total"], 1)
            dt = time.time() - t0
            if dt > 0.2:
                job["speed"] = "%.1f MB/s" % (acc["got"] / 1048576.0 / dt)

    def _add_total(t):
        with lock:
            acc["total"] += t or 0

    def _reset():
        with lock:
            acc["got"] = 0
            job["got"] = 0

    try:
        # 视频流和音频流同时拉：以前是一条下完再下另一条，等于只有一半带宽。
        def _one_stream(i, f):
            part = vpath if i == 0 else apath
            # 两条流同时在跑时不能把进度清零（会把另一条的进度也冲掉）
            t_, np_ = _dl_stream(f["url"], part, headers[i], _tick, _add_total,
                                 None if apath else _reset)
            with lock:
                acc["parts"] = max(acc["parts"], np_)
            if i == 0:
                job["stage"] = "下载中（%d 路分段）" % np_

        if apath:
            with ThreadPoolExecutor(max_workers=2) as ex:
                list(ex.map(lambda pair: _one_stream(*pair), enumerate(rf)))
        else:
            _one_stream(0, rf[0])
        if apath:
            job["stage"] = "合并音视频"
            cmd = [FFMPEG_PATH, "-y", "-loglevel", "error", "-i", vpath, "-i", apath,
                   "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
                   "-movflags", "+faststart", dest]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
            if r.returncode != 0 or not os.path.exists(dest) or os.path.getsize(dest) < 1024:
                raise RuntimeError("合并没成：%s" % (r.stderr or "")[-120:])
            for p in (vpath, apath):
                try: os.remove(p)
                except Exception: pass
        job["pct"] = 100.0
        info = dict(info)
        info["extractor_key"] = "%s（%d 路并发）" % (
            info.get("extractor_key") or info.get("extractor") or "站点", acc["parts"])
        return info, dest
    except Exception:
        for p in (vpath, apath):
            if p and os.path.exists(p):
                try: os.remove(p)
                except Exception: pass
        raise


def _video_grab_job(job_id, url, max_h, vtype):
    job = VIDEO_JOBS[job_id]
    # 下载口径就一条：以 1080P 为主。选得比 1080 高或没给档位，一律按 1080 取。
    try:
        want = int(max_h or 0)
    except Exception:
        want = 0
    max_h = 1080 if want <= 0 or want > 1080 else want
    _, h = _fmt_expr(max_h)

    def hook(d):
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            got = d.get("downloaded_bytes") or 0
            job["pct"] = round(got * 100.0 / total, 1) if total else 0.0
            job["got"] = got
            job["total"] = total
            job["speed"] = (d.get("_speed_str") or "").strip()
            job["eta"] = (d.get("_eta_str") or "").strip()
            job["stage"] = "下载中"
        elif d.get("status") == "finished":
            job["pct"] = 100.0
            job["stage"] = "合并 / 抽封面"

    try:
        job["stage"] = "取链接"
        _ensure_lib_dirs()
        path = ""
        # SnapTik 给的是它自己的中转口，慢到几十 KB/s。下载前先用原链接换一条
        # 抖音自家 CDN 的直链，换到了就走高速通道。
        if "snaptik.fit" in url.lower():
            src = (_DIRECT_CACHE.get(url) or {}).get("source") or ""
            if src:
                try:
                    better = _xingzhige_extract(src)
                    if better.get("webpage_url"):
                        url = better["webpage_url"]
                        job["stage"] = "换高速直链"
                except Exception:
                    pass
        if ("snaptik.fit" in url.lower() or url in _DIRECT_CACHE
                or "douyinvod" in url.lower() or "amemv" in url.lower()
                or re.search(r"\.mp4(\?|$)", url.lower())):
            # 抖音自家播放接口的链接可以按档位重建：用户在界面上选了 720P，
            # 就不要再把 1080P 那 36MB 拉下来（以前是不管选哪档都给最高档）。
            play = _PLAY_CACHE.get(url) or {}
            pvid = play.get("vid") or ""
            if pvid:
                want = "1080p"
                if max_h and int(max_h) >= 1000:
                    want = "1080p"
                elif max_h and int(max_h) >= 700:
                    want = "720p"
                elif max_h and int(max_h) >= 400:
                    want = "540p"
                cand = _PLAY_BASE % (pvid, want)
                try:
                    t, rg = _dl_size(cand, _dl_headers(cand), timeout=8)
                    if t > 1024:
                        url = cand
                except Exception:
                    pass
            hit = _DIRECT_CACHE.get(url) or {}
            ttl_, vvid = hit.get("title") or "", hit.get("id") or ""
            if not ttl_:
                for v in list(_SNAP_CACHE.values()) + list(_XZG_CACHE.values()):
                    it_ = v[1]
                    if it_.get("webpage_url") == url:
                        ttl_, vvid = it_.get("title") or "", it_.get("id") or ""
                        break
            info, path = _fast_direct_download(url, job, title=ttl_, vid=vvid)
        else:
            # 先自己拉：yt-dlp 只出流地址，下载交给多路分段，海外站实测 2 → 8MB/s。
            # 它下不动（HLS、不支持 Range、合并失败）再回落到原生下载，不影响能下。
            fast = None
            try:
                fast = _ydl_fast_grab(url, max_h, job)
            except Exception:
                fast = None
                job["stage"] = "取链接"
                job["got"] = 0
            if fast:
                info, path = fast
            else:
                # 目录可能是新机器的深路径（微信接收目录之类），给文件名留够余量
                _budget = max(24, 230 - len(os.path.join(str(VIDEO_GRAB_DIR), "")) - 28)
                opts = _ydl_opts(
                    format=_fmt_expr(max_h)[0],
                    outtmpl=os.path.join(VIDEO_GRAB_DIR, "%%(title).%ds [%%(id)s].%%(ext)s" % _budget),
                    merge_output_format="mp4",
                    progress_hooks=[hook],
                    playlistend=1,
                    domestic=_is_domestic(url),
                )
                # 跟解析时保持一致：国内站别套 Chrome 指纹，套了反而被挡
                if _is_domestic(url):
                    opts.pop("impersonate", None)
                with yt_dlp.YoutubeDL(opts) as y:
                    info = y.extract_info(url, download=True)
                for rd in (info.get("requested_downloads") or []):
                    path = rd.get("filepath") or rd.get("filename") or path
                if not path or not os.path.exists(path):
                    guess = y.prepare_filename(info)
                    base = os.path.splitext(guess)[0]
                    for ext in (".mp4", ".mkv", ".webm", ".flv", ".m4a", ".mov"):
                        if os.path.exists(base + ext):
                            path = base + ext
                            break
        if not path or not os.path.exists(path):
            raise RuntimeError("下载完了但没找到落地的文件")
        job["stage"] = "入库 + 抽封面"
        size = os.path.getsize(path)
        st = os.stat(path)
        uid = scanner._ensure_uuid(path, size)
        w, hh, dur = scanner.analyze_video(path, uid)
        note = "在线提取：%s%s" % (
            info.get("extractor_key") or info.get("extractor") or "站点",
            ("（%dh）" % hh) if hh else "")
        iid, is_new = db.upsert_item(
            path, kind="video", uuid=uid, size=size, mtime=st.st_mtime,
            duration=dur or 0.0, filename=os.path.basename(path),
            ext=os.path.splitext(path)[1].lstrip(".").lower(),
            width=w or 0, height=hh or 0, type=vtype or "",
            project="在线提取", tags="", note=note, source="在线提取")
        job.update(status="ok", pct=100.0, stage="完成", path=path,
                   item_id=iid, is_new=is_new, size=size,
                   title=info.get("title") or os.path.basename(path),
                   duration=dur or 0.0, height=hh or 0)
    except Exception as e:
        job.update(status="err", stage="失败", err=_ydl_msg(e))
    finally:
        job["done_at"] = datetime.now().strftime("%H:%M:%S")


@router.post("/api/video/grab")
def api_video_grab(body: VideoGrabIn, request: Request):
    """按选中的清晰度下载并入库；重活在后台线程跑，立刻回 job_id 给前端轮询进度。"""
    check_auth(request)
    if not YTDLP_OK:
        raise HTTPException(500, "这台机器没装 yt-dlp（pip install yt-dlp）")
    url = (body.url or "").strip()
    if not re.match(r"^https?://", url):
        raise HTTPException(400, "请粘贴完整的 http(s) 视频链接")
    ok, msg = _host_reachable(url)
    if not ok:
        raise HTTPException(502, msg)
    job_id = uuidlib.uuid4().hex[:12]
    with VIDEO_JOBS_LOCK:
        VIDEO_JOBS[job_id] = {
            "id": job_id, "url": url, "status": "run", "pct": 0.0,
            "stage": "排队中", "speed": "", "eta": "", "title": "",
            "path": "", "item_id": None, "err": "", "size": 0,
            "height": body.height or 0,
            "started_at": datetime.now().strftime("%H:%M:%S"),
        }
        # 只留最近 30 条任务记录，别无限涨
        if len(VIDEO_JOBS) > 30:
            for k in list(VIDEO_JOBS.keys())[:-30]:
                VIDEO_JOBS.pop(k, None)
    t = threading.Thread(target=_video_grab_job,
                         args=(job_id, url, body.height or 0, body.type or ""),
                         daemon=True)
    t.start()
    return {"job_id": job_id}


@router.get("/api/video/grab/{job_id}")
def api_video_grab_status(job_id: str, request: Request):
    check_auth(request)
    job = VIDEO_JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "任务不存在或已过期")
    return job
