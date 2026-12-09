"""樱花站「补片层」。

只做一件事：把主库里没有的条目叠进动漫列表/搜索，点开时现解析片源。
主库的接口、界面、播放流程一律不动；这里只提供同形状的数据。

索引文件：<项目根>/data/anime_yh/index.json
结构：{"ch": {"20": [{id,name,img,year,area}, ...], ...}, "built": "..."}
"""
import json
import os
import queue
import re
import shutil
import threading
import time

import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
_PATHS = [os.path.join(ROOT, "data", "anime_yh", "index.json")]
BASE = "https://www.yinghuazz.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
ID_PREFIX = "yh:"

_LOCK = threading.Lock()
_INDEX = {"ch": {}, "built": ""}
_LOADED = [0.0]
_DETAIL = {}          # vid -> (ts, payload)
_DETAIL_TTL = 1800
_PICK = {}            # (vid, part) -> (ts, tracks, sid)
_NID = {}             # vid -> {sid: [(集名, nid), ...]}


# ---------------------------------------------------------------- 索引
def set_home(home_dir):
    """运行期数据目录（打包后程序目录只读，索引要跟着用户数据走）。"""
    p = os.path.join(home_dir, "yh_index.json")
    if p not in _PATHS:
        _PATHS.insert(0, p)
    _VER_FILE[0] = os.path.join(home_dir, "yh_verified.json")
    _ver_load()


def ensure_index(home_dir):
    """用户数据目录里没有索引，就从安装包自带的那份拷过去。
    之前索引只躺在项目根，打包后客户端一条都读不到 → 樱花补片整层失效。"""
    dst = os.path.join(home_dir, "yh_index.json")
    if os.path.isfile(dst):
        return dst
    for p in list(_PATHS):
        if os.path.abspath(p) == os.path.abspath(dst) or not os.path.isfile(p):
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(p, dst)
            return dst
        except Exception:
            continue
    return ""


def _path():
    for p in _PATHS:
        if os.path.isfile(p):
            return p
    return ""


def available():
    return bool(_path())


def index():
    """懒加载索引；文件更新过（看 mtime）就重新读。"""
    with _LOCK:
        p = _path()
        if not p:
            return _INDEX
        mt = os.path.getmtime(p)
        if mt <= _LOADED[0]:
            return _INDEX
        try:
            with open(p, encoding="utf-8") as f:
                raw = json.load(f) or {}
        except Exception:
            return _INDEX
        ch = {}
        for k, arr in (raw.get("ch") or {}).items():
            try:
                ci = int(k)
            except Exception:
                continue
            ch[ci] = [x for x in arr if x.get("id") and x.get("name")]
        _INDEX["ch"] = ch
        _INDEX["built"] = raw.get("built") or ""
        _LOADED[0] = mt
        return _INDEX


def count(channel):
    return len(index()["ch"].get(int(channel)) or [])


def has_channel(channel):
    return bool(index()["ch"].get(int(channel)))


def page(channel, offset, limit):
    arr = index()["ch"].get(int(channel)) or []
    if offset < 0:
        offset = 0
    return arr[offset:offset + limit]


def search(key, limit=24, only_ok=False):
    key = (key or "").strip().lower()
    if not key:
        return []
    out = []
    for ci, arr in index()["ch"].items():
        for it in arr:
            if key in (it.get("name") or "").lower():
                if only_ok:
                    v = _VER.get(str(it.get("id"))) or {}
                    if not v.get("ok"):
                        continue
                out.append(dict(it, ch=ci, hits=int((_VER.get(str(it.get("id"))) or {}).get("hot") or 0)))
                if len(out) >= limit:
                    return out
    return out


def clean_item(it, ch=None):
    """跟主库 _clean_item 同形状，前端不用改。"""
    v = _VER.get(str(it.get("id"))) or {}
    return {
        "id": ID_PREFIX + str(it.get("id")),
        "name": it.get("name") or "",
        "pic": _abs(it.get("img")),
        "type": [],
        "year": str(it.get("year") or ""),
        "area": str(it.get("area") or ""),
        "total": int(it.get("total") or 0),
        "continu": "",
        "hits": int(it.get("hits") or v.get("hot") or 0),
        "score": 0,
        "updated": "",
        "desc": it.get("desc") or "",
        "yh": True,
    }


# ---------------------------------------------------------------- 抓页面
try:
    from curl_cffi import requests as _creq
except Exception:            # 老环境没装就退回普通 requests
    _creq = None


def _get(url, referer="", timeout=8):
    """樱花站对普通 requests 的 TLS 指纹很挑：以前一条详情要 17–22 秒、还常超时。
    换 curl_cffi 的 Chrome 指纹后基本 1–3 秒，超时也收短，别再让用户干等。"""
    h = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if referer:
        h["Referer"] = referer
    if _creq is not None:
        for _t in (timeout, timeout + 4):
            try:
                r = _creq.get(url, headers=h, timeout=_t, impersonate="chrome")
                if r.status_code == 200:
                    r.encoding = "utf-8"
                    return r.text
                break
            except Exception:
                continue
        raise RuntimeError("樱花站响应超时")
    r = requests.get(url, headers=h, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError("HTTP %s" % r.status_code)
    r.encoding = r.apparent_encoding or "utf-8"
    return r.text


def _strip(s, limit=0):
    s = re.sub(r"<[^>]+>", "", s or "")
    s = (s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
         .replace("&#39;", "'").replace("&lt;", "<").replace("&gt;", ">"))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit] if limit else s


_PLAY_RE = re.compile(
    r'href="/index\.php/vod/play/id/(\d+)/sid/(\d+)/nid/(\d+)\.html"[^>]*>([^<]{0,40})<')
_BLOCK_RE = re.compile(r"线路\s*\d+\s*</h3>(.*?)</ul>", re.S)
_FIELD_RE = re.compile(r'<span class="text-muted[^"]*">(年份|类型|地区|导演|主演|更新)：</span>'
                       r'(?:\s*<a[^>]*>)?([^<]{0,200})')


def _abs(url):
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http"):
        return url
    return BASE + "/" + url.lstrip("/")


def _play_blocks(html):
    """返回 [(sid, [(集名, nid), ...]), ...]，按页面里的线路顺序。"""
    out, seen = [], set()
    for blk in _BLOCK_RE.findall(html):
        eps, sid0 = [], ""
        for m in _PLAY_RE.finditer(blk):
            sid, nid, label = m.group(2), m.group(3), _strip(m.group(4))
            if not sid0:
                sid0 = sid
            if sid != sid0:
                continue
            label = label or ("第%s集" % nid)
            if label in [e[0] for e in eps]:
                continue
            eps.append((label, nid))
        if sid0 and eps and sid0 not in seen:
            seen.add(sid0)
            out.append((sid0, eps))
    if not out:      # 兜底：整页按 sid 分组
        groups = {}
        for m in _PLAY_RE.finditer(html):
            sid, nid, label = m.group(2), m.group(3), _strip(m.group(4))
            groups.setdefault(sid, [])
            label = label or ("第%s集" % nid)
            if label not in [e[0] for e in groups[sid]]:
                groups[sid].append((label, nid))
        out = list(groups.items())
    return out


def detail(vid):
    """返回跟主库 _detail 同形状的字典（id 带 yh: 前缀由调用方加）。"""
    vid = str(vid)
    now = time.time()
    hit = _DETAIL.get(vid)
    if hit and now - hit[0] < _DETAIL_TTL:
        return hit[1]
    url = "%s/index.php/vod/detail/id/%s.html" % (BASE, vid)
    html = _get(url)

    name = ""
    m = re.search(r'<h1[^>]*class="title"[^>]*>(.*?)(?:<span|</h1>)', html, re.S)
    if not m:
        m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
    if m:
        name = _strip(m.group(1)).rstrip("> ").strip()
    if not name:
        m = re.search(r"<title>(.*?)</title>", html, re.S)
        name = re.split(r"[-_|]", _strip(m.group(1)))[0].strip() if m else vid

    pic = ""
    for pat in (r'property="og:image"\s+content="([^"]+)"',
                r'content="([^"]+)"\s+property="og:image"',
                r'<img[^>]+data-original="([^"]+)"'):
        m = re.search(pat, html)
        if m:
            pic = m.group(1)
            break
    pic = _abs(pic)

    fields = {}
    for k, v in _FIELD_RE.findall(html):
        fields.setdefault(k, _strip(v))
    year = fields.get("年份") or ""
    area = fields.get("地区") or ""
    d_type = fields.get("类型") or ""
    director = fields.get("导演") or ""
    actor = fields.get("主演") or ""
    updated = fields.get("更新") or ""

    desc = ""
    m = re.search(r'<p class="desc[^"]*">(.*?)</p>', html, re.S)
    if m:
        desc = _strip(m.group(1), 400)
        desc = re.sub(r"^(简介[：:]|详情)", "", desc).replace("详情", "").strip()
    if not desc:
        m = re.search(r'name="description"\s+content="([^"]*)"', html)
        desc = _strip(m.group(1), 400) if m else ""

    # 播放列表：按「线路N + 分集 ul」成组，集名按 nid 去重
    blocks = _play_blocks(html)
    eps = {sid: e for sid, e in blocks}
    sids = [sid for sid, _ in blocks]

    plays = []
    for i, sid in enumerate(sids):
        parts = [e[0] for e in eps[sid]]
        # 前端播放时只回传集名，这里把「集名 → nid」一并缓存，解析时不必再抓一次
        plays.append({"idx": i, "play": sid, "label": "线路%d" % (i + 1), "parts": parts})
    payload = {
        "id": ID_PREFIX + vid,
        "name": name,
        "pic": pic,
        "bg": pic,
        "year": year,
        "area": area,
        "type": d_type,
        "director": director,
        "actor": actor,
        "total": max([len(v) for v in eps.values()] or [0]),
        "continu": updated,
        "hits": 0,
        "score": 0,
        "updated": "",
        "desc": desc,
        "plays": plays,
        "yh": True,
    }
    _DETAIL[vid] = (now, payload)
    _NID[vid] = eps
    return payload


def _sources(vid):
    """{sid: [(label, nid), ...]}，没有就现抓一次详情。"""
    vid = str(vid)
    if not _NID.get(vid):
        try:
            detail(vid)
        except Exception:
            return {}
    return _NID.get(vid) or {}


def _player_url(vid, sid, nid):
    url = "%s/index.php/vod/play/id/%s/sid/%s/nid/%s.html" % (BASE, vid, sid, nid)
    html = _get(url)
    m = re.search(r"player_aaaa\s*=\s*(\{.*?\});?\s*</script>", html, re.S)
    if not m:
        m = re.search(r"player_aaaa\s*=\s*(\{.*?\})\s*[\r\n]", html, re.S)
    if not m:
        return "", url
    try:
        j = json.loads(m.group(1))
    except Exception:
        return "", url
    return (j.get("url") or "").strip(), url


def _tracks(m3u8, referer=""):
    """把 m3u8 展开成前端认的档位列表（master 就拆成多档，单码率就一档）。"""
    text = _get(m3u8, referer=referer, timeout=20)
    if "#EXTM3U" not in text:
        raise RuntimeError("not m3u8")
    out = []
    if "#EXT-X-STREAM-INF" in text:
        lines = [l.strip() for l in text.splitlines()]
        for i, ln in enumerate(lines):
            if not ln.startswith("#EXT-X-STREAM-INF"):
                continue
            uri = ""
            for nxt in lines[i + 1:]:
                if nxt and not nxt.startswith("#"):
                    uri = nxt
                    break
            if not uri:
                continue
            res = re.search(r"RESOLUTION=(\d+)x(\d+)", ln)
            h = int(res.group(2)) if res else 0
            if h > 1080:      # 只到 1080P
                continue
            name = "%dP" % h if h else "高清"
            full = uri if uri.startswith("http") else requests.compat.urljoin(m3u8, uri)
            out.append({"url": full, "name": name, "type": "hls",
                        "vcodec": "H264", "height": h, "width": int(res.group(1)) if res else 0})
        out.sort(key=lambda t: t.get("height") or 0, reverse=True)
    if not out:
        out = [{"url": m3u8, "name": "默认", "type": "hls",
                "vcodec": "H264", "height": 0, "width": 0}]
    return out


def resolve(vid, part, sid=""):
    """解析一集的真实 m3u8：几个线路一起抓，谁先成功用谁（原来一条条串行，
    站点一慢就要干等 10–20 秒，用户看到的就是「点开半天不播」）。
    返回 (tracks, 用到的 sid)。"""
    vid = str(vid)
    now = time.time()
    hit = _PICK.get((vid, part))
    if hit and now - hit[0] < 3600:
        return hit[1], hit[2]
    srcs = _sources(vid)
    if not srcs:
        raise RuntimeError("这一部没有播放列表")
    order = []
    if str(sid) in srcs:
        order.append(str(sid))
    order += [s for s in srcs if s not in order]

    def one(s):
        pairs = srcs.get(s) or []
        nid = ""
        for label, n in pairs:
            if label == part:
                nid = n
                break
        if not nid:
            nid = pairs[0][1] if pairs else ""
        if not nid:
            raise RuntimeError("线路%s 没有这一集" % s)
        url, page_url = _player_url(vid, s, nid)
        if not url.startswith("http"):
            raise RuntimeError("线路%s 没有片源" % s)
        return _tracks(url, referer=page_url), s

    # 只先抓最可能命中的两条：并发两路，谁先回来谁赢；都挂了再往下补
    for chunk in (order[:2], order[2:6]):
        if not chunk:
            continue
        errs = []
        done = {"ok": None}
        q = queue.Queue()

        def run(s):
            try:
                q.put((True, s, one(s)))
            except Exception as e:
                q.put((False, s, e))

        for s in chunk:
            threading.Thread(target=run, args=(s,), daemon=True).start()
        left = len(chunk)
        while left > 0:
            try:
                ok, s, val = q.get(timeout=25)
            except queue.Empty:
                break
            left -= 1
            if ok:
                done["ok"] = val
                break
            errs.append("%s: %s" % (s, type(val).__name__))
        if done["ok"]:
            tracks, used = done["ok"]
            _PICK[(vid, part)] = (now, tracks, used)
            return tracks, used
        if errs:
            last = "；".join(errs[:3])
        else:
            last = "没有取到播放地址"
    raise RuntimeError(last)


# ---------------------------------------------------------------- 热度 + 可播校验
# 樱花没有现成的热度字段，但 /index.php/ajax/hits 会回真实播放量；
# 「能不能播」看它播放页里的取流域名还活不活（一半域名已经解析不了了）。
# 这两件事都要逐条抓，站点又慢，所以放后台慢慢攒，攒一条算一条：
# 列表里只出现「已验证 + 可播」的条目，并按热度降序。
_VER = {}
_VER_LOCK = threading.Lock()
_VER_FILE = [""]
_VER_SAVE = [0.0]
_VER_TTL = 5 * 86400


def _ver_path():
    return _VER_FILE[0]


def _ver_load():
    p = _ver_path()
    if not p or not os.path.isfile(p):
        return
    try:
        with open(p, encoding="utf-8") as f:
            raw = json.load(f) or {}
    except Exception:
        return
    with _VER_LOCK:
        for k, v in raw.items():
            if isinstance(v, dict):
                _VER[str(k)] = v


def _ver_save(force=False):
    p = _ver_path()
    if not p:
        return
    now = time.time()
    if not force and now - _VER_SAVE[0] < 5:
        return
    _VER_SAVE[0] = now
    with _VER_LOCK:
        data = dict(_VER)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass


def _host_alive(url, timeout=6):
    """取流域名解析得了、HEAD 得通，才算这条线路活着。"""
    import socket
    host = (url.split("/")[2] if url.startswith("http") else "").split(":")[0]
    if not host:
        return False
    try:
        socket.gethostbyname(host)
    except Exception:
        return False
    try:
        if _creq is not None:
            r = _creq.head(url, timeout=timeout, impersonate="chrome",
                           headers={"User-Agent": UA})
        else:
            r = requests.head(url, timeout=timeout, headers={"User-Agent": UA})
        return r.status_code < 400
    except Exception:
        return False


def probe(vid):
    """抓一条：热度 + 能不能播。抓不到就返回 None（下一轮再来）。"""
    vid = str(vid)
    hot = None
    try:
        j = json.loads(_get("%s/index.php/ajax/hits?mid=1&id=%s&type=hits" % (BASE, vid),
                            timeout=10))
        hot = int(((j.get("data") or {}).get("hits")) or 0)
    except Exception:
        pass
    if hot is None:
        return None
    ok = False
    try:
        url, page = _player_url(vid, 1, 1)
        ok = url.startswith("http") and _host_alive(url)
    except Exception:
        ok = False
    return {"hot": hot, "ok": ok, "ts": time.time()}


def _probe_put(vid, rec):
    with _VER_LOCK:
        _VER[str(vid)] = rec


def playable(channel):
    """某栏目里「已验证可播」的条目，按热度降序。"""
    arr = index()["ch"].get(int(channel)) or []
    out = []
    now = time.time()
    for it in arr:
        v = _VER.get(str(it.get("id"))) or {}
        if not v.get("ok"):
            continue
        if now - (v.get("ts") or 0) > _VER_TTL:
            continue
        out.append(dict(it, hits=int(v.get("hot") or 0)))
    out.sort(key=lambda x: -(x.get("hits") or 0))
    return out


def pending(channel=None):
    """还没验过的条目（按栏目），后台队列用。"""
    arr = []
    ch = index()["ch"]
    keys = [int(channel)] if channel is not None else list(ch.keys())
    for c in keys:
        for it in ch.get(c) or []:
            vid = str(it.get("id"))
            if vid not in _VER:
                arr.append(vid)
    return arr


def start_verify(threads=4, channel=21):
    """后台线程：先验一个栏目，验完接着验别的。
    并发别开大 —— 校验是纯 Python 解析，线程一多就把 Web 服务的 GIL 抢了，
    用户点列表/点集数就会「半天没反应」。宁可慢点攒，也别让页面卡。"""
    def _worker(q):
        while True:
            try:
                vid = q.get_nowait()
            except Exception:
                return
            try:
                rec = probe(vid)
            except Exception:
                rec = None
            if rec:
                _probe_put(vid, rec)
                _ver_save()
            # 每条之间让一下路，给请求处理留出时间片
            time.sleep(0.25)

    def _run():
        order = [channel] + [c for c in index()["ch"].keys() if str(c) != str(channel)]
        for c in order:
            ids = pending(c)
            if not ids:
                continue
            q = queue.Queue()
            for v in ids:
                q.put(v)
            ts = [threading.Thread(target=_worker, args=(q,), daemon=True)
                  for _ in range(max(1, threads))]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            _ver_save(True)

    threading.Thread(target=_run, daemon=True).start()
