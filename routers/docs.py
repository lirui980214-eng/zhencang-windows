"""帧藏路由 · 文档导入与文档正文

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


# ---------------------------------------------------------------- 文档（扣子/对话里生成的长文）
# 一个「扣子」对话产出的 html 讲解页、md 大纲、pdf 导出，都归到这里，kind=doc。
DOC_DIR = _DynPath(lambda: os.path.join(_lib_root(), "文档"))
DOC_EXTS = (".html", ".htm", ".md", ".markdown", ".txt", ".pdf")
DOC_MEDIA = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
    ".md": "text/plain; charset=utf-8", ".markdown": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8", ".pdf": "application/pdf",
}


def _doc_title(path):
    """给文档取一个像人起的名字：html 取 <title>/首个 h1，md 取首个 # 标题。"""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".html", ".htm"):
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                raw = fh.read(300000)
            for pat in (r"<title[^>]*>(.*?)</title>", r"<h1[^>]*>(.*?)</h1>"):
                m = re.search(pat, raw, re.I | re.S)
                if m:
                    from html import unescape
                    t = unescape(re.sub(r"<[^>]+>", " ", m.group(1)))
                    t = re.sub(r"\s+", " ", t).strip()
                    if t:
                        return t[:80]
        elif ext in (".md", ".markdown", ".txt"):
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                raw = fh.read(4000)
            for line in raw.splitlines():
                s = line.strip()
                if not s:
                    continue
                if s.startswith("#"):
                    s = s.lstrip("#").strip()
                if s:
                    return s[:80]
    except Exception:
        pass
    return os.path.splitext(os.path.basename(path))[0]


def _doc_extract(path):
    """把文档正文抽成纯文本，供全文搜索。抽不出来就回空串，绝不挡住入库。"""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".html", ".htm"):
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                return _html_to_text(fh.read(1000000))
        if ext in (".md", ".markdown", ".txt"):
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                return fh.read(1000000)
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(path)
            parts, total = [], 0
            for page in reader.pages[:80]:
                t = page.extract_text() or ""
                parts.append(t)
                total += len(t)
                if total > 120000:
                    break
            return re.sub(r"\s+", " ", " ".join(parts)).strip()
    except Exception:
        return ""
    return ""


def _doc_store(dst, proj, type_, tag_list, note="", title=""):
    """把已经落盘的文件登记成 kind=doc 条目（顺手把正文抽进 doc_text）。"""
    ext = os.path.splitext(dst)[1].lower()
    uid = "d" + hashlib.sha1(os.path.abspath(dst).encode("utf-8")).hexdigest()
    iid, is_new = db.upsert_item(
        dst, kind="doc", uuid=uid, filename=(title or _doc_title(dst)),
        ext=ext.lstrip("."), dir=os.path.dirname(dst),
        size=os.path.getsize(dst), mtime=os.stat(dst).st_mtime,
        type=type_, tags=tag_list, project=proj, note=note,
    )
    try:
        db.set_doc_text(iid, _doc_extract(dst))
    except Exception:
        pass
    return iid, is_new


@router.post("/api/doc/import")
async def api_doc_import(request: Request,
                         files: List[UploadFile] = File(None),
                         src_paths: str = Form(""),
                         type: str = Form(""),
                         tags: str = Form(""),
                         project: str = Form(""),
                         mode: str = Form("copy"),
                         note: str = Form("")):
    """收文档：上传文件，或给磁盘上已有的绝对路径（copy=拷进素材库，index=只登记原位置）。"""
    check_auth(request)
    proj = (project or "").strip()
    type_ = (type or "").strip()
    tag_list = [t.strip() for t in re.split(r"[,，、]", tags or "") if t.strip()]
    folder = os.path.join(DOC_DIR, type_ or "未分类")
    os.makedirs(folder, exist_ok=True)
    stamp = time.strftime("%Y%m%d")
    saved, skipped = [], []
    source_remove_failed = []

    def put_file(original, raw=None, src=None, move=False):
        ext = os.path.splitext(original)[1].lower()
        if ext not in DOC_EXTS:
            skipped.append(os.path.basename(original))
            return None
        stem = _safe_name(f"{proj}_{os.path.splitext(os.path.basename(original))[0]}_{stamp}")
        same_place = bool(src and move and
                          os.path.normcase(os.path.dirname(os.path.abspath(src))) == os.path.normcase(os.path.abspath(folder)))
        dst = os.path.abspath(src) if same_place else _unique_path(folder, stem, ext)
        created = False
        if raw is not None:
            with open(dst, "wb") as out:
                out.write(raw)
            created = True
        elif not same_place:
            tmp = dst + ".zc-upload-" + uuidlib.uuid4().hex + ".tmp"
            try:
                shutil.copy2(src, tmp)
                if os.path.getsize(tmp) != os.path.getsize(src):
                    raise IOError("目标文件大小校验失败")
                os.replace(tmp, dst)
                created = True
            finally:
                if os.path.exists(tmp):
                    try: os.remove(tmp)
                    except Exception: pass
        try:
            # pdf 之类没法从正文提标题的，就用上传时的原文件名做显示名
            title_hint = os.path.splitext(os.path.basename(original))[0] if ext == ".pdf" else ""
            iid, is_new = _doc_store(dst, proj, type_, tag_list, note, title=title_hint)
        except Exception:
            if created:
                try: os.remove(dst)
                except Exception: pass
            raise
        if move and src and not same_place:
            try:
                os.remove(src)
            except Exception as e:
                source_remove_failed.append({"path": src, "error": str(e), "item_id": iid})
        return {"id": iid, "name": db.get_item(iid)["filename"], "file": os.path.basename(dst), "is_new": is_new}

    for f in (files or []):
        name = _fix_filename(f.filename or "doc.html")
        r = put_file(name, raw=f.file.read())
        if r:
            saved.append(r)

    for p in [x.strip().strip('"') for x in (src_paths or "").splitlines() if x.strip()]:
        if not os.path.exists(p):
            skipped.append(p)
            continue
        if mode == "index":
            ext = os.path.splitext(p)[1].lower()
            if ext not in DOC_EXTS:
                skipped.append(p)
                continue
            iid, is_new = _doc_store(p, proj, type_, tag_list, note)
            saved.append({"id": iid, "name": db.get_item(iid)["filename"], "file": os.path.basename(p), "is_new": is_new})
        else:
            r = put_file(p, src=p, move=(mode == "move"))
            if r:
                saved.append(r)

    return {"saved": saved, "skipped": skipped, "dir": folder,
            "source_remove_failed": source_remove_failed}


@router.post("/api/doc/reindex")
def api_doc_reindex(request: Request):
    """把还没抽正文的文档补一遍：老条目、之前抽失败的、手动塞进来的。"""
    check_auth(request)
    rows = db.docs_without_text(500)
    done, empty = 0, []
    for r in rows:
        t = _doc_extract(r["path"]) if os.path.exists(r["path"]) else ""
        if t:
            db.set_doc_text(r["id"], t)
            done += 1
        else:
            empty.append(os.path.basename(r.get("path") or ""))
    return {"scanned": len(rows), "done": done, "empty": empty[:20]}


class DocTextIn(BaseModel):
    title: str = ""
    text: str = ""
    type: str = ""
    tags: str = ""
    project: str = ""


@router.post("/api/doc/text")
def api_doc_text(body: DocTextIn, request: Request):
    """扣子只给了一大段正文时，直接落成 .md 再入库。"""
    check_auth(request)
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(400, "正文是空的")
    proj = (body.project or "").strip()
    type_ = (body.type or "").strip()
    tag_list = [t.strip() for t in re.split(r"[,，、]", body.tags or "") if t.strip()]
    title = (body.title or "").strip()
    if not title:
        for line in text.splitlines():
            s = line.strip()
            if s:
                title = s.lstrip("#").strip()[:80]
                break
    folder = os.path.join(DOC_DIR, type_ or "未分类")
    os.makedirs(folder, exist_ok=True)
    stamp = time.strftime("%Y%m%d")
    dst = _unique_path(folder, _safe_name(f"{proj}_{title}_{stamp}"), ".md")
    with open(dst, "w", encoding="utf-8") as out:
        out.write(text)
    iid, is_new = _doc_store(dst, proj, type_, tag_list, "", title)
    return {"id": iid, "name": db.get_item(iid)["filename"], "file": os.path.basename(dst), "is_new": is_new}


def _html_to_text(raw: str) -> str:
    """粗略抽正文：去掉脚本样式和标签，用来判断页面是不是空壳。"""
    s = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = re.sub(r"&nbsp;", " ", s)
    return re.sub(r"\s+", " ", s).strip()


class DocUrlIn(BaseModel):
    url: str = ""
    type: str = ""
    tags: str = ""
    title: str = ""
    project: str = ""


def _pick_url(s: str) -> str:
    """从粘贴内容里取第一条 http(s) 链接：前后夹字、括号包一层、同一段粘两遍
    （http://a/(http://a/）都按第一段算，别把括号和后半截当成路径去请求。"""
    s = (s or "").strip()
    m = re.search(r"https?://[^\s<>\"'`（）()\[\]【】《》，。；、]+", s, re.I)
    if not m:
        return ""
    return m.group(0).rstrip(".,;:!?")


_DOC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
COZE_GET_URL_API = "https://www.coze.cn/api/coze_claw/resource/get_url"


def _coze_share_uri(url: str) -> str:
    """扣子分享短链：跟一次重定向，落地的 URL 里就带着 drive 的 uri。"""
    req = urllib.request.Request(url, headers={"User-Agent": _DOC_UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=25) as r:
        final = r.geturl()
    q = urllib.parse.parse_qs(urllib.parse.urlparse(final).query)
    return (q.get("uri") or [""])[0].strip()


def _coze_signed_url(uri: str) -> str:
    """把 drive 的 uri 换成带 sign 的直链（这个接口匿名就能调，不用登录）。"""
    body = json.dumps({"uris": [uri]}).encode()
    req = urllib.request.Request(
        COZE_GET_URL_API, data=body, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": _DOC_UA,
                 "Referer": "https://www.coze.cn/", "Accept": "application/json, */*"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8", "ignore"))
    if data.get("code") not in (0, None):
        raise ValueError(data.get("msg") or f"code={data.get('code')}")
    urls = ((data.get("data") or {}).get("urls") or [])
    return (urls[0] or "").strip() if urls else ""


@router.post("/api/doc/from_url")
def api_doc_from_url(body: DocUrlIn, request: Request):
    """把一个分享链接的页面抓成本地文件再入库（离线可读，不怕链接失效）。"""
    check_auth(request)
    url = _pick_url(body.url)
    if not url:
        raise HTTPException(400, "没找到链接，要 http:// 或 https:// 开头的整段网址")
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.9",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            ctype = (r.headers.get("content-type") or "").lower()
            raw = r.read(15 * 1024 * 1024)
    except urllib.error.HTTPError as e:
        raise HTTPException(400, f"抓不下来：页面返回 {e.code} {e.reason}（地址不完整，或这个页面已经删了）")
    except Exception as e:
        raise HTTPException(400, f"抓不下来：{e}")

    if "pdf" in ctype:
        ext = ".pdf"
    elif "html" in ctype or raw[:200].lstrip().lower().startswith((b"<!doctype", b"<html")):
        ext = ".html"
    elif ctype.startswith("text/"):
        ext = ".md" if "markdown" in ctype else ".txt"
    else:
        raise HTTPException(400, f"这个链接返回的是 {ctype or '未知类型'}，不是网页/PDF/文本")

    # 扣子分享页：短链只是 94KB 的前端空壳，真内容在 static.coze.site 的签名直链上。
    # 先用重定向拿到 drive 的 uri，再匿名换一个签名直链，直接把原文取回来。
    if "coze" in (urllib.parse.urlparse(url).netloc or "").lower():
        try:
            uri = _coze_share_uri(url)
            if uri:
                signed = _coze_signed_url(uri)
                if signed:
                    req2 = urllib.request.Request(signed, headers={
                        "User-Agent": _DOC_UA, "Referer": "https://www.coze.cn/",
                        "Accept": "*/*"})
                    with urllib.request.urlopen(req2, timeout=60) as r2:
                        raw2 = r2.read(15 * 1024 * 1024)
                        ctype2 = (r2.headers.get("content-type") or "").lower()
                    if raw2:
                        raw = raw2
                        ctype = ctype2
                        low = raw2[:200].lstrip().lower()
                        if "pdf" in ctype2:
                            ext = ".pdf"
                        elif "html" in ctype2 or low.startswith((b"<!doctype", b"<html")):
                            ext = ".html"
                        elif "markdown" in ctype2:
                            ext = ".md"
                        else:
                            ext = ".txt"
        except Exception:
            pass

    proj = (body.project or "").strip()
    type_ = (body.type or "").strip()
    tag_list = [t.strip() for t in re.split(r"[,，、]", body.tags or "") if t.strip()]
    folder = os.path.join(DOC_DIR, type_ or "未分类")
    os.makedirs(folder, exist_ok=True)
    stamp = time.strftime("%Y%m%d")

    # 名字优先用页面自己的标题，其次用链接末段，最后才叫「网页」
    raw_text = raw.decode("utf-8", "ignore") if ext != ".pdf" else ""
    page_title = (body.title or "").strip()
    if not page_title and raw_text:
        from html import unescape
        for pat in (r"<title[^>]*>(.*?)</title>", r"<h1[^>]*>(.*?)</h1>"):
            m = re.search(pat, raw_text, re.I | re.S)
            if m:
                t = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip()
                if t:
                    page_title = t[:80]
                    break
        if not page_title and ext in (".md", ".txt"):
            for line in raw_text.splitlines():
                s = line.strip().lstrip("#").strip()
                if s:
                    page_title = s[:80]
                    break
    tail = os.path.splitext(os.path.basename(urllib.parse.urlparse(url).path))[0]
    stem = _safe_name(f"{proj}_{page_title or tail or '网页'}_{stamp}")
    dst = _unique_path(folder, stem, ext)
    if ext == ".pdf":
        with open(dst, "wb") as out:
            out.write(raw)
        text_len = 0
    else:
        with open(dst, "w", encoding="utf-8", errors="ignore") as out:
            out.write(raw_text)
        text_len = len(_html_to_text(raw_text)) if ext == ".html" else len(raw)

    # 前端空壳：抓回来的是一堆脚本，正文几乎是空的，入库只会换来一个打不开的壳
    if ext == ".html" and text_len < 120:
        try:
            os.remove(dst)
        except OSError:
            pass
        host = ""
        try:
            host = urllib.parse.urlparse(url).netloc.lower()
        except Exception:
            host = ""
        if "coze" in host:
            raise HTTPException(
                400,
                "这条扣子分享页没取到正文：它可能不是分享出来的网页/文档（比如空间主页、对话页），"
                "或者这份文件是私有的。确认链接指向一份「分享出来的文档」再试。",
            )
        raise HTTPException(
            400,
            f"这个链接抓回来是前端空壳（正文只有 {text_len} 字），内容要靠登录或脚本才渲染出来，抓不到。"
            "办法：在浏览器里打开后「另存为」html，再拖进「收本地文件」；或者复制全文，用「粘贴正文存 md」。",
        )

    iid, is_new = _doc_store(dst, proj, type_, tag_list, f"来源：{url[:180]}", page_title)
    warn = ""
    if ext == ".html" and text_len < 300:
        warn = "抓下来的正文很短，这个页面可能只渲染了一部分；建议对照原页面确认内容是否完整"
    return {"id": iid, "name": db.get_item(iid)["filename"], "file": os.path.basename(dst),
            "bytes": len(raw), "text_len": text_len, "is_new": is_new, "url": url, "warn": warn}


@router.get("/api/item/{item_id}/doc")
def api_item_doc(item_id: int):
    """文档条目的原文：html/pdf 直接内联给 iframe 看，md/txt 按纯文本给。"""
    item = db.get_item(item_id)
    if not item or not os.path.exists(item["path"]):
        raise HTTPException(404)
    ext = os.path.splitext(item["path"])[1].lower()
    return FileResponse(item["path"], media_type=DOC_MEDIA.get(ext, "application/octet-stream"))


class RenameIn(BaseModel):
    name: str = ""


@router.post("/api/item/{item_id}/rename")
def api_item_rename(item_id: int, body: RenameIn, request: Request):
    """改名：磁盘上的原文件一起改（链接只改标题，skill 改目录名）。"""
    check_auth(request)
    try:
        r = db.rename_item(item_id, body.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(500, f"磁盘改名失败：{e}")
    it = db.get_item(item_id)
    return {"ok": True, "path": r.get("path"), "how": r.get("how"),
            "item": it}


class ItemContentIn(BaseModel):
    text: str = ""


# 允许在线编辑正文的扩展名（skill 的 SKILL.md、md/txt 文档）
EDIT_TEXT_EXTS = (".md", ".markdown", ".txt")


@router.post("/api/item/{item_id}/content")
def api_item_content(item_id: int, body: ItemContentIn, request: Request):
    """在线改正文，保存后磁盘上的原文件同步改写（先留一份 .bak）。"""
    check_auth(request)
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "库里没有这条")
    path = item["path"]
    ext = os.path.splitext(path)[1].lower()
    if ext not in EDIT_TEXT_EXTS:
        raise HTTPException(400, f"{ext or '这个类型'} 不支持在线编辑")
    if not os.path.exists(path):
        raise HTTPException(404, "磁盘上的原文件不在了")
    text = body.text or ""
    if len(text) > 3_000_000:
        raise HTTPException(400, "内容超过 3MB，太大了")
    if not text.strip():
        raise HTTPException(400, "内容不能全空——要清空请直接删掉这个文件")
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            old = fh.read()
        if len(old) < 3_000_000:
            with open(path + ".bak", "w", encoding="utf-8", newline="") as fh:
                fh.write(old)
    except Exception:
        pass
    try:
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    except OSError as e:
        raise HTTPException(500, f"写磁盘失败：{e}")
    new_name = None
    if item.get("kind") == "skill":
        try:
            head = scanner._parse_frontmatter(text)
            n = (head.get("name") or "").strip()
            if n and n != (item.get("filename") or ""):
                new_name = n
        except Exception:
            new_name = None
    db.touch_item(item_id, new_name)
    it = db.get_item(item_id)
    return {"ok": True, "bytes": os.path.getsize(path),
            "name": new_name or item.get("filename"), "item": it}
