"""动漫共和国网页版适配层。

把随包的 electron_bridge.dll 当成一个本机数据引擎来用：
它内部已经把官方 pc/* 接口的签名、加解密、多域名切换都做好了，
这里只需要按它的命令协议（IPC）发指令、拿明文 JSON。

播放链路（play -> 真实 m3u8）由 jxbfdm 解析接口完成，算法照官方 lua 脚本原样复刻。
"""
import base64
import collections
import ctypes
import hashlib
import html as _html
import json
import os
import random
import re
import string
import subprocess
import sys
import threading
import time

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from urllib.parse import quote, urlsplit

import db
import anime_mpv
import anime_yh

# ---------------------------------------------------------------- 路径
_ROOT = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):
    # 打包后 web/ 在 _MEIPASS 里，但 tools/（组件与 mpv）是跟着 exe 走的
    _TOOLS = os.path.join(os.path.dirname(sys.executable), "tools")
else:
    _TOOLS = os.path.join(_ROOT, "tools")
if not os.path.isdir(os.path.join(_TOOLS, "anime-republic")):
    _TOOLS = os.path.join(_ROOT, "tools")
ANIME_DIR = os.path.join(_TOOLS, "anime-republic")
DLL_PATH = os.path.join(ANIME_DIR, "electron_bridge.dll")
HOME = os.path.join(db.DATA_DIR, "anime-home")
anime_yh.set_home(HOME)
anime_yh.ensure_index(HOME)      # 装机版索引跟着用户数据目录走，没有就从包里拷
# 后台校验别跟启动抢时间：刚开机那几秒 python 还在初始化、导入、连库，
# 12 个抓页线程一上来就把 GIL 和网络占满，客户端会判「本地服务没就绪」。
threading.Timer(20.0, lambda: anime_yh.start_verify(threads=4)).start()
APP_NAME = "dmghg-electron"

# 播放解析用到的常量（与官方 lua 脚本一致）
AES_KEY = "UY9kxQEtk8Dn08Kr"
AES_IV = "J5jQnzGVRfCe4CUk"
JX_API = "http://jxbfdm.cenmo.fun/?md5="
AUTH_PATH = "/"
AUTH_KEY = "EV330AVbUcpZz5csLp6k8g4XYAqlbWG"
AUTH_EXPIRE = 600
H_AUTH, H_AUTH_KEY = "X-Goepp-Client-Auth", "T8qW2mN6rY4pLc9V"
H_PROOF, H_PROOF_KEY = "X-Goepp-Client-Proof", "C6rX9mQ2tV7pLs4N"
H_PROBE, H_PROBE_KEY = "X-Goepp-Client-Probe", "522828731F1A016B"
H_CHECK, H_CHECK_KEY = "X-Goepp-Client-Check", "522828731F1A016B"

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 官方入口：http 实测可用；https 在组件自带的 rustls 下证书链不全，反而发不出去
# 留空 = 让组件用 DoH 自行发现网关（多节点，部分剧集只在个别节点有片源）
DIRECT_HOST = os.environ.get("VRA_ANIME_HOST", "http://bkbfdm.cenmo.fun")
# 片源分散在多家 CDN（腾讯 COS、快手 yximgs、自建 hzhcbkj 等），域名无法穷举，
# 改成「带签名的中转」：只中转本进程签出去的地址，同时挡掉内网地址
_SIGN_SALT = "vra-anime-stream-20261127"
_PRIVATE_HOSTS = ("localhost", "127.", "10.", "192.168.", "169.254.", "172.16.", "172.17.",
                  "172.18.", "172.19.", "172.20.", "172.21.", "172.22.", "172.23.", "172.24.",
                  "172.25.", "172.26.", "172.27.", "172.28.", "172.29.", "172.30.", "172.31.")


def _sign(url):
    return hashlib.md5((url + _SIGN_SALT).encode("utf-8")).hexdigest()[:20]


def _stream_link(url):
    return "/api/anime/stream?u=" + quote(url, safe="") + "&s=" + _sign(url)

_LOCK = threading.RLock()
_SVC = ctypes.c_void_p(0)
_CACHE = {}
_CACHE_LOCK = threading.Lock()


# ---------------------------------------------------------------- DLL 服务
def _dll():
    """加载并初始化 dll，只做一次。"""
    global _SVC
    with _LOCK:
        if _SVC.value:
            return _SVC
        if not os.path.isfile(DLL_PATH):
            raise RuntimeError("内置动漫数据组件缺失：%s" % DLL_PATH)
        for name in ("appdata", "local", "temp"):
            os.makedirs(os.path.join(HOME, name), exist_ok=True)
        os.environ["APPDATA"] = os.path.join(HOME, "appdata")
        os.environ["LOCALAPPDATA"] = os.path.join(HOME, "local")
        os.environ["TEMP"] = os.path.join(HOME, "temp")
        os.environ["TMP"] = os.path.join(HOME, "temp")
        # 组件自己会读系统代理环境变量，外面开着别的东西时请求会被带偏，这里一律清掉
        for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
                     "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
            os.environ.pop(name, None)
        # 直连入口：留空则让组件用 DoH 自行发现多个网关；可选值见 DIRECT_HOST
        if DIRECT_HOST:
            os.environ["DMGHG_LEGACY_DIRECT_HOST"] = DIRECT_HOST
        else:
            os.environ.pop("DMGHG_LEGACY_DIRECT_HOST", None)
        try:
            os.add_dll_directory(ANIME_DIR)
        except Exception:
            pass
        _ensure_host()
        dll = ctypes.WinDLL(DLL_PATH)
        dll.dmghg_service_new.restype = ctypes.c_void_p
        dll.dmghg_service_new.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
        dll.dmghg_service_handle_command_json.restype = ctypes.c_void_p
        dll.dmghg_service_handle_command_json.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        dll.dmghg_string_free.restype = None
        dll.dmghg_string_free.argtypes = [ctypes.c_void_p]
        svc = dll.dmghg_service_new(APP_NAME.encode(), None)
        if not svc:
            raise RuntimeError("动漫数据组件启动失败")
        _ensure_host()   # 服务初始化会按默认值回写配置，这里再校正一次
        _SVC = ctypes.c_void_p(svc)
        _SVC.dll = dll
        return _SVC


def _ensure_host():
    """把组件配置钉死到实测可用的直连入口，并确保它自己不走代理。"""
    import sqlite3
    p = os.path.join(HOME, "local", APP_NAME, "app.sqlite")
    if not os.path.isfile(p):
        return
    try:
        con = sqlite3.connect(p, timeout=10)
        row = con.execute("SELECT value FROM storage_state WHERE key='host_config'").fetchone()
        if not row:
            con.close()
            return
        cfg = json.loads(row[0])
        dirty = False
        if (cfg.get("network_proxy") or {}).get("enabled"):
            cfg["network_proxy"] = {"enabled": False, "url": ""}
            dirty = True
        if DIRECT_HOST and cfg.get("api_host") != DIRECT_HOST:
            cfg["api_host"] = DIRECT_HOST
            dirty = True
        if dirty:
            con.execute("UPDATE storage_state SET value=? WHERE key='host_config'",
                        (json.dumps(cfg, ensure_ascii=False),))
            con.commit()
        con.close()
    except Exception:
        pass


def _call(command, payload=None, retries=2):
    """按 dll 的命令协议发一条指令，返回它给的结构化 dict。

    dll 内部会在多个网关域名之间轮询，撞上被云防护拦截的那个就整条失败（302），
    这里对网络类失败做少量重试，通常下一次就换到可用域名。
    """
    svc = _dll()
    r = {"ok": False, "error": {"code": "null", "message": "组件无响应"}}
    for attempt in range(retries + 1):
        body = json.dumps({"request_id": "web-%d-%d" % (int(time.time() * 1000),
                                                       random.randint(0, 999)),
                           "command": command, "payload": payload or {}, "protocol_version": 1},
                          ensure_ascii=False).encode("utf-8")
        with _LOCK:
            p = svc.dll.dmghg_service_handle_command_json(svc, body)
            if not p:
                r = {"ok": False, "error": {"code": "null", "message": "组件无响应"}}
            else:
                raw = ctypes.string_at(p).decode("utf-8", "replace")
                svc.dll.dmghg_string_free(p)
                try:
                    r = json.loads(raw)
                except Exception:
                    r = {"ok": False, "error": {"code": "bad_json", "message": raw[:200]}}
        if r.get("ok"):
            return r
        err = r.get("error") or {}
        blob = "%s %s" % (err.get("code") or "", err.get("detail") or "")
        if attempt < retries and ("302" in blob or "network" in blob or err.get("retryable")):
            time.sleep(0.3 + 0.4 * attempt)
            continue
        return r
    return r


# ---------------------------------------------------------------- 缓存
def _cache_get(key):
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if item and item[0] > time.time():
            return item[1]
        if item:
            _CACHE.pop(key, None)
    return None


def _cache_put(key, value, ttl):
    with _CACHE_LOCK:
        _CACHE[key] = (time.time() + ttl, value)
    return value


# ---------------------------------------------------------------- 落盘只读缓存
# 片源站的域名随时会整条失效（换域名、被云厂商挂拦截页），一失效首页、搜索、详情全空。
# 只读查询成功一次就落盘，之后上游挂了也能把上次的数据拿出来继续翻。
_CALL_CACHE_DIR = os.path.join(HOME, "anime_cache")


def _disk_path(command, payload):
    raw = command + "|" + json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
    return os.path.join(_CALL_CACHE_DIR, hashlib.md5(raw.encode("utf-8")).hexdigest() + ".json")


def _disk_get(command, payload):
    try:
        with open(_disk_path(command, payload), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _disk_put(command, payload, value):
    try:
        os.makedirs(_CALL_CACHE_DIR, exist_ok=True)
        p = _disk_path(command, payload)
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False)
        os.replace(p + ".tmp", p)
    except Exception:
        pass


def _call_keep(command, payload=None, retries=2):
    """只读查询专用：成功落盘，失败吐上一次的结果（并把「用了旧数据」标出来）。"""
    r = _call(command, payload, retries=retries)
    if r.get("ok"):
        _disk_put(command, payload, r.get("data"))
        return r
    old = _disk_get(command, payload)
    if old is not None:
        return {"ok": True, "data": old, "cached": True}
    return r


# ---------------------------------------------------------------- 播放解析
def _md5(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _aes_enc(data):
    from Crypto.Cipher import AES
    c = AES.new(AES_KEY.encode(), AES.MODE_CBC, AES_IV.encode())
    raw = data.encode()
    pad = 16 - len(raw) % 16
    return base64.b64encode(c.encrypt(raw + bytes([pad]) * pad)).decode()


def _aes_dec(b64):
    from Crypto.Cipher import AES
    raw = base64.b64decode(b64 + "=" * (-len(b64) % 4))
    # 官方脚本调用顺序是 decrypt(IV, KEY, data)，实测 key=IV、iv=KEY
    c = AES.new(AES_IV.encode(), AES.MODE_CBC, AES_KEY.encode())
    out = c.decrypt(raw)
    if out and 1 <= out[-1] <= 16 and out[-out[-1]:] == bytes([out[-1]]) * out[-1]:
        out = out[:-out[-1]]
    return out.decode("utf-8", "replace")


def _nonce(n):
    chars = string.ascii_letters + string.digits
    return "".join(random.choice(chars) for _ in range(n))


def _encrypt_source(md5_str):
    prefix = "%04d" % random.randint(0, 9999)
    scrambled = md5_str.lower()[::-1]
    guard = _md5(prefix + ":" + scrambled + ":" + AES_KEY + ":" + AES_IV)[:2]
    return _aes_enc(prefix + "-" + scrambled[:16] + guard + scrambled[16:])


def _auth_param():
    expire_at = int(time.time()) + AUTH_EXPIRE
    rand = _nonce(16)
    seed = "-".join([AUTH_PATH, str(expire_at), rand, "0", AUTH_KEY])
    return "sign=%d-%s-0-%s" % (expire_at, rand, _md5(seed))


def _client_header(md5p, authp, key, binds, expire_s):
    nonce = _nonce(20)
    seed = [AUTH_PATH, md5p, authp]
    exp = None
    if expire_s:
        exp = int(time.time()) + expire_s
        seed.append(str(exp))
    for v in (binds or []):
        seed.append(v)
    seed += [nonce, key]
    if exp:
        return "v1:%d:%s:%s" % (exp, nonce, _md5("|".join(seed)))
    return "v1:%s:%s" % (nonce, _md5("|".join(seed)))


def _jx_headers(md5p, authp):
    ca = _client_header(md5p, authp, H_AUTH_KEY, None, AUTH_EXPIRE)
    ce = _client_header(md5p, authp, H_PROOF_KEY, [ca], None)
    cc = _client_header(md5p, authp, H_CHECK_KEY, [ca, ce], None)
    # 官方解析脚本只发这三样 + 四个 X-Goepp 头，多发 UA 会被源站当成非官方客户端
    return {"Accept": "*/*", "Connection": "keep-alive",
            H_AUTH: ca, H_PROOF: ce, H_PROBE: H_PROBE_KEY, H_CHECK: cc}


def _apply_rewrites(url):
    # 与官方解析脚本的 URL_REWRITE_RULES 保持一致
    rules = [("play.ddmm.hzhcbkj.cn", "m3bkbfdm.hzhcbkj.cn"),
             ("new.ddmm.hzhcbkj.cn", "m3bkbfdm.hzhcbkj.cn"),
             ("bdmov.a.yximgs.com", "static.yximgs.com")]
    for a, b in rules:
        url = url.replace(a, b)
    if "hwmov6.a.yximgs.com" in url:
        url = url.replace("hwmov6.a.yximgs.com", "v4-kling.kechuangai.com")
    if "sns-video-default.xhscdn.com" in url:
        url = url.replace("sns-video-default.xhscdn.com",
                          random.choice(("sns-video-bd.xhscdn.com", "sns-video-hw.xhscdn.com",
                                         "sns-video-hs.xhscdn.com")))
    for dom in ("v1-ad.video.yximgs.com", "v2-ad.video.yximgs.com", "v3-ad.video.yximgs.com"):
        if dom in url:
            url = url.replace(dom, random.choice(("v1-ad.video.yximgs.com", "alimov2.a.yximgs.com",
                                                  "v4-kling.kechuangai.com",
                                                  "h2.static.yximgs.com")))
    return url


def _media_type(url):
    low = url.lower()
    if ".mp4" in low:
        return "mp4"
    if ".m3u8" in low:
        return "hls"
    if ".flv" in low:
        return "flv"
    return "multi"


# 4K 档保留入口：源里有 4K 就给，能不能播交给播放器决定（页面 <video> 多数解不了 H.265，客户端内核可以）
_QUALITY_RANK = (("4k", 96), ("2160", 95), ("蓝光", 90), ("bluray", 90), ("1080", 80), ("超清", 78),
                 ("720", 70), ("高清", 68), ("540", 60), ("480", 50), ("标清", 45), ("360", 40))


def _is_h265(track):
    """这一条是不是 H.265/HEVC（4K 档基本都是）。前端据此决定走页面还是走客户端内核。"""
    codec = str(track.get("vcodec") or "").lower()
    name = str(track.get("name") or "").lower()
    if "h265" in codec or "hevc" in codec or "hvc1" in codec:
        return True
    try:
        if int(track.get("height") or 0) >= 2000:
            return True
    except Exception:
        pass
    return "4k" in name or "2160" in name


def _q_rank(track):
    """排序用：按画质从高到低。前端会按这个顺序依次尝试，遇到播不了的编码自动换下一条。"""
    name = str(track.get("name") or "").lower()
    score = 0
    for key, val in _QUALITY_RANK:
        if key in name:
            score = val
            break
    try:
        h = int(track.get("height") or 0)
    except Exception:
        h = 0
    return (score, h)


_VIDEO_HOST_KEYS = ("hzhcbkj", "yximgs", "kechuangai", "adukwai", "hzwqnm",
                    "xhscdn", "hls", "m3u8", "cos.", "myqcloud")


def _looks_video(url):
    """判断解析出来的地址到底是不是视频。
    官方脚本有个特殊分支：命中 anixx.r2 就回小红书音乐，那种地址只有音频、不能当片源。"""
    low = (url or "").lower()
    if "sns-music" in low:
        return False
    if any(low.split("?")[0].endswith(e) for e in (".m3u8", ".mp4", ".flv")):
        return True
    host = (urlsplit(url).hostname or "").lower()
    return any(k in host for k in _VIDEO_HOST_KEYS)


def _resolve_alias(alias):
    """把 extension.url 里的 new-<md5> 换成真实 m3u8。"""
    from curl_cffi import requests
    md5_source = alias[4:] if alias.startswith("new-") else alias
    if not re.fullmatch(r"[0-9a-fA-F]{16,64}", md5_source):
        # 已经是直链
        return alias, "html5"
    api_src = _encrypt_source(md5_source)
    authp = _auth_param()
    url = JX_API + api_src + "&" + authp
    r = requests.get(url, headers=_jx_headers(api_src, authp), timeout=15, impersonate="chrome")
    if r.status_code != 200:
        raise RuntimeError("解析接口返回 %s" % r.status_code)
    j = json.loads(r.text)
    if j.get("code") != 0:
        raise RuntimeError(str(j.get("msg") or "解析失败"))
    addrs = (j.get("data") or {}).get("playAddr") or []
    if not addrs:
        raise RuntimeError("没有可用播放地址")
    out = []
    for a in addrs:
        try:
            domain = _aes_dec(a.get("m3u8FileDomain") or "")
            path = _aes_dec(a.get("addr") or "")
        except Exception:
            continue
        if not (domain.startswith("http") and path.startswith("/")):
            continue
        full = _apply_rewrites(domain.rstrip("/") + path)
        if not _looks_video(full):
            continue
        out.append({"url": full,
                    "name": "%s %s" % ((a.get("desc") or "").strip(), (a.get("title") or "").strip()),
                    "type": _media_type(full),
                    "vcodec": a.get("vcodec") or "H264",
                    "height": a.get("height") or 0,
                    "width": a.get("width") or 0})
    if not out:
        raise RuntimeError("no_source")
    # 接口一次可能给多档清晰度，按画质从高到低排，前端只用第一条即最高画质
    out.sort(key=_q_rank, reverse=True)
    return out, "hls"


def _clean_continu(v):
    """续更标记常写成「168|周日18:40更」，只留人能读的那半。"""
    s = str(v or "").strip()
    if "|" in s:
        s = s.split("|", 1)[1].strip()
    if s.isdigit():
        return ""
    return s[:26]


_TAG_RE = re.compile(r"<[^>]+>")


def _txt(v, limit=0):
    """接口里混着 HTML 实体和标签（「爱、死亡 &amp; 机器人」），统一还原成纯文本。"""
    s = _html.unescape(str(v or ""))
    s = _TAG_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit] if limit else s


# ---------------------------------------------------------------- 数据整形
def _clean_item(it):
    t = it.get("type") or ""
    tlist = t if isinstance(t, list) else [x for x in str(t).split(",") if x]
    return {
        "id": it.get("id"),
        "name": _txt(it.get("name")),
        "pic": it.get("pic") or it.get("thumbnail") or it.get("img") or "",
        "type": [_txt(x) for x in tlist[:4]],
        "year": it.get("year") or "",
        "area": it.get("area") or "",
        "total": it.get("total") or 0,
        "continu": _clean_continu(it.get("continu")),
        "hits": it.get("hits") or 0,
        "score": it.get("score") or it.get("stars") or 0,
        "updated": (it.get("updated_at") or "")[:10],
        "desc": _txt(it.get("content"), 160),
    }


def _banners():
    key = "banners"
    hit = _cache_get(key)
    if hit:
        return hit
    r = _call_keep("catalog.get_banners")
    if not r.get("ok"):
        return _cache_put(key, [], 60)
    items = []
    for b in r.get("data") or []:
        items.append({"vid": b.get("vid"), "name": _txt(b.get("vname")),
                      "img": b.get("img") or b.get("thumbnail") or "",
                      "thumb": b.get("thumbnail") or "",
                      "tag": _clean_continu(b.get("continu")),
                      "desc": _txt(b.get("content"), 220)})
    return _cache_put(key, items, 600)


# 频道改名与侧栏顺序（只改显示名和排列，数据来源不动）
CH_NAME = {20: "日本动漫", 21: "国产动漫", 22: "剧场动漫", 23: "欧美动漫", 26: "动态漫剧"}
CH_ORDER = [21, 20, 23, 22, 26, 25, 32, 27]


def _channels():
    key = "channels"
    hit = _cache_get(key)
    if hit:
        return hit
    r = _call_keep("catalog.get_channels", {"top_level": True})
    if not r.get("ok"):
        return _cache_put(key, [], 60)
    out = []
    for c in r.get("data") or []:
        cid = c.get("id")
        out.append({"id": cid, "name": CH_NAME.get(cid) or (c.get("name") or ""),
                    "types": (c.get("types") or [])[:24],
                    "years": (c.get("years") or [])[:20],
                    "areas": c.get("areas") or []})
    rank = {c: i for i, c in enumerate(CH_ORDER)}
    out.sort(key=lambda c: rank.get(c["id"], 99))
    return _cache_put(key, out, 1800)


_TOTAL_CACHE = {}        # (channel, sort) -> (ts, total)

# 封面中转的内存缓存（翻页来回切时别反复打上游）
_IMG_CACHE = collections.OrderedDict()
_IMG_LOCK = threading.Lock()
_IMG_MAX = 160


def _img_get(u):
    with _IMG_LOCK:
        hit = _IMG_CACHE.get(u)
        if hit:
            _IMG_CACHE.move_to_end(u)
        return hit


def _img_put(u, ct, data):
    with _IMG_LOCK:
        _IMG_CACHE[u] = (ct, data)
        _IMG_CACHE.move_to_end(u)
        while len(_IMG_CACHE) > _IMG_MAX:
            _IMG_CACHE.popitem(last=False)


# ---------------------------------------------------------------- 列表
def _main_total(channel, sort):
    """主库某频道的总条数（只为把补片接在正确的位置，不带回内容）。"""
    key = (channel, sort)
    hit = _TOTAL_CACHE.get(key)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    total = 0
    try:
        r = _call_keep("catalog.get_video_list", {"channel": channel, "page": 1,
                                             "limit": 1, "sort": sort})
        if r.get("ok"):
            total = int((r.get("data") or {}).get("total") or 0)
    except Exception:
        total = 0
    if total:
        _TOTAL_CACHE[key] = (time.time(), total)
    elif hit:
        return hit[1]
    return total


# 上游一页最多给 24 条（再大直接 302），需要更多时按 24 一页往后续
_UP_PAGE = 24


def _main_page(channel, page, limit, sort):
    """主库某一页（已整形）。"""
    r = _call_keep("catalog.get_video_list", {"channel": channel, "page": page,
                                        "limit": limit, "sort": sort})
    if not r.get("ok"):
        raise HTTPException(502, "获取列表失败：%s" % ((r.get("error") or {}).get("detail") or ""))
    d = r.get("data") or {}
    items = [_clean_item(i) for i in (d.get("items") or [])]
    return items, int(d.get("total") or d.get("count") or len(items))


def _main_slice(channel, offset, count, sort):
    """从主库第 offset 条起取 count 条（跨页拼，前端一页 30 条也能对上）。"""
    out = []
    if count <= 0:
        return out
    page = offset // _UP_PAGE + 1
    skip = offset % _UP_PAGE
    while len(out) < count:
        items, _total = _main_page(channel, page, _UP_PAGE, sort)
        if not items:
            break
        chunk = items[skip:] if skip else items
        skip = 0
        out += chunk[:count - len(out)]
        if len(items) < _UP_PAGE:
            break
        page += 1
    return out


_NAME_CLEAN = re.compile(r"[\s·•・:：,，.。!！?？、\-—_()（）\[\]【】\"'“”‘’~～]+")


def _norm_name(s):
    """片名归一：去空格标点全半角差异，只为了判「是不是同一部」。"""
    return _NAME_CLEAN.sub("", (s or "")).lower()


_MAIN_NAMES = {}
_MAIN_NAMES_LOCK = threading.Lock()


def _main_names(channel):
    """主库这一栏的全部片名（12 小时一刷）：樱花里同片源的只留主库那份。
    上游列表一页最多给 24 条，超过就报「参数错误」——所以按 24 条翻页，
    多页并发抓，别让这一项把列表接口拖慢。"""
    now = time.time()
    with _MAIN_NAMES_LOCK:
        hit = _MAIN_NAMES.get(channel)
        if hit and now - hit[0] < 12 * 3600:
            return hit[1]
    names = set()
    try:
        total = _main_total(channel, "hits")
        per = 24
        pages = min(200, max(1, (total + per - 1) // per))
        from concurrent.futures import ThreadPoolExecutor

        def grab(pg):
            try:
                items, _t = _main_page(channel, pg, per, "hits")
                return items or []
            except Exception:
                return []

        with ThreadPoolExecutor(max_workers=8) as ex:
            for items in ex.map(grab, range(1, pages + 1)):
                for it in items:
                    n = _norm_name(it.get("name"))
                    if n:
                        names.add(n)
                if not items:
                    break
    except Exception:
        pass
    if names:
        with _MAIN_NAMES_LOCK:
            _MAIN_NAMES[channel] = (now, names)
    return names


def _list_yh(channel, page, limit, sort):
    """主库排队在前，樱花接在后（同一页里并列，主库为主、樱花为辅）：
    - 主库自己的顺序就是上游按热度排好的，直接用；
    - 樱花只出后台验过「能播」的，内部按真实播放量降序；
    - 和主库同片源的樱花条目直接丢掉，只留主库那份；
    - 每页给樱花留一条尾巴（约 1/5 个名额），所以第一页就能同时看到两边，
      不用翻到主库第 80 页才轮到樱花。"""
    pool = anime_yh.playable(channel)
    if pool:
        main = _main_names(channel)
        if main:
            pool = [x for x in pool if _norm_name(x.get("name")) not in main]
    yh_total = len(pool)
    main_total = _main_total(channel, sort)
    total = main_total + yh_total
    start = (page - 1) * limit
    tail = max(6, limit // 5) if yh_total else 0
    main_lim = max(1, limit - tail)
    items = []
    if start < main_total:
        items = _main_slice(channel, start, main_lim, sort)
    if tail and len(items) < limit:
        ys = (page - 1) * tail
        items += [anime_yh.clean_item(x, channel)
                  for x in pool[ys:ys + (limit - len(items))]]
    return {"items": items, "total": total, "page": page}


def _list(channel, page, limit, sort, key=""):
    if key:
        # 搜索：主库先给，不够一页的用樱花补位
        r = _call_keep("catalog.search_video", {"key": key, "page": str(page), "limit": str(limit)})
        if not r.get("ok"):
            raise HTTPException(502, "搜索失败：%s" % ((r.get("error") or {}).get("detail") or ""))
        d = r.get("data") or {}
        raw = d.get("items") or []
        items = [_clean_item(i) for i in raw]
        total = d.get("total") or len(items)
        if len(items) < limit:
            items += _yh_slice_search(key, limit - len(items))
        return {"items": items, "total": total}

    ck = "list:%s:%s:%s:%s" % (channel, page, limit, sort)
    hit = _cache_get(ck)
    if hit:
        return hit

    if str(channel).startswith("yh:"):
        channel = 0
    if channel and anime_yh.has_channel(channel):
        return _cache_put(ck, _list_yh(channel, page, limit, sort), 240)

    items, total = _main_page(channel, page, limit, sort)
    out = {"items": items, "total": total, "page": page}
    return _cache_put(ck, out, 240)


def _yh_slice_search(key, count):
    if count <= 0:
        return []
    try:
        rows = anime_yh.search(key, max(count * 4, 24), only_ok=True)
    except Exception:
        return []
    rows.sort(key=lambda x: -(x.get("hits") or 0))
    return [anime_yh.clean_item(x) for x in rows[:count]]


# ---------------------------------------------------------------- 详情
def _yh_id(vid):
    """把 yh:xxx 还原成站点自己的数字 id。"""
    vid = str(vid)
    return vid[3:] if vid.startswith("yh:") else vid


def _detail(vid):
    vid = str(vid)
    if vid.startswith("yh:"):
        try:
            return anime_yh.detail(_yh_id(vid))
        except Exception as e:
            raise HTTPException(502, "获取樱花详情失败：%s" % e)

    ck = "detail:%s" % vid
    hit = _cache_get(ck)
    if hit:
        return hit
    r = _call_keep("catalog.get_video_detail", {"id": vid})
    if not r.get("ok"):
        raise HTTPException(502, "获取详情失败：%s" % ((r.get("error") or {}).get("detail") or ""))
    d = r.get("data") or {}
    plays = []
    for idx, p in enumerate(d.get("parts") or []):
        plays.append({"idx": idx, "play": p.get("play"),
                      "label": p.get("play_zh") or p.get("play") or "",
                      "parts": p.get("part") or []})
    t = d.get("type") or ""
    out = {
        "id": d.get("id"),
        "name": _txt(d.get("name")),
        "pic": d.get("pic") or "",
        "bg": d.get("bg_pic") or "",
        "year": d.get("year") or "",
        "area": d.get("area") or "",
        "type": _txt(t if isinstance(t, str) else ",".join(t)),
        "director": _txt(d.get("director")),
        "actor": _txt(d.get("actor")),
        "total": d.get("total") or 0,
        "continu": _clean_continu(d.get("continu")),
        "hits": d.get("hits") or 0,
        "score": d.get("score") or 0,
        "updated": (d.get("updated_at") or "")[:10],
        "desc": _txt(d.get("content")),
        "plays": plays,
    }
    return _cache_put(ck, out, 600)


# ---------------------------------------------------------------- 播放
_PLAY_GAP = 1.2
_PLAY_GATE = threading.Lock()      # video.play 串行
_last_play_at = [0.0]
_block_until = [0.0]               # 命中 302 后封到什么时候


def _play_upstream(params, retries=0):
    """所有 video.play 走这里：串行 + 最小间隔，避免连续跳集把上游打到风控。
    retries 给 0：上层自己做「稍等再试」，别在这里叠加重试把一次点击拖成八秒。"""
    with _PLAY_GATE:
        gap = _PLAY_GAP - (time.time() - _last_play_at[0])
        if gap > 0:
            time.sleep(gap)
        try:
            return _call("video.play", params, retries=retries)
        finally:
            _last_play_at[0] = time.time()


# 内容指纹（剧集 -> md5）落盘缓存。
# md5 是片源内容的指纹，跟账号、设备都无关，取到一次就可以反复复用；
# 复用之后连 dll 都不用调，上游限流时也不受影响。
_MD5_PATH = os.path.join(HOME, "md5_cache.json")
_MD5 = {}
_MD5_LOCK = threading.Lock()


def _md5_get(key):
    with _MD5_LOCK:
        if not _MD5:
            try:
                with open(_MD5_PATH, encoding="utf-8") as f:
                    _MD5.update(json.load(f) or {})
            except Exception:
                pass
        return _MD5.get(key)


def _md5_save():
    try:
        os.makedirs(os.path.dirname(_MD5_PATH), exist_ok=True)
        with open(_MD5_PATH, "w", encoding="utf-8") as f:
            json.dump(_MD5, f, ensure_ascii=False)
    except Exception:
        pass


def _md5_put(key, md5):
    with _MD5_LOCK:
        _MD5[key] = md5
        _md5_save()


def _md5_drop(key):
    with _MD5_LOCK:
        if _MD5.pop(key, None):
            _md5_save()


_YH_NEG = {}
_YH_NEG_LOCK = threading.Lock()


def _yh_neg(name):
    with _YH_NEG_LOCK:
        t = _YH_NEG.get(name) or 0
        return t > time.time()


def _yh_neg_set(name, sec=1800):
    with _YH_NEG_LOCK:
        _YH_NEG[name] = time.time() + sec


def _yh_fallback(vid, part):
    """主线路被风控（302）时，用樱花补片顶上：按片名搜同名条目，取同名的集。
    主线路能播就不走这里；这里只是「点了一定有反应」的兜底。
    搜过一次没有正片就记下来，半小时内别再为同一部片子等这一圈。"""
    try:
        d = _detail(vid)
    except Exception:
        return None
    name = (d.get("name") or "").strip()
    if not name:
        return None
    if _yh_neg(name):
        return None
    try:
        rows = anime_yh.search(name, 8)
    except Exception:
        return None
    for it in rows:
        if (it.get("name") or "").strip() != name:
            continue
        sid_vid = str(it.get("id") or "")
        if not sid_vid:
            continue
        try:
            dd = anime_yh.detail(sid_vid)
        except Exception:
            continue
        for pl in dd.get("plays") or []:
            if part not in (pl.get("parts") or []):
                continue
            try:
                tracks, kind = anime_yh.resolve(sid_vid, part, pl.get("play") or "")
            except Exception:
                continue
            if not tracks:
                continue
            for t in tracks:
                t["raw"] = t.get("url") or ""
                t["url"] = _stream_link(t["raw"])
                t["hevc"] = _is_h265(t)
            return {"tracks": tracks, "kind": kind or "hls", "player": "yh", "fallback": True}
    _yh_neg_set(name)
    return None


_PAD_RE = re.compile(r"^(第)(\d{1,2})(集|话|回|期)$")


def _canon_part(vid, part):
    """上游按「第06集」这种两位补零的集名索引，传「第6集」会直接回「查询无果」。
    前端目录有时给一位、有时给两位，这里统一按详情里真实存在的写法对齐。"""
    m = _PAD_RE.match(part or "")
    if not m:
        return part
    cand = "第%02d%s" % (int(m.group(2)), m.group(3))
    try:
        d = _detail(vid)
    except Exception:
        return cand if cand != part else part
    names = []
    for pl in d.get("plays") or []:
        names.extend(pl.get("parts") or [])
    if part in names:
        return part
    if cand in names:
        return cand
    return part


def _play(vid, part, play):
    if vid.startswith("yh:"):
        return _play_yh(vid, part, play)
    part = _canon_part(vid, part)

    ck = "play:%s:%s:%s" % (vid, part, play)
    hit = _cache_get(ck)
    if hit:
        return hit
    key = "%s|%s|%s" % (vid, part, play)
    cached_md5 = _md5_get(key)
    if cached_md5:
        data = [{"extension": {"url": "new-" + cached_md5, "player": play}}]
        from_cache = True
    else:
        from_cache = False
        left = int(_block_until[0] - time.time())
        if left > 0:
            raise HTTPException(503, "官方接口正在限流，%d 秒后再试" % left)
        r = _play_upstream({"id": int(vid), "part": part, "play": play})
        if not r.get("ok"):
            # 通道偶发抽风（302/403/auth_network）：短等一拍再要一次，多数第二次就过
            time.sleep(0.8)
            r = _play_upstream({"id": int(vid), "part": part, "play": play})
        if not r.get("ok"):
            err = r.get("error") or {}
            detail = " ".join(str(err.get(k) or "") for k in ("code", "message", "detail"))
            fb = _yh_fallback(vid, part)          # 主线路不行就换樱花补片顶上
            if fb:
                return _cache_put(ck, fb, 600)
            if any(k in detail for k in ("302", "403", "auth", "network")):
                _block_until[0] = time.time() + 10
                raise HTTPException(503, "片源站拒绝访问（上游 302），多为官方域名失效；10 秒后自动重试")
            raise HTTPException(502, "取播放地址失败：%s" % (err.get("message") or detail))
        data = r.get("data") or []

    if not data:
        raise HTTPException(502, "没有返回播放线路")

    tracks, kind, player, last_exc = None, "hls", "", None
    for item in data:
        ext = item.get("extension") or {}
        alias = ext.get("url") or item.get("url") or ""
        if not alias:
            continue
        try:
            resolved, kind = _resolve_alias(alias)
        except RuntimeError as e:
            last_exc = e
            continue
        if alias.startswith("new-"):
            _md5_put(key, alias[4:])
        if isinstance(resolved, str):
            tracks = [{"url": resolved, "name": "默认", "type": _media_type(resolved),
                       "vcodec": "H264", "height": 0, "width": 0}]
        else:
            tracks = resolved
        player = ext.get("player") or ""
        break

    if not tracks and from_cache:
        # 指纹过期（上游换了片源），丢掉重取
        _md5_drop(key)
        raise HTTPException(502, "这一集的指纹缓存失效了，再点一次会重新向官方取")
    if not tracks:
        if last_exc is not None and str(last_exc) != "no_source":
            raise HTTPException(502, "解析播放地址失败：%s" % last_exc)
        raise HTTPException(502, "这一集上游只回了音频、没有视频源，换一集试试")

    for t in tracks:
        t["raw"] = t["url"]
        t["url"] = _stream_link(t["url"])
        t["hevc"] = _is_h265(t)
    out = {"tracks": tracks, "kind": kind, "player": player}
    return _cache_put(ck, out, 600)


def _play_yh(vid, part, play):
    """樱花补片：从站点播放页取真实 m3u8，再包一层本机中转。"""
    ck = "play:%s:%s:%s" % (vid, part, play)
    hit = _cache_get(ck)
    if hit:
        return hit
    try:
        tracks, kind = anime_yh.resolve(_yh_id(vid), part, play)
    except Exception as e:
        raise HTTPException(502, "解析樱花片源失败：%s" % e)
    if not tracks:
        raise HTTPException(502, "这一集樱花源没有视频源，换一集试试")
    for t in tracks:
        t["raw"] = t["url"]
        t["url"] = _stream_link(t["url"])
        t["hevc"] = _is_h265(t)
    return _cache_put(ck, {"tracks": tracks, "kind": kind or "hls", "player": "yh"}, 600)


# ---------------------------------------------------------------- 中转
_M3U8_CT = "application/vnd.apple.mpegurl"


def _rewrite_m3u8(text, base_url):
    """把播放列表里的每一条地址都换成后端签名中转地址。"""
    base = base_url.rsplit("/", 1)[0] + "/"
    sp = urlsplit(base_url)
    root = "%s://%s" % (sp.scheme or "http", sp.hostname or "")

    def abs_url(u):
        if u.startswith("http"):
            return u
        if u.startswith("/"):
            return root + u
        return base + u

    lines = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            lines.append("")
            continue
        if ln.startswith("#"):
            # 密钥 / 初始化分段这类 #EXT-X-KEY:URI="..." 也要跟着中转
            if 'URI="' in ln:
                head, rest = ln.split('URI="', 1)
                val, tail = rest.split('"', 1)
                ln = head + 'URI="' + _stream_link(abs_url(val)) + '"' + tail
            lines.append(ln)
            continue
        lines.append(_stream_link(abs_url(ln)))
    return "\n".join(lines) + "\n"


def _fetch(url, stream=False, referer="", range_hdr="", timeout=20):
    from curl_cffi import requests
    headers = {"Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    if range_hdr:
        headers["Range"] = range_hdr
    return requests.get(url, headers=headers, timeout=timeout, impersonate="chrome", stream=stream)


def _sniff_media(url, referer=""):
    """片源站经常把 mp4 伪装成 .png 并回 image/png，只能靠文件头认，别信后缀也别信 Content-Type。"""
    try:
        r = _fetch(url, referer=referer, range_hdr="bytes=0-63")
        b = (r.content or b"")[:64]
        r.close()
    except Exception:
        return None
    if b[4:8] == b"ftyp":
        return "video/mp4"
    if b.lstrip()[:8].upper() == b"#EXTM3U":
        return _M3U8_CT
    if b[:1] == b"G":
        return "video/mp2t"
    if b[:3] == b"\x00\x00\x01":
        return "video/mp2v"
    if b[:4] == b"\x1aE\xdf\xa3":
        return "video/webm"
    return None


def _stream(url, sign, referer="", range_hdr=""):
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "地址不合法")
    if sign != _sign(url):
        raise HTTPException(403, "中转地址签名不符")
    host = (urlsplit(url).hostname or "").lower()
    if not host or host.startswith(_PRIVATE_HOSTS):
        raise HTTPException(403, "不允许访问内网地址")
    low = url.lower().split("?")[0]

    if low.endswith(".m3u8") or ".m3u8/" in low:
        r = _fetch(url, referer=referer)
        if r.status_code != 200:
            raise HTTPException(502, "片源播放列表取不到（%s）" % r.status_code)
        body = _rewrite_m3u8(r.text, url)
        return Response(body, media_type=_M3U8_CT,
                        headers={"Cache-Control": "no-cache",
                                 "Access-Control-Allow-Origin": "*"})

    r = _fetch(url, True, referer, range_hdr)
    if r.status_code not in (200, 206):
        raise HTTPException(502, "片源分片取不到（%s）" % r.status_code)
    mt = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if not mt.startswith(("video/", "audio/")):
        sniff = _sniff_media(url, referer)
        if sniff == _M3U8_CT:
            # 后缀是 .ts/无后缀但其实是播放列表：关掉流式再按文本取一次
            r.close()
            r2 = _fetch(url, referer=referer)
            body = _rewrite_m3u8(r2.text, url)
            return Response(body, media_type=_M3U8_CT,
                            headers={"Cache-Control": "no-cache",
                                     "Access-Control-Allow-Origin": "*"})
        mt = sniff or ("video/mp2t" if low.endswith(".ts") else "video/mp4")

    def _iter():
        try:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    yield chunk
        finally:
            r.close()

    out = {"Accept-Ranges": "bytes", "Access-Control-Allow-Origin": "*",
           "Cache-Control": "public, max-age=600"}
    for h in ("Content-Length", "Content-Range"):
        if r.headers.get(h):
            out[h] = r.headers[h]
    return StreamingResponse(_iter(), status_code=r.status_code, media_type=mt, headers=out)


# --------------------------------------------------- HEVC 转封装（TS -> fMP4）
# hls.js 的 TS 解复用器只认 H.264：H.265 装在 MPEG-TS 里它连分片都拆不开
# （报 fragParsingError），页面就永远黑屏。这里让 ffmpeg 只换壳、不重编码，
# 把同一路片源灌成分片 MP4 走管道，页面用原生 <video> 播（WebView2 硬解 HEVC）。
# 进度条靠 ?t= 重新起一段：拖动 = 从目标位置重新起播。
_REMUX = {}                      # sid -> {"url","segs":[(时长,地址)],"key","iv","t"}
_REMUX_URLS = {}                 # 片源地址 -> sid：同一个地址不用每次都重拉播放列表
_REMUX_LOCK = threading.Lock()
_REMUX_SRV = {"port": 0}
_REMUX_TTL = 3 * 3600


def _ffmpeg_bin():
    """找 ffmpeg：环境变量 > 随包的 imageio-ffmpeg > tools/ffmpeg > PATH。"""
    env = (os.environ.get("ZC_FFMPEG") or "").strip()
    if env and os.path.isfile(env):
        return env
    roots = [os.path.dirname(os.path.abspath(sys.executable)), _ROOT,
             os.path.dirname(_TOOLS)]
    for root in roots:
        d = os.path.join(root, "_internal", "imageio_ffmpeg", "binaries")
        try:
            for n in sorted(os.listdir(d)):
                if n.lower().startswith("ffmpeg") and n.lower().endswith(".exe"):
                    return os.path.join(d, n)
        except Exception:
            pass
    for d in (os.path.join(_TOOLS, "ffmpeg"), os.path.join(_TOOLS, "anime-republic")):
        try:
            for n in sorted(os.listdir(d)):
                if n.lower().startswith("ffmpeg") and n.lower().endswith(".exe"):
                    return os.path.join(d, n)
        except Exception:
            pass
    import shutil
    return shutil.which("ffmpeg") or ""


def _remux_get(sid):
    with _REMUX_LOCK:
        item = _REMUX.get(sid)
        if not item:
            return None
        if time.time() - item.get("t", 0) > _REMUX_TTL:
            _REMUX.pop(sid, None)
            return None
        return item


def _remux_parse(url, ref=""):
    """拉一份媒体播放列表，解析成 [(时长, 分片地址)] + 密钥；遇到主列表就挑最高码率。
    注意：直链 MP4 也长得很像「播放列表地址」，以前无条件当文本下整部片子（900MB+），
    一超时就 500。这里先探个头，确认真是 #EXTM3U 才继续。"""
    r = _fetch(url, stream=True, referer=ref, timeout=8)
    if r.status_code != 200:
        raise HTTPException(502, "片源播放列表取不到（%s）" % r.status_code)
    ct = (r.headers.get("Content-Type") or "").lower()
    head = b""
    try:
        head = next(r.iter_content(8192), b"") or b""
    except Exception:
        head = b""
    if ct.startswith("video/") or head[4:8] == b"ftyp" or not head.lstrip().startswith(b"#EXTM3U"):
        try:
            r.close()
        except Exception:
            pass
        raise HTTPException(502, "这条片源是直连视频，不需要转封装")
    buf = bytearray(head)
    try:
        for chunk in r.iter_content(65536):
            buf.extend(chunk)
            if len(buf) > 2000000:
                break
    except Exception:
        pass
    text = bytes(buf).decode("utf-8", "ignore")
    base = url.rsplit("/", 1)[0] + "/"
    sp = urlsplit(url)
    root = "%s://%s" % (sp.scheme or "http", sp.hostname or "")

    def abs_url(u):
        if u.startswith("http"):
            return u
        if u.startswith("/"):
            return root + u
        return base + u

    if "#EXT-X-STREAM-INF" in text:
        best, best_bw = "", -1
        lines = text.splitlines()
        for i, ln in enumerate(lines):
            if not ln.startswith("#EXT-X-STREAM-INF"):
                continue
            m = re.search(r"BANDWIDTH=(\d+)", ln)
            bw = int(m.group(1)) if m else 0
            for nxt in lines[i + 1:]:
                nxt = nxt.strip()
                if nxt and not nxt.startswith("#"):
                    if bw > best_bw:
                        best, best_bw = abs_url(nxt), bw
                    break
        if best:
            return _remux_parse(best, ref)

    segs, key, iv, pend = [], "", "", 0.0
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        if ln.startswith("#EXTINF"):
            try:
                pend = float(ln.split(":", 1)[1].split(",")[0])
            except Exception:
                pend = 0.0
        elif ln.startswith("#EXT-X-KEY"):
            m = re.search(r'URI="([^"]+)"', ln)
            if m:
                key = abs_url(m.group(1))
            m = re.search(r"IV=0x([0-9A-Fa-f]+)", ln)
            iv = ("0x" + m.group(1).lower()) if m else ""
        elif not ln.startswith("#"):
            segs.append((pend, abs_url(ln)))
            pend = 0.0
    return {"segs": segs, "key": key, "iv": iv}


def _remux_sid(url, ref=""):
    """拿到分片清单的 sid。同一个片源地址第二次直接用缓存，别再拉一遍播放列表——
    切集、换档、拖进度都会走到这儿，重复拉列表就是那几秒的「点了没反应」。"""
    with _REMUX_LOCK:
        sid = _REMUX_URLS.get(url)
        item = _REMUX.get(sid) if sid else None
        if item and time.time() - item.get("t", 0) <= _REMUX_TTL:
            return sid
        if sid:
            _REMUX_URLS.pop(url, None)
    info = _remux_parse(url, ref)
    if not info["segs"]:
        raise HTTPException(502, "这一集的播放列表里没有分片")
    sid = _sign(url + "|" + str(len(info["segs"])))
    with _REMUX_LOCK:
        _REMUX[sid] = {"url": url, "ref": ref, "t": time.time(), **info}
        _REMUX_URLS[url] = sid
        dead = [k for k, v in _REMUX.items() if time.time() - v.get("t", 0) > _REMUX_TTL]
        for k in dead:
            _REMUX.pop(k, None)
        for u, s in list(_REMUX_URLS.items()):
            if s not in _REMUX:
                _REMUX_URLS.pop(u, None)
    return sid


def _remux_playlist(item):
    segs = item.get("segs") or []
    td = int(max([d for d, _ in segs] or [10]) + 0.999)
    out = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:%d" % td,
           "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
    if item.get("key"):
        ln = '#EXT-X-KEY:METHOD=AES-128,URI="key.bin"'
        if item.get("iv"):
            ln += ",IV=" + item["iv"]
        out.append(ln)
    for i, (d, _u) in enumerate(segs):
        out.append("#EXTINF:%.3f," % (d or 0.0))
        out.append("seg%04d.ts" % i)
    out.append("#EXT-X-ENDLIST")
    return "\n".join(out) + "\n"


def _remux_fetch_seg(item, idx):
    segs = item.get("segs") or []
    if idx < 0 or idx >= len(segs):
        return None
    # 有些 CDN 的「分片」其实整部片子（几百兆），硬拉会把起播拖成二十秒还只是黑屏：
    # 超时就断、体积太大的也别要，让 ffmpeg 立刻收工，前端自然换下一条 1080P。
    r = _fetch(segs[idx][1], referer=item.get("ref", ""), timeout=8)
    if r.status_code not in (200, 206):
        return None
    try:
        cl = int(r.headers.get("Content-Length") or 0)
    except Exception:
        cl = 0
    if cl > 48 * 1024 * 1024:
        try:
            r.close()
        except Exception:
            pass
        return None
    return r.content


def _remux_make_handler():
    from http.server import BaseHTTPRequestHandler

    class _RemuxHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except Exception:
                pass

        def do_GET(self):
            parts = [p for p in urlsplit(self.path).path.split("/") if p]
            if len(parts) < 2:
                return self._send(404, b"", "text/plain")
            item = _remux_get(parts[0])
            if not item:
                return self._send(404, b"", "text/plain")
            name = parts[1]
            if name.endswith(".m3u8"):
                return self._send(200, _remux_playlist(item).encode("utf-8"),
                                  "application/vnd.apple.mpegurl")
            if name.startswith("key"):
                try:
                    r = _fetch(item["key"], referer=item.get("ref", ""))
                    return self._send(200, r.content, "application/octet-stream")
                except Exception:
                    return self._send(502, b"", "text/plain")
            if name.startswith("seg"):
                m = re.search(r"\d+", name)
                try:
                    body = _remux_fetch_seg(item, int(m.group(0)) if m else -1)
                except Exception:
                    body = None
                if body is None:
                    return self._send(502, b"", "text/plain")
                return self._send(200, body, "video/mp2t")
            return self._send(404, b"", "text/plain")

    return _RemuxHandler


def _remux_port():
    if _REMUX_SRV["port"]:
        return _REMUX_SRV["port"]
    with _REMUX_LOCK:
        if _REMUX_SRV["port"]:
            return _REMUX_SRV["port"]
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _remux_make_handler())
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, name="remux-http", daemon=True).start()
        _REMUX_SRV["port"] = srv.server_address[1]
        return _REMUX_SRV["port"]


def _remux_pick(tracks, q):
    for x in tracks:
        if (x.get("name") or "") == q:
            return x
    return tracks[0] if tracks else None


def _prewarm_remux(d):
    """拿到播放地址后，顺手在后台把 H.265 那一路的分片清单解好。
    页面点下播放才第一次去拉列表，那几秒就是「点了没反应」；预热之后 mp4 一起来就出画面。"""
    try:
        tracks = (d or {}).get("tracks") or []
        # 只有 HLS 才需要解分片清单；直链 mp4 预热没有意义，还会白拉大文件
        hevc = [t for t in tracks if t.get("hevc") and t.get("type") == "hls"]
        if not hevc:
            return
        url = hevc[0].get("raw") or hevc[0].get("url") or ""
        if not url:
            return
        sid = _REMUX_URLS.get(url)
        item = _REMUX.get(sid) if sid else None
        if item and time.time() - item.get("t", 0) <= _REMUX_TTL:
            return

        def _run():
            try:
                _remux_sid(url)
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()
    except Exception:
        pass


def _remux_cmd(ff, port, sid, at, src=None, ref=""):
    """src 给了就让 ffmpeg 直连片源（快得多）；没给才走本机 HLS 代理（兼容防盗链）。"""
    inp = src or ("http://127.0.0.1:%d/%s/index.m3u8" % (port, sid))
    extra = []
    fmt = []
    if not src:
        # 只有走本机 HLS 代理时才有这两个参数：对直连 mp4 是非法选项（会直接报错退出）
        fmt = ["-allowed_extensions", "ALL"]
    else:
        fmt = []
    if src:
        ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
        extra = ["-user_agent", ua,
                 "-headers", "Referer: %s\r\n" % (ref or "https://www.dmghg.com/"),
                 "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "2"]
    tail = (["-bsf:a", "aac_adtstoasc"] if not src else []) + ["-tag:v", "hvc1"]
    return [ff, "-hide_banner", "-loglevel", "error"] + fmt + [
            # 起播优先：别让 ffmpeg 攒一大段才开始出数据（默认会多探几秒）
            "-fflags", "+genpts+nobuffer", "-flags", "+low_delay",
            "-max_delay", "0", "-probesize", "262144", "-analyzeduration", "262144",
            "-ss", "%.2f" % max(0.0, float(at or 0.0))] + extra + [
            "-i", inp,
            "-c", "copy"] + tail + [
            "-movflags", "frag_keyframe+empty_moov+default_base_moof",
            "-f", "mp4", "pipe:1"]


# ---------------------------------------------------------------- 内核上下文
_mpv_ctx = {"aid": None, "part": "", "play": "", "track": "", "title": ""}
_mpv_set = {"skip": 90, "autoskip": True, "autonext": True,
            "fit": "cover", "vol": 100, "rate": 1.0}
# 切标签弹窗用：页面报上来的那块画面在屏幕上的矩形（物理像素），只留 30 秒有效
_mpv_rect = {}


def _ctx_aid():
    """当前内核里这部片子的 id：主库是数字，樱花补片是 yh:xxx 字符串。"""
    aid = _mpv_ctx.get("aid")
    if isinstance(aid, str) and aid.strip():
        return aid.strip()
    try:
        return int(aid or 0)
    except Exception:
        return 0


def _ctx_parts():
    """当前这一集所在线路的全部集数（用来算「下一集」）。"""
    aid = _ctx_aid()
    if not aid:
        return []
    try:
        d = _detail(aid)
    except HTTPException:
        return []
    for pl in d.get("plays") or []:
        if str(pl.get("play") or "") == str(_mpv_ctx.get("play") or ""):
            return [str(x) for x in (pl.get("parts") or [])]
    return []


def _ctx_next_part():
    parts = _ctx_parts()
    cur = str(_mpv_ctx.get("part") or "")
    if cur not in parts:
        return ""
    i = parts.index(cur)
    return parts[i + 1] if i + 1 < len(parts) else ""


def _ctx_play_part(part, start=0):
    """换到同线路的某一集：优先沿用当前清晰度档位，拿不到就退到第一条。"""
    if not part or not _mpv_ctx.get("aid"):
        return None
    p = anime_mpv.player()
    if _mpv_set.get("autoskip") and float(start) < 1.0:
        start = float(_mpv_set.get("skip") or 0)
    try:
        data = _play(_ctx_aid(), part, _mpv_ctx.get("play") or "")
    except HTTPException:
        return None
    tracks = data.get("tracks") or []
    if not tracks:
        return None
    want = str(_mpv_ctx.get("track") or "")
    hit = next((t for t in tracks if str(t.get("name") or "") == want), None) or tracks[0]
    name = str(hit.get("name") or "默认")
    base = str(_mpv_ctx.get("title") or "").split(" · ")[0]
    title = "%s · %s" % (base, part) if base else part
    if not p.play(hit.get("raw") or hit.get("url") or "", title, float(start)):
        return None
    _mpv_ctx.update({"part": part, "track": name, "title": title})
    return {"name": name, "part": part, "title": title}


# ---------------------------------------------------------------- 路由
def register_anime(app):
    """把动漫页面用到的接口挂到主应用上。"""

    @app.get("/api/anime/home")
    def anime_home():
        return {
            "banners": _banners(),
            "channels": _channels(),
            "hot": _list(0, 1, 18, "hits", "").get("items", []),
            "fresh": _list(0, 1, 18, "new", "").get("items", []),
        }

    @app.get("/api/anime/list")
    def anime_list(channel: int = 0, page: int = 1, limit: int = 24,
                   sort: str = "hits", key: str = ""):
        return _list(channel, page, min(max(limit, 1), 60), sort, key.strip())

    @app.get("/api/anime/detail")
    def anime_detail(id: str = ""):
        return _detail(id)

    @app.get("/api/anime/play")
    def anime_play(id: str = "", part: str = "", play: str = ""):
        d = _play(id, part, play)
        _prewarm_remux(d)
        return d

    @app.get("/api/anime/stream")
    def anime_stream(request: Request, u: str = "", s: str = "", ref: str = ""):
        return _stream(u, s, ref, request.headers.get("range", ""))

    @app.get("/api/anime/mp4")
    def anime_mp4(id: str = "", part: str = "", play: str = "", q: str = "", t: float = 0.0):
        """H.265 专用：ffmpeg 只换壳，把 TS 片源灌成分片 MP4 交给页面原生播放。"""
        d = _play(id, part, play)
        tracks = d.get("tracks") or []
        if not tracks:
            raise HTTPException(502, "这一集没有可用的片源")
        pick = _remux_pick(tracks, q)
        ff = _ffmpeg_bin()
        if not ff:
            raise HTTPException(500, "找不到 ffmpeg，H.265 转封装起不来")
        direct_src = pick.get("raw") or ""
        is_hls = (pick.get("type") == "hls")
        port = _remux_port()
        # 直链 mp4 不需要「分片清单」：以前这里无条件走 _remux_sid，
        # 会把整部片子（900MB+）当成 m3u8 去拉，20 秒超时后直接 500——285 集黑屏就这么来的。
        sid = ""
        direct_ref = ""
        if direct_src and not is_hls:
            direct_ref = pick.get("ref") or ""
        else:
            sid = _remux_sid(direct_src)
            direct_src = ""
            direct_ref = (_remux_get(sid) or {}).get("ref") or ""
        flags = 0x08000000 if os.name == "nt" else 0        # CREATE_NO_WINDOW

        def _spawn(src):
            if src:
                return subprocess.Popen(_remux_cmd(ff, port, "", t, src=src, ref=direct_ref),
                                        stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL,
                                        creationflags=flags)
            sid2 = _remux_sid(pick.get("raw") or "")
            return subprocess.Popen(_remux_cmd(ff, port, sid2, t),
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL,
                                    creationflags=flags)

        def _pump(p, q):
            try:
                while True:
                    buf = p.stdout.read(65536)
                    if not buf:
                        break
                    q.put(buf)
            except Exception:
                pass
            finally:
                q.put(None)

        def _iter():
            import queue as _q
            proc = None
            try:
                # 先让 ffmpeg 直连片源：少掉「每个分片绕一遍本进程」的开销，
                # 起播通常快一个数量级；两秒内没吐数据说明这家 CDN 认人，退回本机代理。
                if direct_src.startswith("http"):
                    q = _q.Queue()
                    proc = _spawn(direct_src)
                    threading.Thread(target=_pump, args=(proc, q), daemon=True).start()
                    try:
                        buf = q.get(timeout=2.2)
                    except _q.Empty:
                        buf = None
                    if not buf:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                        proc = _spawn(None)
                        q = _q.Queue()
                        threading.Thread(target=_pump, args=(proc, q), daemon=True).start()
                        buf = q.get()
                    while buf:
                        yield buf
                        buf = q.get()
                else:
                    proc = _spawn(None)
                    q = _q.Queue()
                    threading.Thread(target=_pump, args=(proc, q), daemon=True).start()
                    while True:
                        buf = q.get()
                        if not buf:
                            break
                        yield buf
            finally:
                try:
                    proc.kill()
                except Exception:
                    pass

        return StreamingResponse(_iter(), media_type="video/mp4",
                                 headers={"Cache-Control": "no-store"})

    @app.get("/api/anime/dur")
    def anime_dur(id: str = "", part: str = "", play: str = "", q: str = ""):
        """转封装这条路的片长：分片 EXTINF 求和（原生 video 拿不到总时长）。"""
        d = _play(id, part, play)
        tracks = d.get("tracks") or []
        if not tracks:
            return {"dur": 0}
        pick = _remux_pick(tracks, q)
        if not pick or pick.get("type") != "hls":
            return {"dur": 0}   # 直链 mp4 由原生播放器自己报时长，别再拉一遍清单
        try:
            sid = _remux_sid(pick.get("raw") or "")
        except HTTPException:
            return {"dur": 0}
        item = _remux_get(sid) or {}
        return {"dur": round(sum(o for o, _u in (item.get("segs") or [])), 1)}

    @app.get("/api/anime/img")
    def anime_img(u: str = ""):
        """封面图兜底：部分图床有防盗链，服务端补 Referer 再取一次。"""
        if not u.startswith(("http://", "https://")):
            raise HTTPException(400, "地址不合法")
        host = (urlsplit(u).hostname or "").lower()
        if not host or host.startswith(_PRIVATE_HOSTS):
            raise HTTPException(403, "不允许访问内网地址")
        hit = _img_get(u)
        if hit:
            return Response(content=hit[1], media_type=hit[0],
                            headers={"Cache-Control": "public, max-age=86400"})
        ref = ""
        if "zhimg" in host:
            ref = "https://www.zhihu.com/"
        elif "meituan" in host:
            ref = "https://www.meituan.com/"
        try:
            r = _fetch(u, referer=ref)
        except Exception as e:
            raise HTTPException(502, "取图失败：%s" % e)
        if r.status_code != 200:
            raise HTTPException(502, "取图失败：%s" % r.status_code)
        ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not ct.startswith("image/"):
            raise HTTPException(502, "图源不可用（%s）" % (ct or "unknown"))
        data = r.content
        _img_put(u, ct, data)
        return Response(content=data, media_type=ct,
                        headers={"Cache-Control": "public, max-age=86400"})

    # ------------------------------------------------------------ 播放内核
    @app.get("/api/anime/mpv/cap")
    def anime_mpv_cap():
        p = anime_mpv.player()
        ok = bool(p.available())
        if ok:
            threading.Thread(target=p.start, daemon=True).start()
        return {"ok": ok}

    @app.post("/api/anime/mpv/warm")
    async def anime_mpv_warm(request: Request):
        """页面里播着 1080 时提前把同一集装进内核（不弹窗、静音暂停），
        切标签交接那一下就不用等 loadfile + seek 了。"""
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "请求体必须是 JSON")
        url = str(body.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return {"ok": False, "hit": False}
        p = anime_mpv.player()
        if not p.available():
            return {"ok": False, "hit": False}
        try:
            start = float(body.get("start") or 0.0)
        except Exception:
            start = 0.0
        try:
            st = p.status()
        except Exception:
            st = {}
        # 内核里正好是同一条：只把进度对齐，别来回 loadfile
        if st.get("active") and str(st.get("url") or "") == url and getattr(p, "_hidden", False):
            try:
                if abs(float(st.get("time") or 0) - start) > 8:
                    p.ctl("seek", start)
            except Exception:
                pass
            return {"ok": True, "hit": True, "busy": False}
        # 内核正在放别的（用户看着的）：别抢
        if st.get("active") and not getattr(p, "_hidden", False):
            return {"ok": False, "hit": False, "busy": True}
        if not p.play(url, body.get("title") or "", start, hidden=True):
            return {"ok": False, "hit": False}
        return {"ok": True, "hit": False, "busy": False}

    @app.post("/api/anime/mpv/rect")
    async def anime_mpv_rect(request: Request):
        """切走标签前页面报一次「板块里那块画面在屏幕上占的矩形」：
        内核窗照这个矩形立起来（原位、原尺寸），之后由用户自己拖动/缩放。"""
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "请求体必须是 JSON")
        try:
            r = {
                "x": int(round(float(body.get("x")))),
                "y": int(round(float(body.get("y")))),
                "w": int(round(float(body.get("w")))),
                "h": int(round(float(body.get("h")))),
            }
        except Exception:
            raise HTTPException(400, "矩形不合法")
        if r["w"] < 240 or r["h"] < 160 or r["w"] > 8000 or r["h"] > 8000:
            raise HTTPException(400, "矩形不合法")
        _mpv_rect.update(r)
        _mpv_rect["t"] = time.time()
        try:
            anime_mpv.player().set_rect(r["x"], r["y"], r["w"], r["h"])
        except Exception:
            pass
        return {"ok": True}

    @app.post("/api/anime/mpv/play")
    async def anime_mpv_play(request: Request):
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "请求体必须是 JSON")
        url = str(body.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            raise HTTPException(400, "地址不合法")
        p = anime_mpv.player()
        # 切标签弹窗：页面刚报过板块矩形就照它立窗（原位、原尺寸），
        # 再往后的位置/大小由用户在窗口上自己拖、自己拉。
        if _mpv_rect and time.time() - float(_mpv_rect.get("t") or 0) < 30.0:
            try:
                p.set_rect(_mpv_rect["x"], _mpv_rect["y"], _mpv_rect["w"], _mpv_rect["h"])
            except Exception:
                pass
        try:
            start = float(body.get("start") or 0)
        except Exception:
            start = 0.0
        # 记下这一集是谁：独立窗口那条控制栏要靠它算下一集 / 换清晰度 / 续播
        _mpv_ctx.clear()
        _mpv_ctx.update({
            "aid": body.get("aid") or 0,
            "part": str(body.get("part") or ""),
            "play": str(body.get("play") or ""),
            "track": str(body.get("track_name") or ""),
            "title": str(body.get("title") or ""),
            "t": start,
        })
        # 页面这边的音量/倍速/画面带过来，别一开窗就跳回默认值
        for k, cast in (("vol", int), ("rate", float)):
            if k in body:
                try:
                    _mpv_set[k] = cast(body.get(k))
                except Exception:
                    pass
        if str(body.get("fit") or "") in ("contain", "cover"):
            _mpv_set["fit"] = str(body.get("fit"))

        try:
            st = p.status()
        except Exception:
            st = {}
        # 内核里已经是这一条（页面先预热过）：露窗接着放，省掉重新 loadfile
        if (st.get("active") and str(st.get("url") or "") == url
                and getattr(p, "_hidden", False)):
            p.ctl("unhide")
            try:
                if abs(float(st.get("time") or 0) - start) > 6:
                    p.ctl("seek", start)
            except Exception:
                pass
            p.ctl("volume", int(_mpv_set.get("vol") or 100))
            p.ctl("rate", float(_mpv_set.get("rate") or 1.0))
            p.ctl("fit", _mpv_set.get("fit") or "contain")
            return {"ok": True, "warmed": True}

        if not p.play(url, str(body.get("title") or ""), start):
            raise HTTPException(502, "播放内核启动失败")
        try:
            p.ctl("volume", int(_mpv_set.get("vol") or 100))
            p.ctl("rate", float(_mpv_set.get("rate") or 1.0))
            p.ctl("fit", _mpv_set.get("fit") or "contain")
        except Exception:
            pass
        return {"ok": True}

    @app.get("/api/anime/mpv/tracks")
    def anime_mpv_tracks():
        """独立窗口那条控制栏用的清晰度列表（顺手拿回当前档位）。"""
        if not _mpv_ctx.get("aid"):
            return {"items": [], "cur": _mpv_ctx.get("track") or ""}
        try:
            data = _play(_ctx_aid(), _mpv_ctx.get("part") or "", _mpv_ctx.get("play") or "")
        except HTTPException as e:
            return {"items": [], "cur": _mpv_ctx.get("track") or "", "err": str(e.detail)}
        items = [{"name": str(t.get("name") or "默认"),
                  "raw": t.get("raw") or t.get("url") or "",
                  "hevc": bool(t.get("hevc"))}
                 for t in (data.get("tracks") or [])]
        return {"items": items, "cur": _mpv_ctx.get("track") or ""}

    @app.get("/api/anime/mpv/settings")
    def anime_mpv_settings():
        """两条控制栏共用的播放偏好：片头跳过 / 自动连播 / 画面 / 音量 / 倍速。"""
        try:
            st = anime_mpv.player().status()
        except Exception:
            st = {}
        if st.get("active"):
            # 内核里改过音量/倍速就以它为准，两条控制栏显示同一个值
            try:
                _mpv_set["vol"] = int(round(float(st.get("vol") or 0)))
                _mpv_set["rate"] = float(st.get("rate") or 1.0)
            except Exception:
                pass
        return {
            "skip": int(_mpv_set.get("skip") or 90),
            "autoskip": bool(_mpv_set.get("autoskip")),
            "autonext": bool(_mpv_set.get("autonext")),
            "fit": str(_mpv_set.get("fit") or "contain"),
            "vol": int(_mpv_set.get("vol") if _mpv_set.get("vol") is not None else 100),
            "rate": float(_mpv_set.get("rate") or 1.0),
            "track": str(_mpv_ctx.get("track") or ""),
            "parts": len(_ctx_parts()),
            "next": _ctx_next_part(),
        }

    @app.post("/api/anime/mpv/settings")
    async def anime_mpv_settings_set(request: Request):
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "请求体必须是 JSON")
        if "skip" in body:
            try:
                _mpv_set["skip"] = max(10, min(300, int(body.get("skip"))))
            except Exception:
                pass
        for k in ("autoskip", "autonext"):
            if k in body:
                _mpv_set[k] = bool(body.get(k))
        p = anime_mpv.player()
        if body.get("fit") in ("contain", "cover"):
            _mpv_set["fit"] = body["fit"]
            try:
                p.ctl("fit", body["fit"])
            except Exception:
                pass
        if "vol" in body:
            try:
                _mpv_set["vol"] = max(0, min(100, int(body.get("vol"))))
                p.ctl("volume", _mpv_set["vol"])
            except Exception:
                pass
        if "rate" in body:
            try:
                _mpv_set["rate"] = max(0.25, min(5.0, float(body.get("rate"))))
                p.ctl("rate", _mpv_set["rate"])
            except Exception:
                pass
        return {
            "ok": True,
            "skip": int(_mpv_set.get("skip") or 90),
            "autoskip": bool(_mpv_set.get("autoskip")),
            "autonext": bool(_mpv_set.get("autonext")),
            "fit": str(_mpv_set.get("fit") or "contain"),
            "vol": int(_mpv_set.get("vol") or 0),
            "rate": float(_mpv_set.get("rate") or 1.0),
        }

    @app.post("/api/anime/mpv/ctl")
    async def anime_mpv_ctl(request: Request):
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "请求体必须是 JSON")
        act = str(body.get("action") or "")
        if act not in ("toggle", "pause", "resume", "seek", "volume", "rate", "fullscreen",
                       "stop", "quality", "next", "fit", "skipnow", "skipsec", "hide"):
            raise HTTPException(400, "不支持的操作")
        p = anime_mpv.player()

        if act == "next":
            nxt = _ctx_next_part()
            if not nxt:
                return {"ok": False, "err": "已经是最后一集"}
            got = _ctx_play_part(nxt)
            if not got:
                return {"ok": False, "err": "下一集取不到片源"}
            return {"ok": True, "part": nxt, "name": got.get("name")}

        if act == "fit":
            val = "cover" if body.get("value") in ("cover", 1, True) else "contain"
            _mpv_set["fit"] = val
            p.ctl("fit", val)
            return {"ok": val, "fit": val}

        if act == "skipnow":
            p.ctl("seek", float(_mpv_set.get("skip") or 90))
            return {"ok": True}

        if act == "skipsec":
            try:
                _mpv_set["skip"] = max(10, min(300, int(body.get("value"))))
            except Exception:
                pass
            return {"ok": True, "skip": int(_mpv_set.get("skip") or 90)}

        if act == "quality":
            name = str(body.get("value") or "")
            if not _mpv_ctx.get("aid"):
                raise HTTPException(400, "这一条不是从动漫页交过来的，换不了清晰度")
            data = _play(_ctx_aid(), _mpv_ctx.get("part") or "", _mpv_ctx.get("play") or "")
            tracks = data.get("tracks") or []
            hit = next((t for t in tracks if str(t.get("name") or "") == name), None)
            if not hit:
                raise HTTPException(404, "没有这一档")
            try:
                at = float(p.status().get("time") or 0)
            except Exception:
                at = 0
            # 4K/H.265 档也放行：这个内核带硬解，正是它存在的理由
            ok = p.play(hit.get("raw") or hit.get("url") or "", _mpv_ctx.get("title") or "", at)
            if ok:
                _mpv_ctx["track"] = name
                try:
                    p.ctl("volume", int(_mpv_set.get("vol") or 100))
                    p.ctl("rate", float(_mpv_set.get("rate") or 1.0))
                    p.ctl("fit", _mpv_set.get("fit") or "cover")
                except Exception:
                    pass
            return {"ok": ok, "time": at}

        ok = p.ctl(act, body.get("value"))
        if act == "volume":
            try:
                _mpv_set["vol"] = max(0, min(100, int(body.get("value"))))
            except Exception:
                pass
        elif act == "rate":
            try:
                _mpv_set["rate"] = float(body.get("value"))
            except Exception:
                pass
        return {"ok": ok}

    @app.get("/api/anime/mpv/state")
    def anime_mpv_state():
        try:
            st = anime_mpv.player().status()
        except Exception:
            st = {"active": False}
        try:
            # 记住播到哪儿：关掉弹窗再点同一集要能接着放
            if st.get("active") and _mpv_ctx.get("aid") and float(st.get("time") or 0) > 3:
                _mpv_ctx["t"] = float(st["time"])
        except Exception:
            pass
        return st

    @app.get("/api/anime/mpv/last")
    def anime_mpv_last(aid: str = "", part: str = ""):
        """上一集播到的秒数（同一 aid + 集号才算），给「继续看」续播用。"""
        if not aid or not part:
            return {"t": 0}
        if str(_mpv_ctx.get("aid") or "") == str(aid) and str(_mpv_ctx.get("part") or "") == str(part):
            t = 0.0
            try:
                st = anime_mpv.player().status()
                t = float(st.get("time") or 0)
            except Exception:
                t = 0.0
            if t < 3:
                try:
                    t = float(_mpv_ctx.get("t") or 0)
                except Exception:
                    t = 0.0
            try:
                lt = float(getattr(anime_mpv.player(), "_last_time", 0) or 0)
                if lt > t:
                    t = lt
            except Exception:
                pass
            return {"t": t}
        return {"t": 0}

    @app.get("/api/anime/raw")
    def anime_raw(cmd: str = "", p: str = "{}"):
        """调试用：直接透出 dll 某条查询命令的原始返回，只放行只读命令。"""
        allow = ("video.play", "video.gold", "video.danmaku", "catalog.get_video_key",
                 "catalog.get_video_detail", "catalog.get_banners", "auth.get_user_info")
        if cmd not in allow:
            raise HTTPException(400, "不允许的命令")
        try:
            params = json.loads(p or "{}")
        except Exception:
            raise HTTPException(400, "参数必须是 JSON 对象")
        if not isinstance(params, dict):
            raise HTTPException(400, "参数必须是 JSON 对象")
        return _call(cmd, params)

    @app.get("/api/anime/jx")
    def anime_jx(src: str = ""):
        """调试：直接跑一次官方解析接口，看它到底给了哪些线路与画质。"""
        from curl_cffi import requests
        api_src = _encrypt_source(src)
        authp = _auth_param()
        url = JX_API + api_src + "&" + authp
        r = requests.get(url, headers=_jx_headers(api_src, authp), timeout=15, impersonate="chrome")
        try:
            j = json.loads(r.text)
        except Exception:
            return {"http": r.status_code, "code": -1, "raw": r.text[:300]}
        addrs = []
        for a in (j.get("data") or {}).get("playAddr") or []:
            try:
                dom = _aes_dec(a.get("m3u8FileDomain") or "")
                path = _aes_dec(a.get("addr") or "")
            except Exception:
                continue
            full = _apply_rewrites(dom.rstrip("/") + path)
            addrs.append({"desc": a.get("desc"), "title": a.get("title"),
                          "height": a.get("height"), "width": a.get("width"),
                          "vcodec": a.get("vcodec"), "url": full,
                          "video": _looks_video(full)})
        return {"http": r.status_code, "code": j.get("code"), "msg": j.get("msg"),
                "count": len(addrs), "playAddr": addrs}

    @app.get("/api/anime/parse-dump")
    def anime_parse_dump(id: str = "", part: str = "", play: str = ""):
        """把该集自带的官方解析脚本落盘，便于核对请求端点与签名。"""
        r = _call("video.play", {"id": int(id or 0), "part": part, "play": play})
        data = r.get("data") or []
        lines = []
        for item in data:
            ext = item.get("extension") or {}
            lines.append({"player": ext.get("player") or item.get("player") or "",
                          "url": ext.get("url") or item.get("url") or "",
                          "lua_type": ext.get("lua_type") or "",
                          "parse": bool(ext.get("parse")),
                          "parse_len": len(str(ext.get("parse") or ""))})
        saved = ""
        try:
            path = os.path.join(db.DATA_DIR, "anime-lua-dump.lua")
            blob = "\n\n".join(str((i.get("extension") or {}).get("parse") or "") for i in data)
            with open(path, "w", encoding="utf-8") as f:
                f.write(blob)
            saved = path
        except Exception as e:
            return {"ok": False, "lines": lines, "saved": "", "error": str(e)}
        return {"ok": True, "lines": lines, "saved": saved}

    @app.get("/anime")
    def anime_page():
        p = os.path.join(db.WEB_DIR, "anime", "index.html")
        if not os.path.isfile(p):
            raise HTTPException(404, "动漫页面未安装")
        return FileResponse(p, headers={"Cache-Control": "no-store"})
