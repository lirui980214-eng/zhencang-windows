"""帧藏路由 · 音乐搜索 / 取链 / 下载 / 歌词 / 歌单

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


# 在线找歌：对接「无损音乐下载」(flac.music.hi.cn) 的搜索 / 取地址接口
MUSIC_API = "https://flac.music.hi.cn/ajax.php"
MUSIC_PLATFORMS = {"kuwo": "酷我", "wyy": "网易云"}
# 站点这家实测挂掉的平台：wyy 常年在返回 code=-1（只有 kuwo 真能搜）。
# 前端仍然显示「网易云」，因为那一路改走官方直搜了，不走站点。
MUSIC_SITE_DEAD = ("wyy",)
# 在线搜歌的等待上限：单音源最多等这么久，慢的那家直接跳过；整体最多花这么久，
# 免得一家音源卡住把整次搜索拖到无限转圈。
MUSIC_SRC_TIMEOUT = float(os.getenv("GALLERY_MUSIC_SRC_TIMEOUT", "6") or 6)
MUSIC_SEARCH_BUDGET = float(os.getenv("GALLERY_MUSIC_SEARCH_BUDGET", "12") or 12)
# 点名歌手的精确版查找（_wy_find_artist）要单独留时间，主轮不能用光整次预算
MUSIC_ARTIST_RESERVE = float(os.getenv("GALLERY_MUSIC_ARTIST_RESERVE", "3.2") or 3.2)

# ============================================================
# 音乐搜索铁律（用户定死，任何后续改动不得违背；细则见 docs\音乐搜索规则.md）
#   1. 同时搜：站点（酷我 + 网易云）与所有已装 LX 音源脚本必须同时并发，不许排队串行
#   2. 全覆盖：不挑音源、不因某一路先回来就停，装了几个脚本就同时问几个
#   3. 排序：原唱的多版本 → 其它同名（按站点热度） → 翻唱/伴奏/改编
#   4. 全量：搜到多少就能翻到多少，不许只给前 100 条了事
# ============================================================
# 第二取链引擎：LX Music 自定义音源宿主（node _host.js --port 8868，脚本放在 lx-sources\）
# 端口不再写死：8850 经常被别的本地服务占着，下面这张候选表挨个探活，谁活着用谁
LX_HOSTS = [b.strip().rstrip("/") for b in
            (os.environ.get("GALLERY_LX_HOST") or
             "http://127.0.0.1:8868,http://127.0.0.1:8850").split(",") if b.strip()]
_LX_BASE = {"t": 0.0, "base": ""}
# 取链结果缓存：同一首歌同一档位（试听→下载入库、批量入库会连着问同一首）直接复用直链，
# 省掉再问一遍 19 个脚本的往返；直链本身有有效期，240 秒后自然失效。
_LX_URL_CACHE = {}
_LX_URL_LOCK = threading.Lock()
_LX_URL_TTL = 240.0


def _lx_url_get(source, songid, quality):
    key = (str(source), str(songid), str(quality))
    with _LX_URL_LOCK:
        ent = _LX_URL_CACHE.get(key)
    if not ent:
        return None
    if time.time() - ent[0] > _LX_URL_TTL:
        _lx_url_drop(source, songid, quality)
        return None
    return ent[1], ent[2]


def _lx_url_put(source, songid, quality, url, slug):
    key = (str(source), str(songid), str(quality))
    with _LX_URL_LOCK:
        if len(_LX_URL_CACHE) > 240:
            _LX_URL_CACHE.clear()
        _LX_URL_CACHE[key] = (time.time(), url, slug or "")


def _lx_url_drop(source, songid, quality):
    key = (str(source), str(songid), str(quality))
    with _LX_URL_LOCK:
        _LX_URL_CACHE.pop(key, None)

# 按「能自搜自取」的脚本排前面；每个脚本只单独问一次，拿到的直链会当场验一遍能不能播整首
LX_KW_CHAIN = ["feichangdao", "suyin", "huibq", "hyw", "helloworld", "qdy",
               "xinghai", "qingliang", "jiexiang", "jiexiang118", "xinglan", "yuningxi",
               "changqing", "fish", "huanyin", "juhe", "flower", "grass"]
# 酷狗/汽水不能拿上面那条链去问：酷我那批脚本一律不认 kg/qs 的 id，只会白等。
# kg 按 2026-11-29 实测出整首的速度排（fish 0.9s / xinglan 1.0s / hyw 1.1s /
# helloworld 1.3s / jiexiang 2.5s），qs 只有星海的 3.2.22 与星澜能出流。
LX_CHAINS = {
    "kg": ["fish", "xinglan", "hyw", "helloworld", "jiexiang", "jiexiang118",
           "changqing", "qingliang", "yuningxi", "qdy", "feichangdao", "huibq",
           "flower", "xinghai", "huanyin", "juhe", "grass"],
    "qs": ["hyw", "xinglan", "feichangdao"],
}


def _title_stem(text, fallback=""):
    """歌名/歌手这种「不是路径的纯文本」转安全文件名片段：只换非法字符，不取 basename。

    歌手字段里常见「A/B/C」这种多人拼盘，走 basename 会把前面全切掉、只剩最后一个
    人：以前「孤城(空灵鼓版梦幻DJ) - 艾利（Ellie）/7paste/Lee 木子」就被存成了
    「Lee 木子.m4a」，入库后歌名和歌手全丢了。
    """
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(text or "")).strip(" ._")
    return s[:80] or fallback


# ---------------------------------------------------------------- 在线找歌（对接 flac.music.hi.cn）
def _music_post(act, body, timeout=25):
    """调站点的 ajax 接口，返回 JSON。"""
    data = urllib.parse.urlencode(body).encode()
    req = urllib.request.Request(f"{MUSIC_API}?act={act}", data=data,
                                 method="POST", headers=MUSIC_HDR)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _music_pick_minfo(minfo, format_="", bitrate=""):
    """从 minfo 里挑一档音质：优先指定，否则按 flac > 320 > 128 排。"""
    if not minfo:
        return None
    if format_:
        for m in minfo:
            if str(m.get("format", "")).lower() == format_.lower() and \
               (not bitrate or str(m.get("bitrate", "")) == str(bitrate)):
                return m
    for pref in ("flac", "mp3"):
        for m in minfo:
            if str(m.get("format", "")).lower() == pref and str(m.get("bitrate", "")) == "320":
                return m
    return minfo[0]


def _music_get_url(platform, songid, format_="mp3", bitrate="320",
                   ts=0, sign=""):
    """拿到第三方给的音频直链。"""
    d = _music_post("getUrl", {
        "platform": platform, "songid": songid, "format": format_,
        "bitrate": bitrate, "time": ts, "sign": sign,
    })
    if d.get("code") != 0:
        raise HTTPException(400, d.get("msg") or "该音源取不到地址")
    url = (d.get("data") or {}).get("url")
    if not url:
        raise HTTPException(400, "该音源没有返回地址")
    return url


def _music_size_bytes(text):
    """把站点标的「10.42Mb / 25.57Mb / 4.37Mb」换成字节数，认不出返回 0。"""
    if not text:
        return 0
    m = re.match(r"\s*([\d.]+)\s*(B|Kb|KB|Mb|MB|Gb|GB)?", str(text), re.I)
    if not m:
        return 0
    try:
        v = float(m.group(1))
    except ValueError:
        return 0
    unit = (m.group(2) or "B").lower()
    mult = {"b": 1, "kb": 1024, "mb": 1048576, "gb": 1073741824}.get(unit, 1)
    return int(v * mult)


def _music_total_bytes(headers):
    """这个响应代表的一整个文件有多大：有 Content-Range 就取斜杠后的总长。"""
    cr = headers.get("Content-Range") or ""
    if "/" in cr:
        tail = cr.rsplit("/", 1)[-1].strip()
        if tail.isdigit():
            return int(tail)
    cl = headers.get("Content-Length") or ""
    return int(cl) if cl.isdigit() else 0


def _music_open(url, hdr, timeout=30):
    return urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout)


# ---------------------------------------------------------------- LX 音源（第二取链引擎）
def _lx_base():
    """探活：挨个试 LX_HOSTS，返回第一个真正的 LX 宿主；30 秒内复用，连不上回空串。

    只看 /health 里有 scripts 字段才算命中，这样 8850 上是别的服务也不会被误认。
    """
    now = time.time()
    if now - _LX_BASE["t"] < 30:
        return _LX_BASE["base"]
    for b in LX_HOSTS:
        try:
            with urllib.request.urlopen(b + "/health", timeout=2) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            if d.get("ok") and "scripts" in d:
                _LX_BASE.update(t=now, base=b)
                return b
        except Exception:
            continue
    _LX_BASE.update(t=now, base="")
    return ""


def _lx_post(path, obj, timeout=25):
    """问 LX 宿主要东西，连不上就返回 None，不打断主流程。"""
    base = _lx_base()
    if not base:
        return None
    try:
        req = urllib.request.Request(base + path, data=json.dumps(obj).encode(),
                                     method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _lx_alive():
    """宿主在不在、装了几个音源，给页面显示状态用。"""
    base = _lx_base()
    if not base:
        return {"ok": False, "scripts": 0, "loaded": 0, "base": ""}
    try:
        with urllib.request.urlopen(base + "/health", timeout=3) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        loaded = sum(1 for s in (d.get("scripts") or []) if s.get("inited"))
        return {"ok": True, "scripts": len(d.get("scripts") or []),
                "loaded": loaded, "base": base}
    except Exception:
        return {"ok": False, "scripts": 0, "loaded": 0, "base": ""}


# ---------------------------------------------------------------- 音源开关（勾选哪些脚本参与搜索）
# 用户口径：lx-sources 里这批脚本就是他的音源库，要像 LX Music 设置页那样列出来、
# 可以多选，勾上的同时跑（宿主内部本来就是并发，这里只决定派发名单）。


# 本地脚本的源 key → 上游清单里的平台名；同名平台不再在音源表里重复出现
_PLAT_COVER = {"kw": "酷我音乐", "wy": "网易云音乐", "kg": "酷狗音乐", "tx": "QQ音乐",
               "mg": "咪咕音乐", "qs": "汽水音乐", "bili": "Bilibili音乐",
               "xm": "喜马拉雅", "ytb": "油管音乐", "local": "本地"}


def _lx_sel_file():
    return os.path.join(db.DATA_DIR, "music_scripts.json")


def _lx_health():
    base = _lx_base()
    if not base:
        return {}
    try:
        with urllib.request.urlopen(base + "/health", timeout=5) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return {}


def _lx_slugs():
    """宿主里真实加载到的脚本 slug 列表。"""
    return [s.get("slug") for s in (_lx_health().get("scripts") or []) if s.get("slug")]


def _lx_enabled():
    """返回启用名单；没存过就全启用，存过就按存的来（但只保留真实存在的 slug）。"""
    alive = _lx_slugs()
    try:
        with open(_lx_sel_file(), "r", encoding="utf-8") as f:
            on = json.load(f).get("enabled")
        if isinstance(on, list):
            on = [s for s in on if s in alive]
            return on if on else alive
    except Exception:
        pass
    return alive


def _lx_set_enabled(slugs):
    alive = _lx_slugs()
    on = [s for s in (slugs or []) if s in alive]
    os.makedirs(os.path.dirname(_lx_sel_file()), exist_ok=True)
    tmp = _lx_sel_file() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"enabled": on}, f, ensure_ascii=False)
    os.replace(tmp, _lx_sel_file())
    return on


def _lx_chain(source):
    """取链链：只留勾选且真实存在的脚本，顺序沿用原来的快慢排序。"""
    on = set(_lx_enabled())
    return [s for s in (LX_CHAINS.get(source) or LX_KW_CHAIN) if s in on]


@router.get("/api/music/scripts")
def api_music_scripts(request: Request):
    check_auth(request)
    h = _lx_health()
    quick = {s.get("slug"): s for s in (h.get("scripts") or [])}
    on = _lx_enabled()
    out = []
    for slug, s in quick.items():
        plat = sorted((s.get("sources") or {}).keys())
        acts = sorted({a for v in (s.get("sources") or {}).values() for a in (v.get("actions") or [])})
        out.append({"slug": slug, "name": s.get("name") or slug, "version": s.get("version") or "",
                    "ok": bool(s.get("ok")), "inited": bool(s.get("inited")),
                    "error": s.get("error") or "", "platforms": plat, "actions": acts,
                    "on": slug in on})
    out.sort(key=lambda x: (not x["on"], x["name"]))
    # 上游那批平台里还没被本地脚本覆盖的，并进同一张清单占位；与本地覆盖重复的不再重复列出
    plat_rows = []
    # 本地脚本自报能覆盖的平台，上游清单里同名的一律不重复列（这就是「清除重复」）
    cov = set()
    for s in (h.get("scripts") or []):
        for k in (s.get("sources") or {}):
            if k in _PLAT_COVER:
                cov.add(_PLAT_COVER[k])
    for p in _mdl_saved().get("platforms") or []:
        if p.get("mode") or (p.get("cn") or "") in cov:
            continue
        plat_rows.append({"slug": "plat:" + (p.get("en") or p.get("cn")),
                          "name": p.get("cn") or p.get("en") or "",
                          "version": "", "ok": False, "inited": False,
                          "error": "这个平台还没有解析（未接入）",
                          "platforms": [], "actions": [], "on": False,
                          "locked": True, "cat": p.get("cat") or "",
                          "site": p.get("site") or ""})
    return {"host": bool(h), "enabled": len(on), "total": len(out),
            "scripts": out, "platforms": plat_rows}


@router.post("/api/music/scripts")
def api_music_scripts_save(request: Request, body: dict):
    check_auth(request)
    on = _lx_set_enabled(body.get("enabled") or [])
    return {"ok": True, "enabled": on}


@router.post("/api/music/scripts/reload")
def api_music_scripts_reload(request: Request):
    check_auth(request)
    r = _lx_post("/reload", {}, timeout=30)
    if not r:
        return {"ok": False, "err": "音源宿主没在跑"}
    _lx_set_enabled(_lx_enabled())     # 顺手把不存在的 slug 从名单里剔掉
    return {"ok": True, "scripts": len(r.get("scripts") or [])}


def _lx_quality(format_="mp3", bitrate="320"):
    """把页面的音质档位翻成 LX 的档位名。"""
    if str(format_ or "").lower() in ("flac", "f"):
        return "flac"
    return "128k" if str(bitrate) == "128" else "320k"


def _lx_info(source, songid, name, artist, album=""):
    """拼 LX 认的 musicInfo：酷我必须补 MUSIC_ 前缀，其它源用它自己的原始 id。

    酷狗的 id 就是它的 32 位 hash，脚本那边有的读 id、有的只读 hash，
    两个键都给，免得「明明有 id 却报缺 hash」。
    """
    sid = str(songid)
    if source == "kw" and not sid.startswith("MUSIC_"):
        sid = "MUSIC_" + sid
    one = {"id": sid, "name": name or "", "singer": artist or "",
           "albumName": album or ""}
    top = {"name": name or "", "singer": artist or "", "albumName": album or "",
           "id": sid, "source": source, "interval": "", "meta": {source: one}}
    if source == "kg":
        one["hash"] = sid
        top["hash"] = sid
    return top


def _lx_open(source, songid, name, artist, album, quality, hdr, timeout=30, grace=0.8,
             tiers=None, budget=None):
    """取音源直链：整条脚本链一次性交给宿主并发问，拿到就当场验一遍是不是整首。

    以前是一条脚本一条脚本排队（慢脚本单条能卡 12 秒），而且音源给不出无损时
    还要把 12 个脚本的无损全问完才肯降档——用户看到的就是「下载入库很慢」。
    宿主的 /url 收整条 slug 链后内部 Promise.all 并发、还带缓存，实测 1~2 秒就回。
    档位顺序：用户选的档 → 依次往下降（tiers 传了就用传的，只试无损时用）。
    返回 (流, 命中的脚本, 命中的档位, 记录)。
    """
    info = _lx_info(source, songid, name, artist, album)
    notes = []
    chain = _lx_chain(source)
    if tiers:
        tiers = list(tiers)
    elif quality == "flac":
        tiers = ["flac", "320k", "128k"]
    elif quality == "320k":
        tiers = ["320k", "128k"]
    else:
        tiers = ["128k"]

    def _ask(q):
        """整链一次问；无损给短超时，没就没了，别拖着让用户等。"""
        cap = 2600 if q == "flac" else 12000
        tmo = 25
        if budget:                       # 有总预算就跟着收紧，别一条链路把时间吃光
            left = budget - time.time()
            if left < 2:
                return q, "", ""
            tmo = min(tmo, max(2, left))
            cap = min(cap, int(left * 1000))
        r = _lx_post("/url", {"source": source, "musicInfo": info, "quality": q,
                              "slug": chain, "timeout": cap}, timeout=tmo)
        if not r or not r.get("ok") or not r.get("url"):
            return q, "", (r or {}).get("slug") or ""
        return q, r["url"], r.get("slug") or ""

    for q in tiers:
        cached = _lx_url_get(source, songid, q)
        for phase in (0, 1):
            if phase == 0:
                if not cached:
                    continue
                url, slug = cached
                notes.append("复用 %s/%s" % (slug or "-", q))
            else:
                q2, url, slug = _ask(q)
                if not url:
                    notes.append("%s 没给地址" % q)
                    break
                notes.append("候选 %s/%s" % (slug or "-", q))
            try:
                up = _music_open(url, hdr, timeout=timeout)
            except Exception as e:
                notes.append("%s/%s %s" % (slug or "-", q, str(e)[:40]))
                if phase == 0:
                    _lx_url_drop(source, songid, q)
                    continue
                break
            total = _music_total_bytes(up.headers)
            ctype = (up.headers.get("Content-Type") or "").lower()
            if total and total < 524288:
                up.close()
                notes.append("%s/%s 片段 %d" % (slug or "-", q, total))
                if phase == 0:
                    _lx_url_drop(source, songid, q)
                    continue
                break
            if ctype and not ctype.startswith("audio"):
                up.close()
                notes.append("%s/%s 非音频 %s" % (slug or "-", q, ctype[:16]))
                if phase == 0:
                    _lx_url_drop(source, songid, q)
                    continue
                break
            notes.append("命中 %s/%s" % (slug or "-", q))
            _lx_url_put(source, songid, q, url, slug)
            return up, slug, q, notes
    return None, "", "", notes


_LX_HUNT_CACHE = {}
_LX_HUNT_TTL = 600
# 跨源搜索候选缓存：一首歌试听+下载+入库会连着问同一首，别每次都给音源搜一遍
_LX_CAND_CACHE = {}
_LX_CAND_TTL = 600
# 哪家音源刚整链失败过：十分钟内直接跳过去走兜底，别每次再白等七秒
_LX_DEAD = {}
_LX_DEAD_TTL = 600


def _lx_search_cands(name, artist, limit=24, budget=6):
    """按「歌名 歌手」在音源里搜一遍，挑出同名（同歌手）的条目，给跨源兜底用。

    搜索是跨全部脚本的（一次 /search 就同时问十几家），结果按源分组。
    命中判定故意宽松一点：标题完全相同，或以目标标题开头；歌手能对上就行。
    """
    key = "%s|%s" % (str(name or "").strip().lower(), str(artist or "").strip().lower())
    ent = _LX_CAND_CACHE.get(key)
    if ent and (time.time() - ent[0]) < _LX_CAND_TTL:
        return ent[1]
    norm = lambda s: re.sub(r"[\s()（）\[\]【】·、,，.。!！?？\-—_:：&'\"]", "",
                            str(s or "")).lower()
    tgt_name, tgt_artist = norm(name), norm(artist)
    cands = []
    if name:
        try:
            r = _lx_post("/search", {"keyword": (name + " " + (artist or "")).strip(),
                                     "page": 1, "limit": limit}, timeout=12)
        except Exception:
            r = None
        for grp in ((r or {}).get("results") or []):
            if not isinstance(grp, dict) or not grp.get("ok"):
                continue
            src = grp.get("source") or ""
            if not src:
                continue
            for it in (grp.get("data") or []):
                if not isinstance(it, dict) or not it.get("id"):
                    continue
                nm, sg = norm(it.get("name")), norm(it.get("singer"))
                if nm != tgt_name and not (tgt_name and nm.startswith(tgt_name)):
                    continue
                if tgt_artist and sg and tgt_artist not in sg and sg not in tgt_artist:
                    continue
                sid = str(it.get("id") or "").replace("MUSIC_", "").strip()
                if not sid:
                    continue
                cands.append({"source": src, "id": sid,
                              "name": it.get("name") or name,
                              "singer": it.get("singer") or artist,
                              "albumName": it.get("albumName") or ""})
    cands = cands[:budget]
    _LX_CAND_CACHE[key] = (time.time(), cands)
    return cands


def _lx_flac_hunt(name, artist, hdr, timeout=25, budget=6, skip=None):
    """跨源找无损：当前这条曲库给不出无损时，用歌曲名去音源里搜一遍，
    命中同名（同歌手）的条目就直接问无损。

    以前只有「同一条曲库里 flac→320→128 降级」，用户看到的就是下拉里
    「无损（源站无此档，自动降级）」——明明别的源有无损却不给找。
    返回 (流, 命中的源) 。
    """
    if not name:
        return None, ""
    key = "flac|%s|%s" % (name.strip().lower(), (artist or "").strip().lower())
    hit = _LX_HUNT_CACHE.get(key)
    if hit and (time.time() - hit[0]) < _LX_HUNT_TTL:
        return None, ""        # 刚找过没有，别每点一次都重搜
    cands = _lx_search_cands(name, artist, budget=budget)
    if not cands:
        _LX_HUNT_CACHE[key] = (time.time(), None)
        return None, ""
    deadline = time.time() + 9
    for item in cands:
        if time.time() > deadline:
            break
        src = item.get("source") or ""
        if not src:
            continue
        if skip and src == skip[0] and str(item.get("id")) == str(skip[1]):
            continue      # 同源同 id 已经试过了，别再问一遍
        try:
            up, slug, q, notes = _lx_open(src, item.get("id"), item.get("name") or name,
                                          item.get("singer") or artist,
                                          item.get("albumName") or "", "flac", hdr,
                                          min(timeout, 20), tiers=["flac"],
                                          budget=deadline)
        except Exception:
            continue
        if up is not None and q == "flac":
            _LX_HUNT_CACHE[key] = (time.time(), src)
            return up, src
        if up is not None:
            up.close()
    _LX_HUNT_CACHE[key] = (time.time(), None)
    return None, ""


def _lx_hunt_tier(name, artist, quality, hdr, timeout=14, budget=6, skip=None,
                  deadline=None):
    """跨源兜底（非无损）：本条曲库给不出 320k/128k 时，拿歌名歌手另找一家。

    酷狗那批脚本常年靠不住（近期实测：haitang 系直链返回 id=undefined、有的源
    版本过低），搜索却能搜到——所以「搜到了却听不了」全靠这一层救回来。
    """
    if not name:
        return None, ""
    key = "%s|%s|%s" % (quality, name.strip().lower(), (artist or "").strip().lower())
    hit = _LX_HUNT_CACHE.get(key)
    if hit and (time.time() - hit[0]) < _LX_HUNT_TTL:
        return None, ""
    cands = _lx_search_cands(name, artist, budget=budget)
    if not cands:
        _LX_HUNT_CACHE[key] = (time.time(), None)
        return None, ""
    stop = deadline or (time.time() + 11)
    tiers = [quality] if quality == "128k" else [quality, "128k"]
    for item in cands:
        if time.time() > stop:
            break
        src = item.get("source") or ""
        if not src:
            continue
        if skip and src == skip[0] and str(item.get("id")) == str(skip[1]):
            continue
        try:
            up, slug, q, notes = _lx_open(src, item.get("id"), item.get("name") or name,
                                          item.get("singer") or artist,
                                          item.get("albumName") or "", quality, hdr,
                                          min(timeout, 15), tiers=tiers, budget=stop)
        except Exception:
            continue
        if up is not None:
            _LX_HUNT_CACHE[key] = (time.time(), src)
            return up, src
    _LX_HUNT_CACHE[key] = (time.time(), None)
    return None, ""


def _title_base(s):
    """主标题：去掉括号里的版本附注。「囍 (Chinese Wedding)」和「囍(唢呐戏腔版)」
    都得认成「囍」，否则站点兜底永远匹配不上（实测就是这么空手而归的）。"""
    x = _title_norm(s)
    for sep in ("(", "[", "<", "（", "【"):
        i = x.find(sep)
        if i > 0:
            x = x[:i]
    return x


def _site_hunt_tier(name, artist, format_, bitrate, hdr, timeout=12, deadline=None,
                    plats=("kuwo",)):
    """站点兜底：拿歌名歌手去站点自己搜一条同名的，再按站点引擎取流。

    为什么要这一层：LX 那批脚本整体不靠谱时（酷狗实测：haitang 系直链 id=undefined、
    部分源版本过低、宿主 /search 的 wy/kw/mg 全 ok=false），站点这两家反而是稳的。
    有了它，「搜到了却听不了」才算真兜住，而不是只换个同样坏的音源再失败一次。
    """
    if not name:
        return None, ""
    key = "site|%s|%s" % (_compact(name).lower(), _compact(artist or "").lower())
    hit = _LX_HUNT_CACHE.get(key)
    if hit and (time.time() - hit[0]) < _LX_HUNT_TTL:
        return None, ""        # 刚试过（成没成都算），这次别重复搜
    want = _title_base(name)
    if not want:
        return None, ""
    stop = deadline or (time.time() + 9)
    kw = _kw_clean(name) or name
    for p in plats:
        if time.time() > stop:
            break
        try:
            rows, _total = _site_pages(p, kw, 1)
        except Exception:
            rows = []
        for r in rows or []:
            if time.time() > stop:
                break
            if _title_base(r.get("name")) != want:
                continue
            # 歌手对不上多半是别人的翻唱/同名曲，宁可放过也别拿错歌糊弄
            if artist:
                a1, a2 = _compact(artist).lower(), _compact(r.get("artist") or "").lower()
                if a1 and a2 and a1 not in a2 and a2 not in a1:
                    continue
            try:
                url = _music_get_url(p, r.get("songid"), format_ or "mp3",
                                     bitrate or "320", r.get("time") or 0,
                                     r.get("sign") or "")
                up = _music_open(url, hdr, timeout=min(timeout, 12))
            except Exception:
                continue
            total = _music_total_bytes(up.headers)
            if total and total < 262144:
                up.close()
                continue
            _LX_HUNT_CACHE[key] = (time.time(), p)
            return up, p
    _LX_HUNT_CACHE[key] = (time.time(), None)
    return None, ""


def _music_ext(format_="mp3", ctype=""):
    """按真实响应类型定扩展名，免得「下的是 flac 存成 mp3」。"""
    t = (ctype or "").lower()
    for key, ext in (("flac", ".flac"), ("mp4", ".m4a"), ("m4a", ".m4a"),
                     ("mpeg", ".mp3"), ("mp3", ".mp3"), ("ogg", ".ogg"),
                     ("aac", ".aac"), ("wav", ".wav")):
        if key in t:
            return ext
    return "." + (format_ or "mp3").lower()


def _music_open_best(platform, songid, format_, bitrate, ts, sign, expect, hdr,
                     name="", artist="", timeout=30, prefer_lx=False,
                     lx_source="", album=""):
    """取音频流：站点与 LX 音源两套引擎，哪套先给到整首就用哪套，另一套自动兜底。

    lx_source：这条歌是哪家曲库来的（kw / wy / tx / kg / mg / qs）。给了才会试音源，
    而且必须按同一个源去换——拿酷我接口去换网易云的歌必然换不出来。
    返回 (可读流, 引擎名, 尝试记录)
    """
    tried = []

    # 总预算：以前酷狗这类失效音源能把一条请求拖到 50 秒才报错，用户只看到「点了没反应」。
    # 现在整条链路按预算走，超了立刻回，前端能马上提示换一首。
    try:
        budget_s = float(os.getenv("GALLERY_MUSIC_STREAM_BUDGET", "26") or 26)
    except Exception:
        budget_s = 26.0
    t_end = time.time() + budget_s
    # 给「跨源兜底」留出固定的一段时间：不然主力音源一条链路就把预算吃完，
    # 兜底那一层连搜索的时间都没有（酷狗就是这样，20 秒全花在死链上）。
    hunt_reserve = min(10.0, budget_s * 0.4)
    # 主力音源那一路最多只给 7 秒：酷狗这类死链能磨十几秒，全花在它身上不值得，
    # 剩下的时间留给兜底（真能出声的是兜底那一层，不是它）。
    t_lx = min(t_end - hunt_reserve, time.time() + 7)

    want_flac = str(format_ or "").lower() == "flac" or str(bitrate or "") == ""

    def try_site():
        # 站点不是每档音质都给：酷我 128K 直接「参数校验失败」，320K 却好好的。
        # 用户界面默认常是 128K，以前就因此一片「搜到了听不了」。所以按档位挨个试。
        tiers = [bitrate or "320"]
        if str(format_ or "mp3").lower() != "flac":
            for b in ("320", "128"):
                if b not in tiers:
                    tiers.append(b)
        for b in tiers:
            for attempt in range(2):
                try:
                    url = _music_get_url(platform, songid, format_, b, ts, sign)
                    up = _music_open(url, hdr, timeout=timeout)
                except HTTPException as e:
                    tried.append("站点 %s" % e.detail)
                    break          # 这一档不行，换下一档
                except Exception as e:
                    tried.append("站点 %s" % str(e)[:50])
                    break
                total = _music_total_bytes(up.headers)
                if total and (total < 262144 or (expect and total < expect * 0.7)):
                    up.close()
                    tried.append("站点 片段 %d" % total)
                    continue
                return up
        return None

    def try_lx(tiers=None):
        if not lx_source or time.time() > t_lx - 1:
            return None, ""
        dead = _LX_DEAD.get(lx_source)
        if dead and (time.time() - dead) < _LX_DEAD_TTL:
            tried.append("%s 刚失败过，先跳过" % lx_source)
            return None, ""
        up, slug, q, notes = _lx_open(lx_source, songid, name, artist, album,
                                      _lx_quality(format_, bitrate), hdr, timeout,
                                      tiers=tiers, budget=t_lx)
        tried.extend(notes)
        if up is None:
            _LX_DEAD[lx_source] = time.time()      # 记下来，十分钟内别再拿这家磨时间
        else:
            _LX_DEAD.pop(lx_source, None)
        if up is not None and tiers == ["flac"] and q != "flac":
            up.close()
            return None, ""
        return (up, slug) if up is not None else (None, "")

    def try_hunt():
        if not name:
            return None, ""
        up, src = _lx_flac_hunt(name, artist, hdr, timeout, skip=(lx_source, songid))
        if up is not None:
            return up, "音源·%s" % src
        return None, ""

    def try_hunt_tier():
        """非无损的跨源兜底：本条曲库给不出 320k/128k（酷狗常这样），换一家同名条目。"""
        if not name or time.time() > t_end:
            return None, ""
        up, src = _lx_hunt_tier(name, artist, _lx_quality(format_, bitrate), hdr,
                                skip=(lx_source, songid), deadline=t_end)
        if up is not None:
            return up, "音源·%s" % src
        return None, ""

    def try_site_hunt():
        """站点兜底：音源那一路整体失效时，用酷我站点自己搜同名曲取流。"""
        if not name or time.time() > t_end:
            return None, ""
        up, p = _site_hunt_tier(name, artist, format_, bitrate, hdr, timeout,
                                deadline=t_end)
        if up is not None:
            return up, "站点·%s" % MUSIC_PLATFORMS.get(p, p)
        return None, ""

    # 用户点的是无损：先只问无损，同源没有就跨源找，实在没有才降档
    if want_flac:
        up, slug = try_lx(tiers=["flac"])
        if up is not None:
            return up, "音源 " + slug, tried
        up, slug = try_hunt()
        if up is not None:
            return up, slug, tried
        up, slug = try_lx()
        if up is not None:
            return up, "音源 " + slug, tried
        up = try_site()
        if up is not None:
            return up, "站点", tried
        up, slug = try_site_hunt()      # 无损也取不到：站点兜一首同名的，先能听
        if up is not None:
            return up, slug + "（降档）", tried
        raise HTTPException(502, "取不到完整音频（%s）" % "；".join(tried[-4:]))

    if not prefer_lx:
        up = try_site()
        if up is not None:
            return up, "站点", tried
    if lx_source:
        up, slug = try_lx()
        if up is not None:
            return up, "音源 " + slug, tried
    if prefer_lx:
        up = try_site()
        if up is not None:
            return up, "站点", tried
    up, slug = try_hunt_tier()          # 都取不到：拿歌名歌手换一家试试
    if up is not None:
        return up, slug, tried
    up, slug = try_site_hunt()          # 音源整体坏掉时的最后一道：站点自己搜
    if up is not None:
        return up, slug, tried
    raise HTTPException(502, "取不到完整音频（%s）" % "；".join(tried[-4:] or ["音源都没给地址"]))


def _lx_interval_sec(text):
    """LX 给的时长是「04:29」这种，换成秒。"""
    parts = str(text or "").split(":")
    try:
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    except ValueError:
        pass
    return 0


def _compact(s):
    """去掉空白和所有标点，只留字和数字（保留大小写）。

    搜「孤城 (空灵鼓版梦幻 DJ)」和标题「孤城(空灵鼓版梦幻DJ)」得当成同一个串：
    用户习惯在括号前后打空格，若拿原串去比对，精确命中会认不出来，
    结果就是"搜了但都不是这首歌"。
    """
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", s or "")


def _title_norm(s):
    """比较「是不是同一个标题」用：括号统一成全角半角一致的写法，去掉所有空白。

    故意保留括号和其它标点：不能把「夜曲&周杰伦」说成和「夜曲 周杰伦」一样，
    否则「歌名 歌手」这种正常搜法会被误判成整条标题，点名歌手那一层直接失效。
    """
    x = str(s or "")
    for a, b in (("（", "("), ("）", ")"), ("【", "["), ("】", "]"), ("《", "<"), ("》", ">")):
        x = x.replace(a, b)
    return re.sub(r"\s+", "", x).lower()


def _kw_parts(keyword):
    """把「夜曲-周杰伦」「夜曲 周杰伦」这种输入拆成 [主关键词, 歌手提示…]，只用来排序。

    括号也算分隔符：用户把完整标题「孤城 (空灵鼓版梦幻 DJ)」打进来时，不能让
    「(空灵鼓版梦幻」这种带残括号的碎片混进歌手候选里。
    """
    raw = (keyword or "").strip()
    parts = [p.strip() for p in re.split(r"[-—–·\s,，|（）()【】\[\]《》〈〉“”\"']+", raw) if p.strip()]
    return parts or [raw]


def _kw_clean(keyword):
    """关键词清洗：各种撇号统一成 ' ，去掉空格和多余标点、零宽字符。

    空格一律去掉：站点/音源的搜索接口按整条标题更准，带空格反而搜不到东西
    （「孤城 (空灵鼓版梦幻 DJ)」带空格搜出来 3575 条杂项，去空格就精确命中）。
    """
    kw = (keyword or "").strip()
    kw = kw.replace("’", "'").replace("‘", "'").replace("`", "'").replace("´", "'")
    kw = re.sub(r"[\u200b-\u200f\ufeff\u00a0]", "", kw)
    if " " in kw or "\t" in kw:
        kw = re.sub(r"\s+", "", kw) if re.search(r"[（）()【】\[\]《》]", kw) else re.sub(r"\s{2,}", " ", kw)
    return kw.strip(" -—–·,，|")


def _search_terms(keyword):
    """按「先用整串、搜不到再退化」的顺序给出候选关键词。

    整串搜索是关键：KW 音源和站点都支持「歌名-歌手」整串，拆开反而搜不到原曲。
    只有整串一条都搜不出来时，才退到「连字符左半（纯歌名）」和「空格第一段」。
    """
    kw = _kw_clean(keyword)
    terms = [kw]
    left = re.split(r"[-—–]\s*", kw)[0].strip()
    if left and left != kw:
        terms.append(left)
    head = re.split(r"\s+", kw)[0].strip()
    if head and head not in terms:
        terms.append(head)
    return [t for t in dict.fromkeys(terms) if t]


def _sim(a, b):
    """两个名字有多像：忽略大小写/空格/符号后比值，「DJA乐」和「DJ乐」会算成很接近。"""
    import difflib
    a = re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", (a or "").lower())
    b = re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", (b or "").lower())
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.92
    return difflib.SequenceMatcher(None, a, b).ratio()


# 这些词一出现，这条基本就是「版本变体」而不是原曲：伴奏、翻唱、DJ、现场、片段…
_VER_NOISE = ("伴奏", "纯音乐", "钢琴版", "吉他版", "dj", "remix", "翻唱", "翻自", "cover",
              "live", "现场", "演唱会", "铃声", "片段", "试听", "demo", "加速", "倍速",
              "降调", "升调", "抖音", "合唱", "对唱", "串烧", "教唱", "主歌", "副歌",
              "跟唱", "慢速", "变速", "说唱版", "女声版", "男声版", "粤语版", "国语版",
              "学生版", "童声", "少儿版", "老年人版", "晚会", "年货节", "春晚", "跨年",
              "音乐节", "颁奖", "现场版", "纯享", "cut", "片段版", "剪辑")

# 倍速版本写不全，列表列不过来：1.3X / 0.9x / 1.1倍 / 2倍速 这种一律按变体处理。
# 以前只写了 0.8x/1.2x/1.5x，1.3X 漏网，结果变速版和纯原版同分，靠站点顺序抢了首位。
_SPEED_RE = re.compile(r"(?<![0-9a-z])(\d{1,2}(?:\.\d+)?)\s*(?:x|倍)", re.I)


def _ver_noise(it, song_kw):
    """这条是不是伴奏/翻唱/DJ 之类的变体？标题和专辑名都看（很多翻唱把标记写在专辑上）。"""
    k = (song_kw or "").lower()
    for field in ((it.get("name") or ""), (it.get("album") or "")):
        n = field.lower()
        for w in _VER_NOISE:
            if w in n and w not in k:
                return w
        if _SPEED_RE.search(n) and not _SPEED_RE.search(k):
            return "倍速"
    return ""


def _pick_song_kw(parts, items):
    """几段输入里哪一段是歌名：「周杰伦 夜曲」和「夜曲 周杰伦」都得认出「夜曲」。"""
    if len(parts) <= 1:
        return parts[0] if parts else ""
    # 搜索返回的歌手字段里高频出现的那一段，本来就是歌手名，不能拿来当歌名：
    # 搜「囍 咻咻满」时网易云会甩回一堆咻咻满的别的歌，光按歌名相似度算，
    # 反而会把「咻咻满」认成歌名，整张排序全歪（原版被同歌手的杂项挤下去）。
    probe = items[:80]
    art_hits = {p: 0 for p in parts}
    for it in probe:
        a = it.get("artist") or ""
        for p in parts:
            if p and _sim(a, p) >= 0.82:
                art_hits[p] += 1
    floor = max(2, int(len(probe) * 0.08))
    singers = [p for p in parts if art_hits[p] >= floor]
    cands = [p for p in parts if p not in singers] or parts
    best, bs = cands[0], -1.0
    for p in cands:
        vs = [(_sim(it.get("name"), p)) for it in probe]
        s = sum(vs) / len(vs) if vs else 0
        if s > bs:
            best, bs = p, s
    return best


_COVER_WORDS = ("翻唱", "cover", "翻自", "改编", "模仿", "二创", "对唱版")


def _is_cover(it):
    """这条是不是明确的翻唱/改编稿（标题或专辑里写着了）。"""
    s = ((it.get("name") or "") + " " + (it.get("album") or "")).lower()
    return any(w in s for w in _COVER_WORDS)


def _is_orig_artist(it, user_singers, lx_singers, wy_hint):
    a = it.get("artist") or ""
    for p in user_singers:
        if p and _sim(a, p) >= 0.82:
            return True
    for p in lx_singers:
        if p and _sim(a, p) >= 0.82:
            return True
    h = wy_hint or {}
    # 标题/专辑里写明「原唱: 某某」的，是全网最硬的一条线索：有它就只认它，
    # 不再被网易云排序第一条带偏 —— 搜「夜曲」时网易云第一条是阿杰的翻唱，
    # 正主周杰伦只在第 3 条「夜曲 (钢琴版) [原唱: 周杰伦]」里露了个脸。
    if h.get("orig"):
        return _sim(a, h["orig"]) >= 0.9
    # 只信网易云排在最前的那一个歌手，别按出现次数算：一堆搬运号会把次数刷上去
    for p in h.get("first") or []:
        if _sim(a, p) >= 0.82:
            return True
    return False


_HINT_RE = re.compile(r"[\(\（\[\【].*?[\)\）\]\】]")


def _name_exact(name, song_kw):
    """歌名是不是就是这首歌：允许带括号附注，但绝不接受「一串歌名」的合集条目。

    「再见深海、连名带姓、归途有风、囍、…」这种直播歌切合集，以前靠包含关系
    就能算成贴合「囍」，于是一条合集把整个首位占了。这里要求整串相等，或去掉
    括号附注后相等，才算。比较前先去掉空白和标点，避免用户多打空格就匹配不上。
    """
    a = _compact(name).lower()
    b = _compact(song_kw).lower()
    if not a or not b:
        return False
    if a == b:
        return True
    return _compact(_HINT_RE.sub("", _kw_clean(name))).lower() == b


def _artist_hit(it, user_singers):
    """用户点名的歌手，这条算不算对上了（全名相等、互为包含都算）。"""
    a = it.get("artist") or ""
    for p in user_singers:
        p = (p or "").strip()
        if not p:
            continue
        if _sim(a, p) >= 0.82 or p.lower() in a.lower():
            return True
    return False


def _artist_exact(a, singers):
    """歌手是不是「就是这个人」：整串相等，忽略空格、大小写和括号里的附注。

    合唱（A&B）、feat.、多人拼盘一律不算。搜「孤勇者 陈奕迅」要的是陈奕迅本人
    那一条，不是「腾格尔&陈奕迅」这种 86 秒的综艺合辑 —— 以前这里靠「包含就算」
    放行，合唱版一路跟着升到首位，把真原唱挤到第二。
    """
    def norm(x):
        x = re.sub(r"[（(][^）)]*[）)]", "", str(x or ""))
        return re.sub(r"\s+", "", x).strip().lower()

    s = norm(a)
    if not s:
        return False
    for p in (singers or ()):
        q = norm(p)
        if q and s == q:
            return True
    return False


_MULTI_ARTIST_RE = re.compile(
    r"[&＆/,，、;；]|feat\.?|ft\.?|\bwith\b|合唱|对唱|重唱|合辑|群星|领唱", re.I)


def _is_solo_artist(a):
    """这个歌手是不是「一个人」：拼盘（A&B、feat.、「甲、乙」）一律不算。

    原唱那一层只收本人独唱：搜「孤勇者」时「腾格尔&陈奕迅」86 秒的综艺合辑
    不许挤到第 2、第 3 位，得让陈奕迅本人的各版本紧跟在原唱后面。
    """
    n = re.sub(r"[（(][^）)]*[）)]", "", str(a or "")).strip()
    if not n:
        return False
    return not _MULTI_ARTIST_RE.search(n)


def _one_song_name(name):
    """这条的歌名像不像「一首歌」：歌单合集、串烧、直播歌切这种长串不算。

    酷我上有人把整场直播的歌单塞进歌名（「再见深海、连名带姓、…、直播歌切」），
    它含「囍」两个字就靠包含关系混成了精确匹配，一条把整个首位占了。
    """
    n = _kw_clean(name)
    if not n:
        return False
    if len(n) > 24:
        return False
    if n.count("、") >= 2:
        return False
    if "+" in n:
        return False      # 「青丝+囍+烟花易冷+洒家」这种几首歌拼起来的串烧
    if "歌单" in n or "串烧" in n or "歌切" in n or "合集" in n:
        return False
    return True


def _song_tier(it, song_kw, user_singers, lx_singers, wy_hint):
    """结果分层：-1 用户点名的那个歌手  0 原唱（连同它的各种版本）
    1 其它同名  2 翻唱/改编  3 歌名对不上 / 根本不像单曲的杂项。

    点名歌手这一层是铁律：搜索框里写了「囍 咻咻满」，要的就是咻咻满那一版，
    哪怕站点把它标成翻唱，也不能被原唱葛东琪压到后面；反过来，咻咻满别的歌
    （解忧曲、胭脂阵）歌名对不上，一条都不许排到「囍」前面。
    """
    if not _one_song_name(it.get("name")):
        return 3          # 歌单合集/串烧：能列出来，但永远沉底
    if user_singers and _name_exact(it.get("name"), song_kw):
        if _artist_exact(it.get("artist"), user_singers):
            return -2         # 点名这位本人的那一条：最硬的一层，合唱挤不上来
        if _artist_hit(it, user_singers):
            return -1         # 带着他名字的合唱/拼盘：可以靠前，但让位于本人版
    # 歌名都对不上的是杂项，沉到最后（以前它还排在翻唱前面，把首位挤掉了）
    if _sim(it.get("name") or "", song_kw) < 0.32:
        return 3
    if _is_orig_artist(it, user_singers, lx_singers, wy_hint) and \
            _name_exact(it.get("name"), song_kw):
        # 原唱层只收「歌名就是这首歌」的，串烧标题不算；
        # 而且只收原唱本人的独唱 —— 合唱/拼盘落到下一层，排在本人各版本后面
        return 0 if _is_solo_artist(it.get("artist")) else 1
    if _is_cover(it):
        return 2
    return 1


def _song_rank(it, song_kw, user_singers=(), lx_singers=(), wy_hint=None):
    """排序打分：歌名贴不贴、是不是原唱的人、是不是版本变体，三件事一起算。

    站点那边的搜索结果基本按「热度」给，同名翻唱常常盖住原曲，所以光靠歌名匹配
    不够：音源曲库（官方版权）里出现过的歌手，优先当「原唱」看待，站点里同一个
    歌手的条目跟着提上来；伴奏/翻唱/DJ/现场这些版本变体一律往下压。
    """
    score = 0.0
    name = it.get("name") or ""
    artist = it.get("artist") or ""
    kw = song_kw or ""

    if kw and _kw_clean(name).lower() == _kw_clean(kw).lower():
        score += 100
    elif kw and name.lower().startswith(kw.lower()):
        score += 64
    elif kw and kw.lower() in name.lower():
        score += 40
    else:
        s = _sim(name, kw)
        if s >= 0.86:
            score += 46
        elif s >= 0.72:
            score += 24
        elif s >= 0.60:
            score += 10

    nz = _ver_noise(it, kw)
    if nz:
        # 变速版（1.3X/0.8x）比伴奏/现场更不像原曲，压得更狠一点
        score -= 60 if nz == "倍速" else 48
    elif "原唱" in (it.get("name") or ""):
        score += 18          # 标题里就写着「原唱」，多半是真原版
    elif not _HINT_RE.search(it.get("name") or ""):
        score += 12          # 标题干干净净、一个括号附注都没有：多半就是原版本身

    # 标题比关键词长出很多的，多半是「(某晚会)」「-《某某》主题曲」这类附注，
    # 真原版一般就叫那三个字
    extra = len(_kw_clean(name)) - len(_kw_clean(kw))
    if kw and extra > 4:
        score -= min(40, (extra - 4) * 5)

    for p in user_singers:
        p = (p or "").strip()
        if not p:
            continue
        s = _sim(artist, p)
        if s >= 0.98:
            score += 95
        elif s >= 0.85:
            score += 78
        elif s >= 0.72:
            score += 50
        elif p.lower() in artist.lower():
            score += 50
        # 歌手一字不差的那条排同层最前：搜「囍 咻咻满」时咻咻满本人要在
        # 「咻咻满/某某合唱」这类拼盘前面
        if _kw_clean(artist).lower() == _kw_clean(p).lower():
            score += 25
        # 本人独唱 > 合唱/拼盘：合唱条就算歌名歌手都对，也别压过独唱版
        if _artist_exact(artist, [p]):
            score += 45

    if not user_singers:
        # 网易云交叉线索：排最前的那个歌手最像原唱，次数多的算次一等的旁证
        if wy_hint:
            before = score
            for nm in (wy_hint.get("first") or []):
                if _sim(artist, nm) >= 0.9:
                    score += 40
                    break
            if score == before:
                for nm, c in (wy_hint.get("cnt") or {}).items():
                    if c >= 2 and _sim(artist, nm) >= 0.9:
                        score += 14
                        break
        for p in lx_singers:
            s = _sim(artist, p)
            if s >= 0.85:
                score += 72
                break
            if s >= 0.72 or (p and p.lower() in artist.lower()):
                score += 42
                break

    if it.get("src") in ("lx", "kg", "qs"):
        # 官方曲库那一路只有在「是原唱本人」时才吃满加分。酷狗/汽水里同样躺着
        # 成千上万的翻唱号，无差别 +38 等于把原唱挤下去（搜「孤勇者」时陈奕迅
        # 被一群翻唱压到第 9 位就是这么来的）。不是原唱的曲库条目只给一点点。
        score += 38 if _is_orig_artist(it, user_singers, lx_singers, wy_hint) else 10
    elif it.get("src") == "wy":
        score += 18          # 网易云这路主要补召回：它家对版权受限的歌会把翻唱排第一

    d = int(it.get("duration") or 0)
    if d <= 0:
        score -= 5           # 时长都没给，多半是残条
    elif d < 45:
        score -= 26          # 十几秒的多半是试听片段
    elif d < 100:
        score -= 18          # 一分来钟的「主歌」「片段版」同理，别压过整首
    elif d > 1200:
        score -= 12
    if it.get("src") == "lx" and 0 < d < 60:
        score -= 20          # 音源里那些 20 来秒的同名残条，别拿来冒充原曲

    if it.get("src") not in ("lx", "wy", "kg") and not (it.get("album") or "").strip():
        score -= 8           # 连专辑都没写，多半是抓来的杂条
    return score


def _dup_key(it):
    """去重用的键：同歌名 + 同歌手就算同一条（版本附注不参与，否则一个原版
    会和它的「(Live)」「(伴奏)」各算一条，列表里全是同一首歌的变体）。"""
    return (str(it.get("name") or "").strip().lower() + "|" +
            str(it.get("artist") or "").strip().lower())


def _upgrade(rows, pos, new):
    """同歌同歌手撞车时，用「更像原版」的那条替换已有那条。

    站点会把同一首歌的演唱会版和录音室版并列返回，谁先到谁占位；录音室那条
    标题干干净净（_ver_noise 为空），演唱会的带「演唱会/Live」附注。
    两条都干净时（常见于一条 1 分钟剪辑、一条整首），取时长更接近整首那条。
    返回 True 表示替换成功。
    """
    try:
        old = rows[pos]
        nz_old, nz_new = _ver_noise(old, ""), _ver_noise(new, "")
        if nz_old and not nz_new:
            rows[pos] = new
            return True
        if not nz_old and not nz_new:
            d_old = int(old.get("duration") or 0)
            d_new = int(new.get("duration") or 0)
            if 100 <= d_old <= 600 and 100 <= d_new <= 600 and d_new >= d_old + 20:
                rows[pos] = new          # 同名的整首顶掉剪辑残条
                return True
    except Exception:
        pass
    return False


def _site_row(p, it, seen=None):
    """把站点返回的一条转成内部结构（两家同一首歌只在第一次出现时保留）。"""
    minfo = [{
        "format": m.get("format", ""),
        "bitrate": str(m.get("bitrate", "")),
        "size": m.get("size", ""),
    } for m in (it.get("minfo") or [])]
    if not minfo:
        return None
    key = ((it.get("name") or "").strip().lower() + "|" +
           (it.get("artist") or "").strip().lower())
    if seen is not None:
        if key in seen:
            return None
        seen.add(key)
    return {
        "platform": p,
        "via": MUSIC_PLATFORMS.get(p, p),
        "songid": str(it.get("id")),
        "name": it.get("name") or "",
        "artist": it.get("artist") or "",
        "album": it.get("album_name") or "",
        "pic": it.get("pic_url") or "",
        "duration": int(float(it.get("duration") or 0)),
        "link": it.get("link") or "",
        "option": minfo,
        "best": _music_pick_minfo(minfo),
        "time": it.get("time") or 0,
        "sign": it.get("sign") or "",
    }


def _site_pages(p, kw, pages, start=1, meta=None):
    """站点连翻几页，返回 (行列表, 站点报的总数)。

    站点每页固定 20 条（size 传 50/100 也只给 20），要见后面的只能一页页翻；
    并发压到 2 并带一次重试，压太高会被站点限流，整页数据直接空掉。
    meta 用来标记这一路到底通没通，供搜歌时判断「两家是不是都挂了」。
    """
    def one(pg):
        ok = False
        for _ in (1, 2):
            try:
                d = _music_post("search", {"platform": p, "keyword": kw, "page": pg, "size": 20},
                                timeout=MUSIC_SRC_TIMEOUT)
            except Exception:
                d = None
            if d and d.get("code") == 0:
                ok = True
                data = d.get("data") or {}
                if data.get("list"):
                    return (data.get("list"), int(data.get("total") or 0), ok)
            time.sleep(0.4)
        return (None, 0, ok)

    # 站点每页只给 20 条，要见后面的只能一页页翻。三页让它三路一起翻，
    # 两路的话第三页要排到第二波，一次召回白等 0.4~1 秒；真被限流时的重试
    # 还在（每页各带一次），不至于整页丢掉。
    with ThreadPoolExecutor(max_workers=max(1, min(pages, 3))) as ex:
        got = list(ex.map(one, range(start, start + pages)))

    rows, total = [], 0
    idx = {}
    reached = False
    for lst, tt, ok in got:
        reached = reached or ok
        total = max(total, tt)      # 同一次搜索各页报的 total 一样，取最大最稳
        if not lst:
            continue      # 这一页没抓到，跳过就行，别连累后面几页
        for it in lst:
            r = _site_row(p, it)
            if not r:
                continue
            key = _dup_key(r)
            pos = idx.get(key)
            if pos is None:
                idx[key] = len(rows)
                rows.append(r)
            else:
                _upgrade(rows, pos, r)  # 同歌同歌手撞车：干净的版本顶掉带附注的
    if meta is not None:
        meta["ok"] = reached
    return rows, total


def _lx_search_items(keyword, slugs=None, limit=30, page=1, meta=None):
    """音源那一路：一次把「全部已装脚本」交给宿主，宿主内部并发搜，这里只收能播的。

    铁律：默认不传 slug。传了就只问那几个脚本（以前只问 feichangdao/suyin，
    其余十几个全漏，这才是「很多歌搜不到」的主因）；不传时宿主会把所有脚本的
    所有音源同时并发问一遍，一次请求拿全。
    这里只收「酷我」源的结果：网易云/QQ/酷狗那些 id 在取链环节未必认，列出来
    点了放不出声，宁可只要真能听的。
    """
    r = _lx_post("/search", {"keyword": keyword, "page": page, "limit": limit,
                             "slugs": _lx_enabled()},
                 timeout=MUSIC_SRC_TIMEOUT)
    if meta is not None:
        meta["ok"] = r is not None
    if not r:
        return []
    wanted = set(slugs) if slugs else None
    out, seen_kw, seen_qs = [], set(), set()
    for res in (r.get("results") or []):
        if not res.get("ok") or not res.get("count"):
            continue
        src = res.get("source")
        # qsvip 是「汽水 VIP」那条，id 跟汽水同族，统一当 qs 收；取链也回 qs 那条链
        if src not in ("kw", "qs", "qsvip"):
            continue
        if wanted and res.get("slug") not in wanted:
            continue
        for it in (res.get("data") or []):
            sid = str(it.get("id") or "").replace("MUSIC_", "").strip()
            if not sid.isdigit():
                continue
            if src == "kw":
                if sid in seen_kw:
                    continue
                seen_kw.add(sid)
                out.append({
                    "platform": "kuwo",
                    "via": "音源·酷我",
                    "src": "lx",
                    "lxsrc": "kw",
                    "songid": sid,
                    "name": it.get("name") or "",
                    "artist": it.get("singer") or "",
                    "album": it.get("albumName") or "",
                    "pic": it.get("img") or "",
                    "duration": _lx_interval_sec(it.get("interval")),
                    "link": "",
                    "option": [
                        {"format": "flac", "bitrate": "", "size": ""},
                        {"format": "mp3", "bitrate": "320", "size": ""},
                        {"format": "mp3", "bitrate": "128", "size": ""},
                    ],
                    "best": {"format": "flac", "bitrate": "", "size": ""},
                    "time": 0,
                    "sign": "",
                })
            else:
                if sid in seen_qs:
                    continue
                seen_qs.add(sid)
                out.append({
                    "platform": "qishui",
                    "via": "音源·汽水",
                    "src": "lx",
                    "lxsrc": "qs",
                    "songid": sid,
                    "name": it.get("name") or "",
                    "artist": it.get("singer") or "",
                    "album": it.get("albumName") or "",
                    "pic": it.get("img") or "",
                    "duration": _lx_interval_sec(it.get("interval")),
                    "link": "",
                    "option": [
                        {"format": "flac", "bitrate": "", "size": ""},
                        {"format": "mp3", "bitrate": "320", "size": ""},
                        {"format": "mp3", "bitrate": "128", "size": ""},
                    ],
                    "best": {"format": "flac", "bitrate": "", "size": ""},
                    "time": 0,
                    "sign": "",
                })
    return out


def _wy_search_items(keyword, limit=30, page=1, meta=None, timeout=None):
    """网易云官方搜索：第三个召回源，也是召回量最大的一路。

    以前只拿它来推断谁是原唱，搜出来的歌一条都不列——所以「很多歌搜不到」。
    它家的排序本身就靠谱（原唱常常就是第一条），条目 id 又能被 LX 的 wy 音源
    换成真直链（实测 3.5s 拿到 m701.music.126.net 的音频、拉流 206 audio/mpeg），
    所以这里直接把条目列进结果，播放走音源的 wy。
    """
    # 同一次搜索里，推断原唱、点名歌手补搜、反向补搜经常问的是同一个词，
    # 每次 0.3 秒的重复请求全白打。留 30 秒的记忆给同一进程内的后手用。
    mkey = (str(keyword), int(limit), int(page))
    hit = _WY_MEMO.get(mkey)
    if hit and hit[0] > time.time():
        if meta is not None:
            meta["ok"] = True
        return [dict(x) for x in hit[1]]
    try:
        off = max(0, (int(page) - 1) * int(limit))
        u = ("https://music.163.com/api/search/get?s=%s&type=1&offset=%d&limit=%d"
             % (urllib.parse.quote(_kw_clean(keyword)), off, int(limit)))
        req = urllib.request.Request(u, headers=_WY_HDR)
        with urllib.request.urlopen(req, timeout=timeout or MUSIC_SRC_TIMEOUT) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        if meta is not None:
            meta["ok"] = True
    except Exception as e:
        if meta is not None:
            meta["ok"] = False
            meta["err"] = str(e)[:80]
        return []
    out = []
    for s in ((d.get("result") or {}).get("songs") or []):
        sid = s.get("id")
        if not sid:
            continue
        artists = [a.get("name") or "" for a in (s.get("artists") or [])]
        opt = [{"format": "flac", "bitrate": "", "size": ""},
               {"format": "mp3", "bitrate": "320", "size": ""},
               {"format": "mp3", "bitrate": "128", "size": ""}]
        out.append({
            "platform": "wyy",
            "via": "网易云",
            "src": "wy",
            "lxsrc": "wy",
            "songid": str(sid),
            "name": s.get("name") or "",
            "artist": "、".join(x for x in artists if x),
            "album": (s.get("album") or {}).get("name") or "",
            "pic": "",
            "duration": int((s.get("duration") or 0) // 1000),
            "link": "",
            "option": opt,
            "best": dict(opt[0]),
            "time": 0,
            "sign": "",
        })
    _WY_MEMO[mkey] = (time.time() + 30, [dict(x) for x in out])
    if len(_WY_MEMO) > 64:
        for k in [k for k, v in _WY_MEMO.items() if v[0] <= time.time()]:
            _WY_MEMO.pop(k, None)
    return out


# 酷狗那一路以前只装了「取链」脚本，一个能搜的都没有（宿主里 kg 的 search 列表是空的），
# 所以搜歌结果里从来没出现过酷狗。官方这个公开搜索接口不用登录，返回的 hash 正好就是
# 取链要的那个 id（32 位），拿它补召回最省事。
_KG_SEARCH_API = "https://mobiles.kugou.com/api/v3/search/song"
_KG_HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Referer": "https://www.kugou.com/",
}


def _kg_search_items(keyword, limit=30, page=1, meta=None, timeout=None):
    """酷狗召回：直接问官方公开搜索接口，返回 hash（即取链 id）。

    只给 320k / 128k 两档：酷狗的无损档实测整文件带坏帧（ffmpeg 全轨解码报错），
    列出来点了也放不成，不如不给。
    """
    try:
        qs = urllib.parse.urlencode({
            "format": "json",
            "keyword": _kw_clean(keyword),
            "page": max(1, int(page)),
            "pagesize": max(1, min(30, int(limit))),
            "showtype": 1,
        })
        u = _KG_SEARCH_API + "?" + qs
        req = urllib.request.Request(u, headers=_KG_HDR)
        with urllib.request.urlopen(req, timeout=timeout or MUSIC_SRC_TIMEOUT) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        if meta is not None:
            meta["ok"] = True
    except Exception as e:
        if meta is not None:
            meta["ok"] = False
            meta["err"] = str(e)[:80]
        return []
    out, seen = [], set()
    for it in (((d.get("data") or {}).get("info")) or []):
        h = str(it.get("hash") or "").strip().lower()
        if not h or h in seen:
            continue
        seen.add(h)
        opt = [{"format": "mp3", "bitrate": "320", "size": ""},
               {"format": "mp3", "bitrate": "128", "size": ""}]
        out.append({
            "platform": "kugou",
            "via": "酷狗",
            "src": "kg",
            "lxsrc": "kg",
            "songid": h,
            "albumid": str(it.get("album_id") or ""),
            "name": it.get("songname") or "",
            "artist": it.get("singername") or "",
            "album": it.get("album_name") or "",
            "pic": "",
            "duration": int(it.get("duration") or 0),
            "link": "",
            "option": opt,
            "best": dict(opt[0]),
            "time": 0,
            "sign": "",
        })
    return out


@router.get("/api/music/platforms")
def api_music_platforms(request: Request):
    check_auth(request)
    return {"platforms": [{"key": k, "label": v} for k, v in MUSIC_PLATFORMS.items()],
            "lx": _lx_alive()}


@router.get("/api/music/sources")
def api_music_sources(request: Request):
    check_auth(request)
    d = _mdl_saved()
    age = int(time.time() - (d.get("generated_at") or 0)) if d else -1
    return {"ok": bool(d), "age": age, "stale": (age < 0 or age > MDL_TTL),
            "busy": _MDL_ST["busy"], "err": _MDL_ST["err"], "data": d}


@router.post("/api/music/sources/sync")
def api_music_sources_sync(request: Request):
    check_auth(request)
    _MDL_ST["busy"] = False
    try:
        d = _mdl_sync()
    except Exception as ex:
        return {"ok": False, "err": str(ex)[:200]}
    _MDL_ST["at"] = time.time()
    return {"ok": True, "platforms": len(d["platforms"])}
_WY_HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Referer": "https://music.163.com/",
}


_ORIG_TAG_RE = re.compile(r"原唱\s*[:：]\s*([^\[\]\(\)（）【】\|/·]+)")


def _wy_artist_hint(kw, timeout=None):
    """问网易云一句「这首歌到底谁在发」：它在自己的排序里排最前的那个歌手最像原唱。

    只拿来做排序参照，绝不把网易云的条目掺进结果里——它那些版权歌的外链
    十有五六返回 404，列出来只会让人点了放不出声。
    返回 {"first": [...第一个合格条目的歌手...], "cnt": {歌手: 出现次数},
          "orig": "标题里「原唱: xxx」写明的那位（最硬的线索）"}。
    """
    try:
        q = urllib.parse.quote(_kw_clean(kw))
        u = "https://music.163.com/api/search/get?s=%s&type=1&offset=0&limit=30" % q
        req = urllib.request.Request(u, headers=_WY_HDR)
        with urllib.request.urlopen(req, timeout=timeout or MUSIC_SRC_TIMEOUT) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return {}
    songs = (d.get("result") or {}).get("songs") or []
    cnt, first, orig = {}, [], ""
    for s in songs:
        # 「原唱: 某某」这种标注不跟着变体过滤走：钢琴版/伴奏版上也常写着真原唱，
        # 网易云排序第一条反倒可能是热心网友的翻唱。
        m = _ORIG_TAG_RE.search((s.get("name") or "") + " " +
                                ((s.get("album") or {}).get("name") or ""))
        if m and not orig:
            nm = re.sub(r"\s+", " ", m.group(1)).strip(" -·")
            if nm and _sim(nm, kw) < 0.9:
                orig = nm
        if _sim(s.get("name"), kw) < 0.9:
            continue
        alb = (s.get("album") or {}).get("name") or ""
        if _ver_noise({"name": s.get("name"), "album": alb}, kw):
            continue
        names = [(a.get("name") or "").strip() for a in (s.get("artists") or [])]
        names = [n for n in names if n]
        if not first:
            first = names
        for nm in names:
            cnt[nm] = cnt.get(nm, 0) + 1
    return {"first": first, "cnt": cnt, "orig": orig} if (first or cnt or orig) else {}


_MUSIC_CACHE = {}
_MUSIC_CACHE_TTL = 90.0
# 网易云搜索的短记忆：同一轮搜索里要给「原唱推断/点名歌手/反向补搜」各问一次，
# 每次都 0.3 秒，全记下来共用一份。
_WY_MEMO = {}


def _mcache_get(key):
    v = _MUSIC_CACHE.get(key)
    if not v:
        return None
    if time.time() - v[0] > _MUSIC_CACHE_TTL:
        _MUSIC_CACHE.pop(key, None)
        return None
    return v[1]


def _mcache_put(key, val):
    if len(_MUSIC_CACHE) > 60:
        _MUSIC_CACHE.clear()
    _MUSIC_CACHE[key] = (time.time(), val)


def _music_alive(row, timeout=10):
    """这条到底能不能出声：真去要一次流（不读内容、立即关掉）。

    站点上偶尔会有 id 失效的条目，排在第一也会点了没声音，所以前几名要先验一遍。
    音源/网易云来的条目必须回它自己的源去验；拿站点接口换个空回来不代表这条是哑的，
    照旧判「不能放」就会把排第一的原唱顶下去（「夜曲」周杰伦被阿杰的翻唱挤掉就是这样）。
    """
    lxsrc = row.get("lxsrc") or ("kw" if row.get("src") == "lx" else "")
    try:
        best = row.get("best") or {}
        hdr = {"User-Agent": MUSIC_HDR["User-Agent"]}
        up, _engine, _t = _music_open_best(
            row.get("platform"), row.get("songid"),
            best.get("format") or "mp3", best.get("bitrate") or "320",
            row.get("time") or 0, row.get("sign") or "",
            _music_size_bytes(best.get("size") or ""), hdr,
            row.get("name") or "", row.get("artist") or "",
            timeout=timeout, prefer_lx=bool(lxsrc), lx_source=lxsrc,
            album=row.get("album") or "")
        up.close()
        return True
    except Exception:
        # 音源/网易云来的条目：直链是现取的，探测失败不代表它哑（多半是被拒或超时）。
        # 以前一律判哑，结果把排第一的真原唱顶下去，换上来一条同名片段。
        return bool(lxsrc) or (row.get("src") in ("wy", "lx"))


def _wy_find_artist(song_kw, singer, pages=6, limit=40, deadline=None, timeout=None):
    """网易云里点名歌手的那一版常常排在几十上百条之后。

    「囍 | 咻咻满」实测排在「囍」的搜索结果第 168 位（id 2052697299），只取
    第一页永远捡不到，于是用户明明写了歌手名，搜出来却是原唱和一堆别家翻唱。
    这里按歌名翻几页，只把「歌名一字不差 + 歌手对上」的那几条捞回来，找到就停。
    deadline 是整次搜索的截止时间，到点就不再往后翻，避免补召回拖死搜索。
    """
    got = []
    for pg in range(1, max(1, int(pages)) + 1):
        if deadline is not None and time.time() >= deadline:
            break
        tmo = timeout or MUSIC_SRC_TIMEOUT
        if deadline is not None:
            tmo = max(0.3, min(tmo, deadline - time.time()))
        try:
            rows = _wy_search_items(song_kw, limit, pg, timeout=tmo)
        except Exception:
            break
        if not rows:
            break
        for it in rows:
            if _artist_hit(it, [singer]) and _name_exact(it.get("name"), song_kw):
                got.append(it)
        if got:
            break
    return got


_SUG_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"}


def _sug_wy(kw, n=8):
    """网易云的搜索联想：歌曲 / 专辑 / 歌手都收，凑够下拉的候选。"""
    body = urllib.parse.urlencode({"s": kw, "limit": n}).encode()
    hdr = dict(_SUG_UA, **{"Content-Type": "application/x-www-form-urlencoded",
                           "Referer": "https://music.163.com/"})
    try:
        req = urllib.request.Request("https://music.163.com/api/search/suggest/web",
                                     data=body, headers=hdr)
        with urllib.request.urlopen(req, timeout=3) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        res = d.get("result") or {}
        out = []
        for s in (res.get("songs") or []):
            nm = (s.get("name") or "").strip()
            ar = " / ".join(x.get("name") or "" for x in (s.get("artists") or []) if x.get("name"))
            if nm:
                out.append({"text": (nm + " " + ar).strip(), "name": nm, "artist": ar,
                            "kind": "song", "from": "wy"})
        for a in (res.get("albums") or []):
            nm = (a.get("name") or "").strip()
            ar = ((a.get("artist") or {}).get("name") or "").strip()
            if nm:
                out.append({"text": nm, "name": nm, "artist": ar, "kind": "album", "from": "wy"})
        for a in (res.get("artists") or []):
            nm = (a.get("name") or "").strip()
            if nm:
                out.append({"text": nm, "name": nm, "artist": "", "kind": "artist", "from": "wy"})
        return out
    except Exception:
        return []


def _sug_qq(kw, n=8):
    """QQ 音乐的 smartbox 联想。"""
    url = ("https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg?key=%s&format=json"
           % urllib.parse.quote(kw))
    try:
        req = urllib.request.Request(url, headers=dict(_SUG_UA, Referer="https://y.qq.com/"))
        with urllib.request.urlopen(req, timeout=3) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        data = d.get("data") or {}
        out = []

        def _sing(v):
            """QQ 的 singer 有时是字符串、有时是数组，两种都得认。"""
            if isinstance(v, str):
                return v.strip()
            return " / ".join((x.get("name") or "") for x in (v or []) if isinstance(x, dict))

        for s in ((data.get("song") or {}).get("itemlist") or []):
            nm = (s.get("name") or "").strip()
            ar = _sing(s.get("singer"))
            if nm:
                out.append({"text": (nm + " " + ar).strip(), "name": nm, "artist": ar,
                            "kind": "song", "from": "qq"})
        for a in ((data.get("album") or {}).get("itemlist") or []):
            nm = (a.get("name") or "").strip()
            if nm:
                out.append({"text": nm, "name": nm, "artist": _sing(a.get("singer")),
                            "kind": "album", "from": "qq"})
        for a in ((data.get("singer") or {}).get("itemlist") or []):
            nm = (a.get("name") or "").strip()
            if nm:
                out.append({"text": nm, "name": nm, "artist": "", "kind": "artist", "from": "qq"})
        return out
    except Exception:
        return []


@router.get("/api/music/suggest")
def api_music_suggest(request: Request, q: str = ""):
    """搜索框联想：网易云 + QQ 两路并发，2.5 秒拿不到就只给已有的那路。

    以前搜歌只能自己敲全名，敲错一个字就搜不到；这个接口只回歌名+歌手，
    前端点一下就把词填进搜索框直接搜。
    """
    check_auth(request)
    kw = (q or "").strip()
    if not kw:
        return {"items": []}
    out, seen = [], set()
    ex = ThreadPoolExecutor(max_workers=2)
    try:
        futs = [ex.submit(_sug_wy, kw), ex.submit(_sug_qq, kw)]
        for f in as_completed(futs, timeout=3.2):
            try:
                for it in (f.result() or []):
                    k = (it["text"], it["kind"])
                    if k in seen:
                        continue
                    seen.add(k)
                    out.append(it)
            except Exception:
                continue
    except Exception:
        pass
    finally:
        ex.shutdown(wait=False)
    # 歌曲优先，其次专辑、歌手：用户敲字多半是想找一首歌
    order = {"song": 0, "album": 1, "artist": 2}
    out.sort(key=lambda x: order.get(x.get("kind"), 3))
    return {"items": out[:12]}


@router.get("/api/music/search")
def api_music_search(request: Request, q: str = "",
                     platform: str = "", page: int = 1):
    """在线搜歌：站点（酷我/网易云）负责召回，音源曲库补精确的原版。

    关键词「整串」和「退化成纯歌名」两轮都要搜，结果并起来去重——站点对
    「歌名-歌手」这种整串几乎搜不出东西，以前只要音源给了两三条就停下，
    结果一大批歌等于根本没搜到。
    """
    check_auth(request)
    keyword = _kw_clean(q)
    if not keyword:
        raise HTTPException(400, "先输入歌名或歌手")
    plats = [platform] if platform in MUSIC_PLATFORMS else list(MUSIC_PLATFORMS)
    # 「站点」那家的网易云接口常年 code=-1（实测 2026-11-29 三页全挂），而网易云本身
    # 已经有官方直搜那一路（_wy_search_items，40 条、0.4 秒、还带 id 可换直链）。
    # 留着它只会每页白等 0.3 秒再睡 0.4 秒重试，把 2.9 秒的主召回拖成药引子。
    plats = [p for p in plats if p not in MUSIC_SITE_DEAD] or ["kuwo"]
    ck = (keyword, page, ",".join(plats))
    hit = _mcache_get(ck)
    if hit:
        return hit

    terms = _search_terms(keyword)
    parts = _kw_parts(keyword)
    PER_PLATFORM_PAGES = 3
    p_start = (page - 1) * PER_PLATFORM_PAGES + 1

    seen = set()          # 全程一套去重表：换词也共用，同一首只留一条
    seen_idx = {}         # 同一个键落在 out 的第几位，撞车时好就地换成更好的那条
    out, total, errs = [], 0, []
    deadline = time.time() + MUSIC_SEARCH_BUDGET   # 整次搜索的总预算
    # 点名了歌手（「歌名 歌手」两段）时，把两轮召回的截止时间提前一点，留一段预算给
    # 后面「点名歌手的精确版」那一步（_wy_find_artist）。以前主轮把 12 秒吃干净，
    # 那一步永远轮不到跑，纯原版就整条消失在结果里。
    _rounds_end = deadline - (MUSIC_ARTIST_RESERVE if len(parts) >= 2 else 0.0)
    src_ok = set()                                 # 哪些音源真的通了
    # 搜歌要快：整串 + 退化歌名两轮足够了，第三轮带来的只是重复结果
    rounds = [terms[0]] if page > 1 else terms[:2]

    def _src_label(k):
        if k == "wy":
            return "网易云"
        if k == "lx":
            return "音源"
        if k == "kg":
            return "酷狗"
        return MUSIC_PLATFORMS.get(k, k)

    def _tmo(cap=None, until=None):
        """这一路还能等多久：单路上限和总预算取小。"""
        left = (until or deadline) - time.time()
        return max(0.3, min(cap or MUSIC_SRC_TIMEOUT, left))

    def _tmo_rounds(cap=None):
        """主轮召回用的时限，比总预算早一点收手，好把尾巴留给点名歌手的精确查找。"""
        return _tmo(cap, until=_rounds_end)

    def _dedup_key(it):
        return (str(it.get("name") or "").strip().lower() + "|" +
                str(it.get("artist") or "").strip().lower())

    def _one_round(term, pn, st, tmo=None):
        """一轮里的各音源并行跑，谁慢就不再等它，结果照样合并。"""
        tmo = tmo or _tmo()
        metas = {p: {} for p in plats}
        metas["lx"], metas["wy"], metas["kg"] = {}, {}, {}
        vals = {}
        ex = ThreadPoolExecutor(max_workers=len(plats) + 3)
        try:
            futs = {
                ex.submit(_lx_search_items, term, None, 40, page, metas["lx"]): "lx",
                ex.submit(_wy_search_items, term, 40, page, metas["wy"]): "wy",
                ex.submit(_kg_search_items, term, 30, page, metas["kg"]): "kg",
            }
            for p in plats:
                # 站点这一路只在本路内部去重（_site_pages 自己维护），全局去重留给
                # _merge：以前把全局 seen 传进来，_site_row 先把 key 记满，_merge 再
                # 检查就每条都算重复，整路结果被吞掉（酷我的录音室原版就是这么丢的）。
                futs[ex.submit(_site_pages, p, term, pn, st, metas[p])] = p
            done, pending = wait(list(futs), timeout=tmo)
            timed_out = set()
            for f in pending:
                f.cancel()
                k = futs[f]
                timed_out.add(k)
                metas[k]["ok"] = False
                errs.append("%s：超过 %.1f 秒未返回，已跳过" % (_src_label(k), tmo))
            for f in done:
                k = futs[f]
                try:
                    vals[k] = f.result()
                except Exception as e:
                    metas[k]["ok"] = False
                    errs.append("%s：%s" % (_src_label(k), str(e)[:80]))
        finally:
            ex.shutdown(wait=False)    # 慢的那路让它自己在后台结束，不拖住响应
        for k, m in metas.items():
            if k in timed_out:
                continue               # 后台线程晚到的状态不再采信
            if m.get("ok"):
                src_ok.add(k)
            elif m.get("err"):
                errs.append("%s：%s" % (_src_label(k), m["err"]))
        lx_items = vals.get("lx") or []
        wy_items = vals.get("wy") or []
        kg_items = vals.get("kg") or []
        got = []
        for p in plats:
            rows, tt = vals.get(p) or ([], 0)
            got.append((p, rows, tt))
        return lx_items, wy_items, kg_items, got

    def _merge(round_results):
        nonlocal total
        for lx_items, wy_items, kg_items, got in round_results:
            for p, rows, tt in got:
                total = max(total, tt)
                for it in rows:
                    key = _dedup_key(it)
                    pos = seen_idx.get(key)
                    if pos is None:
                        seen_idx[key] = len(out)
                        seen.add(key)
                        out.append(it)
                    else:
                        _upgrade(out, pos, it)
            # 网易云官方这路：召回最大，排序也最像人话（原唱常在第一条）
            for it in wy_items:
                key = _dedup_key(it)
                pos = seen_idx.get(key)
                if pos is None:
                    seen_idx[key] = len(out)
                    seen.add(key)
                    out.append(it)
                else:
                    _upgrade(out, pos, it)
            # 酷狗那一路：官方曲库带 hash，取链直接用得上
            for it in kg_items:
                key = _dedup_key(it)
                pos = seen_idx.get(key)
                if pos is None:
                    seen_idx[key] = len(out)
                    seen.add(key)
                    out.append(it)
                else:
                    _upgrade(out, pos, it)
            # LX 音源那一路：同歌名同歌手的已经在上面见过，这里只补新的
            for it in lx_items:
                key = _dedup_key(it)
                pos = seen_idx.get(key)
                if pos is None:
                    seen_idx[key] = len(out)
                    seen.add(key)
                    out.append(it)
                else:
                    _upgrade(out, pos, it)

    # 两轮词一起跑：串行时要等两轮里最慢的站点，整串搜歌能拖到十几秒。
    # 第二轮只是「补漏」（第一轮整串假命中太少时才用得上），只翻一页就够 ——
    # 让它也翻三页，等于把站点再压三遍，搜索白白多等一秒多。
    plans = [(term,
              PER_PLATFORM_PAGES if ri == 0 else 1,
              p_start if ri == 0 else 1)
             for ri, term in enumerate(rounds)]
    with ThreadPoolExecutor(max_workers=max(1, len(plans))) as ex:
        round_results = list(ex.map(lambda a: _one_round(*a, tmo=_tmo_rounds()), plans))
    _merge(round_results)

    errs = list(dict.fromkeys(errs))
    if not out:
        if not (src_ok & (set(plats) | {"kg"})):
            # 一家都没通：别静默返回空列表，明确告诉前端是搜索失败
            detail = "；".join(errs) if errs else "两家音源都没有返回结果"
            raise HTTPException(502, "搜索失败：%s。请稍后重试或换个关键词" % detail)
        return {"platform": ",".join(plats), "keyword": keyword, "used": terms[0],
                "total": 0, "items": [], "errors": errs}

    # 输入里哪一段才是歌名（「周杰伦 夜曲」也要认出「夜曲」）
    song_kw = _pick_song_kw(parts, out) or terms[0]
    # 「整条标题命中」优先：用户把带括号的完整标题打进来（还常在括号前后多打空格），
    # 池里确实有同名条目时，就按整条来排。否则 _pick_song_kw 只认最像的那个短词
    # （「孤城 (空灵鼓版梦幻 DJ)」被认成「孤城」），精确版本反而被当成 DJ 变体压到后面，
    # 用户看到的就是"搜了但都不是这首歌"。这种情况下整串就是一个歌名，
    # 不能再把「空灵鼓版梦幻」「DJ」这些片段当歌手提示，否则会被 DJ 号抢排位。
    # 只对「带括号的输入」认整条标题：像「晴天 周杰伦」这种两段式，曲库里真的有
    # 名叫《晴天周杰伦》的搬运条目，若也当整条会误伤点名歌手那条铁律。
    has_br = bool(re.search(r"[()（）【】\[\]《》]", _kw_clean(keyword)))
    full_kw = _compact(_kw_clean(keyword)).lower()
    title_kw = _title_norm(_kw_clean(keyword))
    full_hit = has_br and bool(title_kw) and full_kw != _compact(song_kw).lower() and \
        any(_title_norm(it.get("name") or "") == title_kw for it in out[:600])
    if full_hit:
        song_kw = _kw_clean(keyword)
        user_singers = []
    else:
        user_singers = [p for p in parts if p and p != song_kw]
    # 不管有没有点名歌手都要问一句「这首歌原唱是谁」：点名歌手时结果排 -1 层，
    # 但 0 层（原唱）还得靠这个信号，不然用户点名的人没有这版时，首条会变成
    # 随便一条同名翻唱，而不是原唱。剩余预算不够就直接跳过，别把搜索拖住。
    left = deadline - time.time()
    # 尾部这几件事互不依赖：问「原唱是谁」、按「歌手 歌名」反向补一轮、把点名歌手
    # 那一堆条目捞回来。以前它们串着排队，各要 0.3~1.4 秒，《漠河舞厅》一次搜索
    # 光尾巴就吃掉 2.5 秒（2.93→5.39s 全在这三步上）。现在一起发出去，各自超时。
    lx_singers = []
    orig_guess = None
    if not user_singers:
        # 没点名歌手、网易云那边也问不到时，退而用官方曲库里「歌名一字不差」的歌手当参照。
        # 只用严格相等：像「孤勇者 (学生版)」这种也够 0.9 相似，松着来会把翻唱
        # 当成原唱，反而把它们顶到前面。
        # 而且只认「音源（酷我官方曲库）」这一路：酷狗/汽水里翻唱号同样一抓一大把，
        # 全收进来就等于人人都是原唱，这个信号就废了。按条数从多到少排，取头一个
        # 先比（顺序固定，不会像 set 那样每次跑出不同的第一条）。
        by_cnt = {}
        for it in out:
            # 只认「酷我官方曲库」那一路（lxsrc=kw）：酷狗和汽水的条目 src 也写着 lx，
            # 一起算进来等于把翻唱号也当原唱（搜「孤勇者」时一堆汽水翻唱拿满分）。
            if it.get("lxsrc") == "kw" and \
                    _kw_clean(it.get("name") or "").lower() == _kw_clean(song_kw).lower():
                a = (it.get("artist") or "").strip()
                if a:
                    by_cnt[a] = by_cnt.get(a, 0) + 1
        lx_singers = [k for k, _ in sorted(by_cnt.items(), key=lambda kv: -kv[1])]
        # 再补一条统计学线索：同一首歌下条目最多的那位，基本就是原唱 —— 官方会
        # 把原唱连同伴奏/变速/Live 一整套一起上，翻唱号通常只有一条。搜「等你归来」
        # 时宁缺等一堆翻唱按热度挤在最前，程响的原版反倒沉到后面，就是缺这个信号。
        _GENERIC = ("纯音乐", "群星", "未知", "翻唱", "网络歌手", "华语群星")
        cnt = {}
        for it in out:
            if _sim(it.get("name") or "", song_kw) >= 0.86:
                a = (it.get("artist") or "").strip()
                if a and not _MULTI_ARTIST_RE.search(a) and a not in _GENERIC:
                    cnt[a] = cnt.get(a, 0) + 1
        ranked = sorted(cnt.items(), key=lambda kv: -kv[1])
        if ranked:
            top_n, top_c = ranked[0]
            second_c = ranked[1][1] if len(ranked) > 1 else 0
            if top_c >= 3 and top_c >= second_c * 1.8:
                orig_guess = top_n
    if orig_guess:
        lx_singers = [orig_guess] + [x for x in lx_singers if x != orig_guess]

    # 没点名歌手但猜出了原唱：再补一次「这位 + 歌名」的精确搜索，把他那一堆
    # 官方条目（含伴奏/变速/Live 和真正的整首时长）捞回来，别只靠恰好命中的那一条。
    finders = list(user_singers) or ([orig_guess] if orig_guess else [])
    # 点名了歌手：再按「歌手 歌名」反着搜一轮，把那个人的版本捞回池子里。
    # 站点对「囍 咻咻满」这种整串经常一条都不给；不补这一轮，有时候他的版本根本
    # 就没被召回来，后面排序再准也是空的。
    # 但池子里已经有「这位 + 歌名」的整条了，这一轮就纯属白跑 1.3 秒 —— 跳过。
    have_singer = False
    for _it in out:
        if _name_exact(_it.get("name") or "", song_kw) and \
                finders and _artist_exact(_it.get("artist") or "", finders[:1]):
            have_singer = True
            break

    tail = ThreadPoolExecutor(max_workers=3)
    hint_fut = (tail.submit(_wy_artist_hint, song_kw,
                            max(0.3, min(MUSIC_SRC_TIMEOUT, left)))
                if left > 0.3 else None)
    alt_fut = art_fut = None
    if finders and page == 1 and deadline - time.time() > 0.3:
        alt = (finders[0].strip() + " " + song_kw).strip()
        if (not have_singer) and alt and alt.lower() != terms[0].lower():
            alt_fut = tail.submit(_one_round, alt, 1, 1, _tmo())
        # 点名那位已经在池子里躺着，就别再翻网易云六页去找他了（这一趟要 1.8 秒）；
        # 只有「没点名、靠统计猜出来」的情况才值得补，好把他那一堆版本捞全。
        if not have_singer:
            art_fut = tail.submit(lambda: list(_wy_find_artist(
                song_kw, finders[0], 3, 40, deadline=deadline)))

    wy_hint = {}
    if hint_fut is not None:
        try:
            wy_hint = hint_fut.result(
                timeout=max(0.3, min(MUSIC_SRC_TIMEOUT, deadline - time.time()))) or {}
        except Exception:
            wy_hint = {}

    if alt_fut is not None:
        try:
            lx_more, wy_more, kg_more, more = alt_fut.result(
                timeout=max(0.5, deadline - time.time()))
            _merge([(lx_more, wy_more, kg_more, more)])
        except Exception:
            pass

    if art_fut is not None:
        try:
            _art_rows = art_fut.result(timeout=max(0.3, deadline - time.time()))
        except Exception:
            _art_rows = []
        for _it2 in _art_rows:
            key = (_it2["name"].strip().lower() + "|" + _it2["artist"].strip().lower())
            if not key.strip("|") or key in seen:
                continue
            seen.add(key)
            seen_idx[key] = len(out)
            out.append(_it2)
    tail.shutdown(wait=False)

    for _i, _it in enumerate(out):
        _it["_ord"] = _i        # 记下站点给的原始顺序，当「热度」用
    out.sort(key=lambda it: (
        _song_tier(it, song_kw, user_singers, lx_singers, wy_hint),
        -_song_rank(it, song_kw, user_singers, lx_singers, wy_hint),
        it.get("_ord", 0)))

    # 第一名先验一下能不能出声：站点上偶尔有条目 id 失效，排第一却是哑的。
    # 换人只许换「同一层、分数几乎一样」的等价条目：以前是只要前几名里有条能放
    # 就把它提到首位，结果把排第一的原唱换成了一条同名合唱片段。
    if page == 1 and len(out) > 2:
        left = deadline - time.time()
        if left > 0.5:
            def _verify(rows):
                # 在副本上试听：超时被放弃时，原列表也不能被后台线程改到
                rows = list(rows)
                at = min(MUSIC_SRC_TIMEOUT, max(0.0, deadline - time.time()))
                if at <= 0.3 or _music_alive(rows[0], timeout=at):
                    return rows
                t0 = _song_tier(rows[0], song_kw, user_singers, lx_singers, wy_hint)
                s0 = _song_rank(rows[0], song_kw, user_singers, lx_singers, wy_hint)
                for i in range(1, min(4, len(rows))):
                    at = min(MUSIC_SRC_TIMEOUT, max(0.0, deadline - time.time()))
                    if at <= 0.3:
                        break
                    ti = _song_tier(rows[i], song_kw, user_singers, lx_singers, wy_hint)
                    si = _song_rank(rows[i], song_kw, user_singers, lx_singers, wy_hint)
                    if ti == t0 and (s0 - si) <= 12 and \
                            _music_alive(rows[i], timeout=at):
                        rows.insert(0, rows.pop(i))
                        break
                return rows
            ex = ThreadPoolExecutor(max_workers=1)
            fut = ex.submit(_verify, out)
            try:
                # 试听只是提质，超了就用原顺序，绝不能再拖住响应
                out = fut.result(timeout=max(0.5, left))
            except Exception:
                pass
            finally:
                ex.shutdown(wait=False)
    if total < len(out):
        total = len(out)     # 音源那一路没有总数，至少不能比已列出的小
    errs = list(dict.fromkeys(errs))
    res = {"platform": ",".join(plats), "keyword": keyword, "used": song_kw,
           "total": total, "items": out, "errors": errs}
    if page == 1:
        _mcache_put(ck, res)    # 同一个词反复搜不用每次去打站点，也免得被它限流
    return res


@router.get("/api/music/stream")
def api_music_stream(request: Request, platform: str = "kuwo", songid: str = "",
                     format: str = "mp3", bitrate: str = "320",
                     ts: int = Query(0, alias="time"), sign: str = "",
                     size: str = "", name: str = "", artist: str = "", src: str = "",
                     lxsrc: str = "", album: str = ""):
    """把第三方直链转成我们自己的可播放流（支持 Range，能拖进度）。"""
    check_auth(request)
    expect = _music_size_bytes(size)
    rng = request.headers.get("range", "")
    hdr = {"User-Agent": MUSIC_HDR["User-Agent"]}
    if rng:
        hdr["Range"] = rng

    # 站点偶发只给十几秒的试听片段，这里会重取；实在不行自动换 LX 音源顶上
    up, engine, _tried = _music_open_best(platform, songid, format, bitrate, ts, sign,
                                          expect, hdr, name, artist,
                                          prefer_lx=bool(lxsrc), lx_source=lxsrc,
                                          album=album)

    # 上游不一定认 Range：站点那家会乖乖回 206，汽水那条中转却是「无视 Range、直接 200 全量」。
    # 对浏览器来说，200 又没 Content-Range 就等于「这个流不能寻址」，Chrome 的媒体栈会直接
    # 判播放失败并反复重试（日志里同一条歌连着 4 次 200 就是这么来的，用户看到的就是
    # 「点了听不了」）。所以客户端要 Range、上游没给 206 时，这里自己跳过前 start 字节，
    # 补上 206 与 Content-Range/Content-Length，浏览器才会认。
    total = None
    _cl = up.headers.get("Content-Length")
    if _cl and str(_cl).strip().isdigit():
        total = int(str(_cl).strip())
    r_start = r_end = None
    if rng and total:
        _m = re.match(r"bytes=(\d+)-(\d*)\s*$", rng.strip())
        if _m:
            r_start = int(_m.group(1))
            r_end = int(_m.group(2)) if _m.group(2) else total - 1
    slice_left = None
    status = 206 if rng and up.status == 206 else 200
    headers = {
        "Content-Type": up.headers.get("Content-Type") or "audio/mpeg",
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
        "X-Music-Engine": urllib.parse.quote(engine),
    }
    for k in ("Content-Length", "Content-Range"):
        v = up.headers.get(k)
        if v:
            headers[k] = v
    if r_start is not None and up.status != 206 and 0 <= r_start < total:
        r_end = min(r_end, total - 1)
        skipped = 0
        while skipped < r_start:
            _chunk = up.read(min(64 * 1024, r_start - skipped))
            if not _chunk:
                break
            skipped += len(_chunk)
        if skipped >= r_start:
            status = 206
            slice_left = r_end - r_start + 1
            headers["Content-Range"] = "bytes %d-%d/%d" % (r_start, r_end, total)
            headers["Content-Length"] = str(slice_left)

    def _iter():
        left = slice_left
        try:
            while True:
                if left is not None and left <= 0:
                    break
                chunk = up.read(64 * 1024 if left is None else min(64 * 1024, left))
                if not chunk:
                    break
                if left is not None:
                    left -= len(chunk)
                yield chunk
        finally:
            up.close()

    return StreamingResponse(_iter(), status_code=status, headers=headers,
                             media_type=headers["Content-Type"])


@router.get("/api/music/download")
def api_music_download(request: Request, platform: str = "kuwo", songid: str = "",
                       format: str = "mp3", bitrate: str = "320",
                       ts: int = Query(0, alias="time"), sign: str = "",
                       name: str = "", artist: str = "", size: str = "", src: str = "",
                       lxsrc: str = "", album: str = ""):
    """浏览器下载：原样拉一份，文件名用 歌名 - 歌手。"""
    check_auth(request)
    expect = _music_size_bytes(size)
    up, engine, _tried = _music_open_best(platform, songid, format, bitrate, ts, sign,
                                          expect, {"User-Agent": MUSIC_HDR["User-Agent"]},
                                          name, artist, prefer_lx=bool(lxsrc),
                                          lx_source=lxsrc, album=album)
    # 无损文件经常被上游标成 audio/mpeg，按响应头存就会把 FLAC 存成 .mp3。
    # 先偷看 4 个字节认格式，看完的这 4 个字节仍旧放回流的开头。
    head = b""
    try:
        head = up.read(4) or b""
    except Exception:
        head = b""
    if head[:4] == b"fLaC":
        ctype, ext = "audio/flac", ".flac"
    else:
        ctype = up.headers.get("Content-Type") or "audio/mpeg"
        ext = _music_ext(format, ctype)
    label = _safe_name((name + " - " + artist) if artist else (name or "track"), "track")
    filename = label + ext
    headers = {
        "Content-Disposition": "attachment; filename*=utf-8''" + urllib.parse.quote(filename),
        "Content-Type": ctype,
        "X-Music-Engine": urllib.parse.quote(engine),
    }
    if up.headers.get("Content-Length"):
        headers["Content-Length"] = up.headers.get("Content-Length")

    def _iter():
        try:
            if head:
                yield head          # 偷看的那 4 个字节原样放回开头
            while True:
                chunk = up.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            up.close()

    return StreamingResponse(_iter(), headers=headers,
                             media_type=headers["Content-Type"])


def _split_song_stem(stem):
    """把「夜曲 - 周杰伦」拆成 (歌名, 歌手)；没有分隔符就整段当歌名。"""
    s = (stem or "").strip()
    for sep in (" - ", " – ", " — "):
        if sep in s:
            head, tail = s.rsplit(sep, 1)
            if head.strip() and tail.strip():
                return head.strip(), tail.strip()
    return s, ""


def _music_search_for_item(name, artist, limit=20):
    """给库里已有的一首找在线音源里最贴的那条（站点酷我 + 音源那一路合并后打分）。"""
    keyword = " ".join(x for x in (name, artist) if x).strip()
    parts = _kw_parts(keyword)
    main_kw = (name or "").strip() or (parts[0] if parts else keyword)
    out, seen = [], set()

    def add(it):
        key = ((it.get("name") or "").strip().lower() + "|" +
               (it.get("artist") or "").strip().lower())
        if key in seen:
            return
        seen.add(key)
        out.append(it)

    try:
        d = _music_post("search", {"platform": "kuwo", "keyword": main_kw,
                                   "page": 1, "size": limit})
        if d.get("code") == 0:
            for it in ((d.get("data") or {}).get("list") or []):
                minfo = [{
                    "format": m.get("format", ""),
                    "bitrate": str(m.get("bitrate", "")),
                    "size": m.get("size", ""),
                } for m in (it.get("minfo") or [])]
                if not minfo:
                    continue
                add({
                    "platform": "kuwo", "via": "站点·酷我", "src": "site",
                    "songid": str(it.get("id")),
                    "name": it.get("name") or "",
                    "artist": it.get("artist") or "",
                    "duration": int(float(it.get("duration") or 0)),
                    "option": minfo,
                    "best": _music_pick_minfo(minfo),
                    "time": it.get("time") or 0,
                    "sign": it.get("sign") or "",
                })
    except Exception:
        pass
    try:
        for it in _lx_search_items(main_kw, limit=limit):
            add(it)
    except Exception:
        pass
    out.sort(key=lambda it: -_song_rank(
        it, main_kw, [artist] if (artist or "").strip() else ()))
    return out, parts


_DL_QUALITY = {
    "flac": ("flac", "", "[FLAC]"),
    "320k": ("mp3", "320", "[320K]"),
    "128k": ("mp3", "128", "[128K]"),
}


def _dl_err_html(msg):
    """下载失败时给浏览器一张能看懂的页面，而不是一串 JSON。"""
    return HTMLResponse(
        "<!doctype html><meta charset='utf-8'><title>没下成</title>"
        "<style>body{background:#0e1013;color:#e7eaee;font:14px system-ui;"
        "display:flex;align-items:center;justify-content:center;height:100vh;margin:0}"
        ".b{max-width:520px;padding:22px 26px;border:1px solid #262b31;border-radius:12px;"
        "background:#15181c}.h{color:#d8a557;font-size:15px;margin-bottom:10px}"
        "</style><div class='b'><div class='h'>这次没下成</div><div>" + msg +
        "</div><p style='color:#8b939d'>可以关掉这个标签页，回库里换个音质或稍后再试。</p></div>",
        status_code=502)


@router.get("/api/music/redl/{item_id}")
def api_music_redl(request: Request, item_id: int, q: str = "flac"):
    """库里某一首按指定音质下载：orig = 现成的原文件，其余从在线音源重取一份。"""
    check_auth(request)
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "库里没有这条")

    stem = os.path.splitext(os.path.basename(item.get("filename") or ""))[0]
    name, artist = _split_song_stem(stem)

    if (q or "").strip().lower() in ("orig", "", "原文件"):
        p = item.get("path") or ""
        if p and os.path.exists(p):
            return FileResponse(p, filename=os.path.basename(p))
        return _dl_err_html("这条的原文件不在磁盘上了（可能被移走或删了）。")

    qq = (q or "").strip().lower()
    if qq not in _DL_QUALITY:
        return _dl_err_html("音质只支持 flac / 320k / 128k / orig。")
    fmt, br, tag = _DL_QUALITY[qq]

    try:
        items, _parts = _music_search_for_item(name, artist)
        if not items:
            return _dl_err_html("在线音源没搜到「" + (name or stem) + "」，换个音质或过会儿再试。")
        best = items[0]
        expect = _music_size_bytes(((best.get("best") or {}).get("size") or ""))
        up, engine, tried = _music_open_best(
            best["platform"], best["songid"], fmt, br,
            best.get("time", 0), best.get("sign", ""), expect,
            {"User-Agent": MUSIC_HDR["User-Agent"]},
            best.get("name") or name, best.get("artist") or artist,
            prefer_lx=(best.get("src") == "lx"))
    except HTTPException as e:
        return _dl_err_html(str(e.detail))
    except Exception as e:                      # noqa: BLE001
        return _dl_err_html("取音频时出错：" + str(e)[:120])

    ctype = up.headers.get("Content-Type") or "audio/mpeg"
    ext = _music_ext(fmt, ctype)
    # 音源并不按请求的码率给文件（常常「要 128K 给一个无损」），所以文件名只写真实的东西
    low = ctype.lower()
    codec = ("FLAC" if "flac" in low else "AAC" if ("mp4" in low or "aac" in low)
             else "OGG" if "ogg" in low else "WAV" if "wav" in low else "MP3")
    total = _music_total_bytes(up.headers) or 0
    dur = int(best.get("duration") or 0) or int(float(item.get("duration") or 0))
    kbps = int(round(total * 8 / dur / 1000)) if (total and dur) else 0
    real_tag = "[%s%s]" % (codec, (" %dK" % kbps) if kbps else "")
    label = _safe_name(((best.get("name") or name) +
                        (" - " + (best.get("artist") or artist) if (best.get("artist") or artist) else "")),
                       "track")
    filename = "%s %s%s" % (label, real_tag, ext)
    headers = {
        "Content-Disposition": "attachment; filename*=utf-8''" + urllib.parse.quote(filename),
        "Content-Type": ctype,
        "X-Music-Engine": urllib.parse.quote(engine),
    }
    if up.headers.get("Content-Length"):
        headers["Content-Length"] = up.headers.get("Content-Length")

    def _iter():
        try:
            while True:
                chunk = up.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            up.close()

    return StreamingResponse(_iter(), headers=headers, media_type=ctype)


def _music_lyric_lookup(platform, name, artist):
    """站点取歌词要 time/sign；音源来的条目没有，就按歌名搜一遍、按歌手精确对上再取词。"""
    if not name:
        return None
    try:
        d = _music_post("search", {"platform": platform, "keyword": name,
                                   "page": 1, "size": 20})
    except Exception:
        return None
    if d.get("code") != 0:
        return None
    want_n = (name or "").strip().lower()
    want_a = (artist or "").strip().lower()
    for it in ((d.get("data") or {}).get("list") or []):
        if ((it.get("name") or "").strip().lower() == want_n and
                (not want_a or (it.get("artist") or "").strip().lower() == want_a)):
            return it
    return None


@router.get("/api/music/lyric")
def api_music_lyric(request: Request, platform: str = "kuwo", songid: str = "",
                    ts: int = Query(0, alias="time"), sign: str = "",
                    name: str = "", artist: str = "", src: str = ""):
    """歌词文件：站点给的是标准 LRC 文本，原样交给浏览器存成 .lrc。"""
    check_auth(request)
    if src == "lx" or not sign:
        hit = _music_lyric_lookup(platform, name, artist)
        if not hit:
            raise HTTPException(404, "这首对不上站点歌单，暂时拿不到歌词")
        songid = str(hit.get("id") or songid)
        ts = hit.get("time") or 0
        sign = hit.get("sign") or ""
    d = _music_post("getLyric", {
        "platform": platform, "songid": songid, "time": ts, "sign": sign,
    })
    if d.get("code") != 0:
        raise HTTPException(400, d.get("msg") or "这首歌没有歌词")
    text = d.get("data") or ""
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(404, "这首没有歌词，换一首试试")
    label = _safe_name((name + " - " + artist) if artist else (name or "lyric"), "lyric")
    return Response(
        content=text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition":
                 "attachment; filename*=utf-8''" + urllib.parse.quote(label + ".lrc")},
    )


LRC_DIR = _DynPath(lambda: (os.path.join(db.DATA_DIR, "users", f"u{cur_user()['id']}", "lrc")
                            if cur_user() else os.path.join(db.DATA_DIR, "lrc")))


def _lrc_parse(text):
    """LRC 文本 → [{t: 秒, text: 这句}]，一行多个时间标签也拆开，相邻重复句合并。"""
    out = []
    stamp_re = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
    for line in (text or "").splitlines():
        stamps = stamp_re.findall(line)
        if not stamps:
            continue
        body = stamp_re.sub("", line).strip()
        if not body:
            continue
        for mm, ss in stamps:
            out.append({"t": round(int(mm) * 60 + float(ss), 2), "text": body})
    out.sort(key=lambda x: x["t"])
    dedup = []
    for it in out:
        if dedup and dedup[-1]["text"] == it["text"]:
            continue
        dedup.append(it)
    return dedup


@router.get("/api/music/lrc/{item_id}")
def api_music_lrc(request: Request, item_id: int, refresh: int = 0):
    """库里某一首的歌词（解析成「时间 + 一句」），取到就缓存到 data\\lrc\\<id>.json。"""
    check_auth(request)
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "库里没有这条")

    cache_path = os.path.join(LRC_DIR, "%s.json" % item_id)
    if not refresh and os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    stem = os.path.splitext(os.path.basename(item.get("filename") or ""))[0]
    name, artist = _split_song_stem(stem)
    text, engine = "", ""

    try:
        hit = _music_lyric_lookup("kuwo", name, artist)
        if hit:
            d = _music_post("getLyric", {"platform": "kuwo",
                                         "songid": str(hit.get("id")),
                                         "time": hit.get("time") or 0,
                                         "sign": hit.get("sign") or ""})
            if d.get("code") == 0:
                raw = d.get("data") or ""
                text = raw if isinstance(raw, str) else ""
                engine = "站点·酷我"
    except Exception:
        text = ""

    # 站点精确回查没对上时，用「歌名 + 歌手」再搜一遍，挑站点那条（带 time/sign）取词
    if not text.strip():
        try:
            found, _parts = _music_search_for_item(name, artist)
            for cand in found:
                if cand.get("src") != "site" or not cand.get("sign"):
                    continue
                d = _music_post("getLyric", {"platform": cand["platform"],
                                             "songid": cand["songid"],
                                             "time": cand.get("time") or 0,
                                             "sign": cand.get("sign") or ""})
                if d.get("code") == 0:
                    raw = d.get("data") or ""
                    if isinstance(raw, str) and raw.strip():
                        text = raw
                        engine = "站点·" + MUSIC_PLATFORMS.get(cand["platform"], cand["platform"])
                        break
        except Exception:
            pass

    lines = _lrc_parse(text)
    payload = {"item_id": item_id, "name": name, "artist": artist,
               "engine": engine, "count": len(lines), "lines": lines}
    if lines:
        try:
            os.makedirs(LRC_DIR, exist_ok=True)
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
        except Exception:
            pass
    return payload


class MusicSaveIn(BaseModel):
    platform: str = "kuwo"
    songid: str = ""
    format: str = "mp3"
    bitrate: str = "320"
    time: int = 0
    sign: str = ""
    name: str = ""
    artist: str = ""
    album: str = ""
    type: str = ""          # 存进 素材库\音乐\<用途>\ 下
    note: str = ""
    size: str = ""          # 站点标注的文件大小，用来识破「试听片段」
    src: str = ""           # 结果来自哪一路：lx = LX 音源直取，空 = 站点优先
    lxsrc: str = ""         # lx 结果来自哪家曲库：kw / wy


@router.post("/api/music/save")
def api_music_save(body: MusicSaveIn, request: Request):
    """把在线歌曲下载进 素材库\\音乐\\<用途>\\ 并入库，之后就能用本地播放器播。"""
    check_auth(request)
    expect = _music_size_bytes(body.size)
    up, engine, _tried = _music_open_best(
        body.platform, body.songid, body.format, body.bitrate, body.time, body.sign,
        expect, {"User-Agent": MUSIC_HDR["User-Agent"]}, body.name, body.artist,
        timeout=60, prefer_lx=(bool(body.lxsrc) or body.src == "lx"),
        lx_source=body.lxsrc)
    ctype = up.headers.get("Content-Type") or "audio/mpeg"
    ext = _music_ext(body.format, ctype)
    title = _title_stem(body.name, "")
    artist = _title_stem(body.artist, "")
    if title and artist:
        stem = ("%s - %s" % (title, artist))[:80]
    else:
        stem = (title or artist or "track")[:80]
    folder = UPLOAD_DIRS["audio"]
    sub = _safe_name(body.type or "", "")
    if sub:
        folder = os.path.join(folder, sub)
    dst = _unique_path(folder, stem, ext)
    try:
        with open(dst, "wb") as out:
            shutil.copyfileobj(up, out)
    except Exception as e:
        if os.path.exists(dst):
            os.remove(dst)
        raise HTTPException(502, "下载失败：%s" % e)
    finally:
        up.close()
    size = os.path.getsize(dst)
    if size < 262144:
        os.remove(dst)
        raise HTTPException(502, "下载到的不是完整音频，换首歌或换个音质试试")
    st = os.stat(dst)
    uid = scanner._ensure_uuid(dst, size)
    duration = scanner._audio_duration(dst)
    note = body.note or ("%s（在线下载：%s，取链 %s）" % (
        body.album or "单曲",
        (ext.lstrip(".").upper() + ((" " + body.bitrate) if body.bitrate else "")).strip(),
        engine))
    iid, is_new = db.upsert_item(
        dst, kind="audio", uuid=uid, size=size, mtime=st.st_mtime,
        duration=duration or 0.0, filename=os.path.basename(dst),
        ext=ext.lstrip("."), type=body.type or "", project="在线下载",
        tags="", note=note, source="在线下载",
        song_title=title, song_artist=artist)
    return {"id": iid, "path": dst, "size": size, "engine": engine,
            "duration": duration, "is_new": is_new, "song_title": title,
            "song_artist": artist}


# ---------------------------------------------------------------- 自定义播放列表
class PlaylistIn(BaseModel):
    name: str = ""


class PlaylistItemIn(BaseModel):
    item_id: int
    prev_id: Optional[int] = None
    next_id: Optional[int] = None


class PlaylistOrderIn(BaseModel):
    prev_id: Optional[int] = None
    next_id: Optional[int] = None


class PlaylistOnlineIn(BaseModel):
    """搜索结果里的在线歌：key 是去重标识，payload 是那条结果本身（够播放用就行）。"""
    key: str = ""
    payload: dict = {}


@router.get("/api/playlists")
def api_playlists(request: Request):
    """所有自定义播放列表（含各自收了几首）。"""
    check_auth(request)
    return {"items": db.list_playlists()}


@router.post("/api/playlists")
def api_playlist_create(body: PlaylistIn, request: Request):
    check_auth(request)
    r = db.create_playlist(body.name)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "建列表失败")
    return r


@router.patch("/api/playlists/{pid}")
def api_playlist_rename(pid: int, body: PlaylistIn, request: Request):
    check_auth(request)
    r = db.rename_playlist(pid, body.name)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "改名失败")
    return r


@router.delete("/api/playlists/{pid}")
def api_playlist_delete(pid: int, request: Request):
    """删整个列表：只删列表和关系，库里的歌和文件都不动。"""
    check_auth(request)
    return db.delete_playlist(pid)


@router.get("/api/playlists/{pid}")
def api_playlist_items(pid: int, request: Request):
    check_auth(request)
    pl = next((p for p in db.list_playlists() if p["id"] == pid), None)
    if not pl:
        raise HTTPException(404, "列表不存在")
    out = []
    for it in db.playlist_items(pid):
        it["path_exists"] = os.path.exists(it["path"])
        out.append(it)
    return {"id": pid, "name": pl["name"], "items": out,
            "online": db.list_playlist_online(pid)}


@router.post("/api/playlists/{pid}/online")
def api_playlist_add_online(pid: int, body: PlaylistOnlineIn, request: Request):
    """把搜索结果里的在线歌收进列表：只存歌名/歌手/源/音质，不下载不占盘。"""
    check_auth(request)
    r = db.add_playlist_online(pid, body.key, body.payload)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "加入失败")
    return r


@router.delete("/api/playlists/{pid}/online/{key:path}")
def api_playlist_remove_online(pid: int, key: str, request: Request):
    """从列表里拿掉一首在线歌（只是去掉记录，不删任何文件）。"""
    check_auth(request)
    return db.remove_playlist_online(pid, key)


@router.post("/api/playlists/{pid}/items")
def api_playlist_add(pid: int, body: PlaylistItemIn, request: Request):
    """把库里某一首收进列表。"""
    check_auth(request)
    r = db.add_playlist_item(pid, body.item_id)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "加入失败")
    return r


@router.delete("/api/playlists/{pid}/items/{item_id}")
def api_playlist_remove(pid: int, item_id: int, request: Request):
    """从列表里拿掉一首（库里文件不动）。"""
    check_auth(request)
    return db.remove_playlist_item(pid, item_id)


@router.post("/api/playlists/{pid}/items/{item_id}/order")
def api_playlist_reorder(pid: int, item_id: int, body: PlaylistOrderIn, request: Request):
    check_auth(request)
    return db.reorder_playlist_item(pid, item_id, body.prev_id, body.next_id)
