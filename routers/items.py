"""帧藏路由 · 素材条目 / 上传 / 扫描 / 标签 / 链接

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


LINK_COVER_DIR = _DynPath(lambda: os.path.join(_lib_root(), "链接", "封面"))
SKILL_UP_DIR = _DynPath(lambda: os.path.join(_lib_root(), "skill归档", "上传"))

# 视频条目带的参考图：落在 data\refs\<条目id>\，不进图片库、不参与扫描
REFS_DIR = _DynPath(_refs_root)


# ---------------------------------------------------------------- 查询
@router.get("/api/items")
def api_items(request: Request, q: str = "", kind: str = "", type: str = "",
              project: str = "", tag: str = "", subject: str = "",
              fav: Optional[int] = None, has_prompt: Optional[int] = None,
              sort: str = "new", limit: int = 60, offset: int = 0):
    check_auth(request)
    items = db.query_items(
        q=q, kind=kind, type=type, project=project, tag=tag, subject=subject,
        fav=None if fav is None else bool(fav),
        has_prompt=None if has_prompt is None else bool(has_prompt),
        sort=sort, limit=min(max(limit, 1), 300), offset=max(offset, 0))
    # 搜的是文档正文时，给这个条目配一段命中片段，卡片上就能看出中在哪
    if q and items:
        doc_ids = [it["id"] for it in items
                   if (it.get("kind") or "") == "doc"]
        snips = db.doc_snippets(doc_ids, q) if doc_ids else {}
        for it in items:
            if it["id"] in snips:
                it["hit"] = snips[it["id"]]
    return {"items": items, "count": len(items)}


class ReorderIn(BaseModel):
    id: Optional[int] = None
    prev_id: Optional[int] = None
    next_id: Optional[int] = None
    ids: Optional[List[int]] = None     # 前端当前这一页的完整顺序（拖动后提交）


@router.post("/api/reorder")
def api_reorder(body: ReorderIn, request: Request):
    """拖动排序：给了 ids 就按这批条目的完整顺序重排（前端走这条，最稳）；
    只给 id/prev/next 时按中点法挪一条。"""
    check_auth(request)
    if body.ids:
        return db.apply_order(body.ids)
    if not body.id:
        raise HTTPException(400, "缺少 id")
    if not db.get_item(body.id):
        raise HTTPException(404)
    return db.reorder_item(body.id, body.prev_id, body.next_id)


@router.get("/api/item/{item_id}")
def api_item(item_id: int, request: Request):
    check_auth(request)
    it = db.get_item(item_id)
    if not it:
        raise HTTPException(404)
    it["path_exists"] = os.path.exists(it["path"])
    return it


# ---------- 打开外部链接：交给用户自己指定的浏览器 ----------


@router.post("/api/pick_browser")
def api_pick_browser(request: Request):
    """弹出 Windows 文件对话框，让用户点桌面上的浏览器图标/exe 选一个。

    桌面上多半是 .lnk 快捷方式，这里顺手解析成真实 exe 再存，以后直接拿 exe
    打开链接，不用每次再问。对话框挂一个置顶的空父窗口 —— 不挂的话它会被
    客户端窗口压在后面，用户根本看不见（「选不了浏览器」多半是这个）。
    """
    check_auth(request)
    import subprocess
    script = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "$owner = New-Object System.Windows.Forms.Form;"
        "$owner.TopMost = $true; $owner.ShowInTaskbar = $false;"
        "$owner.FormBorderStyle = 'None'; $owner.Size = New-Object System.Drawing.Size(1,1);"
        "$owner.StartPosition = 'CenterScreen'; $owner.Show();"
        "$d = New-Object System.Windows.Forms.OpenFileDialog;"
        "$d.Title = '选择浏览器（exe 或桌面快捷方式）';"
        "$d.Filter = '程序 (*.exe;*.lnk;*.com)|*.exe;*.lnk;*.com|所有文件 (*.*)|*.*';"
        "$d.CheckFileExists = $true;"
        "$d.InitialDirectory = [Environment]::GetFolderPath('Desktop');"
        "$ok = $d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK;"
        "$owner.Close();"
        "if ($ok) {"
        "  $p = $d.FileName;"
        "  if ($p -like '*.lnk') { $s = New-Object -ComObject WScript.Shell; $p = $s.CreateShortcut($p).TargetPath }"
        "  Write-Output $p }"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script],
                           capture_output=True, text=True, timeout=180,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        raise HTTPException(400, "选择失败：%s" % e)
    lines = [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
    path = lines[-1] if lines else ""
    path = path.strip('"').strip()
    if not path:
        return {"ok": False, "why": "cancel"}
    if not os.path.exists(path):
        return {"ok": False, "why": "这个快捷方式没解析出程序，直接选浏览器目录里的 exe 试试"}
    name = os.path.splitext(os.path.basename(path))[0]
    low = path.lower()
    for key, nice in (("msedge", "Microsoft Edge"), ("chrome", "Google Chrome"),
                      ("zen", "Zen Browser"), ("firefox", "Mozilla Firefox"),
                      ("qqbrowser", "QQ 浏览器"), ("brave", "Brave"), ("vivaldi", "Vivaldi"),
                      ("opera", "Opera"), ("360", "360 浏览器")):
        if key in low:
            name = nice
            break
    return {"ok": True, "path": path, "name": name}


@router.get("/api/open_url")
def api_open_url(request: Request, url: str, browser: str = ""):
    """用指定的浏览器打开一个链接；browser 传空就用系统默认浏览器。

    为什么要走服务端：页面本身是跑在客户端壳里的内嵌浏览器中，点 <a target=_blank>
    会被壳接住、开在壳自己的标签里，用户想用自己惯用的浏览器看就没得选。
    """
    check_auth(request)
    u = (url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        raise HTTPException(400, "只支持 http/https 链接")
    exe = (browser or "").strip()
    import subprocess
    try:
        if exe and exe.lower().endswith(".lnk") and os.path.exists(exe):
            os.startfile(exe)          # 没解析的快捷方式：交给系统自己起
            return {"ok": True, "how": "browser", "exe": exe}
        if exe and os.path.exists(exe):
            subprocess.Popen([exe, u], close_fds=True,
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
            return {"ok": True, "how": "browser", "exe": exe}
        os.startfile(u)                # 交给系统默认浏览器
        return {"ok": True, "how": "default"}
    except Exception as e:
        raise HTTPException(400, "打开失败：%s" % e)


@router.get("/api/facets")
def api_facets(request: Request):
    check_auth(request)
    return db.facets()


class ItemPatch(BaseModel):
    kind: Optional[str] = None
    type: Optional[str] = None
    project: Optional[str] = None
    subject: Optional[str] = None
    tags: Optional[List[str]] = None
    prompt: Optional[str] = None
    negative: Optional[str] = None
    model: Optional[str] = None
    params: Optional[str] = None
    source: Optional[str] = None
    note: Optional[str] = None
    favorite: Optional[int] = None
    account_name: Optional[str] = None
    account: Optional[str] = None
    password: Optional[str] = None


@router.patch("/api/item/{item_id}")
def api_patch(item_id: int, body: ItemPatch, request: Request):
    check_auth(request)
    if not db.get_item(item_id):
        raise HTTPException(404)
    db.update_item(item_id, **body.model_dump(exclude_none=True))
    return db.get_item(item_id)


@router.delete("/api/item/{item_id}/unlink")
def api_unlink(item_id: int, request: Request):
    """只从图鉴移除索引，磁盘原文件不动。"""
    check_auth(request)
    if not db.get_item(item_id):
        raise HTTPException(404)
    db.delete_item(item_id)
    return {"unlinked": item_id}


class BulkPatch(BaseModel):
    ids: List[int]
    type: Optional[str] = None
    project: Optional[str] = None
    tags_add: Optional[List[str]] = None
    tags_set: Optional[List[str]] = None


@router.post("/api/bulk")
def api_bulk(body: BulkPatch, request: Request):
    check_auth(request)
    n = 0
    for i in body.ids:
        it = db.get_item(i)
        if not it:
            continue
        payload = {}
        if body.type is not None:
            payload["type"] = body.type
        if body.project is not None:
            payload["project"] = body.project
        if body.tags_set is not None:
            payload["tags"] = body.tags_set
        elif body.tags_add:
            payload["tags"] = list(dict.fromkeys(it["tags"] + body.tags_add))
        if payload:
            db.update_item(i, **payload)
            n += 1
    return {"updated": n}


@router.post("/api/upload")
async def api_upload(request: Request,
                     files: List[UploadFile] = File(None),
                     refs: List[UploadFile] = File(None),
                     kind: str = Form(""),
                     type: str = Form(""), project: str = Form(""),
                     tags: str = Form(""), prompt: str = Form(""),
                     note: str = Form(""),
                     song_title: str = Form(""), song_artist: str = Form(""),
                     ref_prompts: str = Form(""), src_paths: str = Form(""),
                     mode: str = Form("copy")):
    check_auth(request)
    saved, skipped = [], []
    source_remove_failed = []
    kinds = []
    video_ids = []
    for f in (files or []):
        name = _fix_filename(f.filename or "")
        ext = os.path.splitext(name)[1].lower()
        if not ext:
            # 文件名编码异常时退回 content-type 猜扩展名
            ct = (f.content_type or "").lower()
            if ct.startswith("audio/"):
                ext = ".mp3"
            elif ct.startswith("video/"):
                ext = ".mp4"
            elif ct.startswith("image/"):
                ext = ".png"
        k = scanner.classify(ext)
        # 归类跟文件自己的类型走：停在哪个标签都能传，视频进视频库、音频进音乐库
        if not k:
            skipped.append(name or ext)
            continue
        folder = UPLOAD_DIRS.get(k) or os.path.join(_lib_root(), "图片")
        # 用途只认「本标签里选的」：在音乐标签选的角色/场景不该套到音乐文件夹上
        use_type = type if (not kind or k == kind) else ""
        # 音乐按用途/标签分子目录入库：素材库\音乐\<用途>\
        if k == "audio":
            sub = _safe_name(use_type or (tags.split(",")[0] if tags else ""), "")
            if sub:
                folder = os.path.join(folder, sub)
        stem = _safe_name(name, k)
        dst = _unique_path(folder, stem, ext)
        with open(dst, "wb") as out:
            shutil.copyfileobj(f.file, out)
        size = os.path.getsize(dst)
        st = os.stat(dst)
        uid = scanner._ensure_uuid(dst, size)
        w = h = 0
        duration = 0.0
        if k == "image":
            try:
                from PIL import Image
                with Image.open(dst) as im:
                    w, h = im.size
            except Exception:
                w = h = 0
            scanner.make_thumb(dst, uid)
        elif k == "video":
            w, h, duration = scanner.analyze_video(dst, uid)
        elif k == "audio":
            duration = scanner._audio_duration(dst)
        item_prompt = prompt or (
            scanner.find_prompt_for(dst) if k in ("image", "video") else "")
        # 音乐只带「歌名 / 歌手」两个额外字段，其余类型不传，避免覆盖已有值
        if k == "audio":
            # 在别的标签下传进来的音频，没机会填歌名，就用文件名顶上
            st_title = (song_title or "").strip() or os.path.splitext(name)[0]
            extra = {"song_title": st_title, "song_artist": song_artist}
        else:
            extra = {}
        item_id, _ = db.upsert_item(
            dst, kind=k, uuid=uid, size=size, mtime=st.st_mtime,
            width=w, height=h, duration=duration,
            filename=name, ext=ext.lstrip("."), type=use_type, project=project,
            tags=tags, prompt=item_prompt, note=note, source="上传", **extra)
        saved.append(item_id)
        kinds.append(k)
        if k == "video":
            video_ids.append((item_id, stem))

    # 原生客户端给出真实磁盘路径：先安全复制并入库，成功后才删除源文件。
    if mode == "move":
        for given in (src_paths or "").splitlines():
            src = given.strip().strip('"')
            name = _fix_filename(os.path.basename(src))
            try:
                src = os.path.abspath(src)
                if not os.path.isfile(src):
                    raise ValueError("源文件不存在")
                ext = os.path.splitext(name)[1].lower()
                k = scanner.classify(ext)
                if not k:
                    skipped.append(name or src)
                    continue
                folder = UPLOAD_DIRS.get(k) or os.path.join(_lib_root(), "图片")
                use_type = type if (not kind or k == kind) else ""
                if k == "audio":
                    sub = _safe_name(use_type or (tags.split(",")[0] if tags else ""), "")
                    if sub:
                        folder = os.path.join(folder, sub)
                same_place = os.path.normcase(os.path.dirname(src)) == os.path.normcase(os.path.abspath(folder))
                dst = src if same_place else _unique_path(folder, _safe_name(name, k), ext)
                created = False
                if not same_place:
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
                    size = os.path.getsize(dst)
                    st = os.stat(dst)
                    uid = scanner._ensure_uuid(dst, size)
                    w = h = 0
                    duration = 0.0
                    if k == "image":
                        try:
                            from PIL import Image
                            with Image.open(dst) as im:
                                w, h = im.size
                        except Exception:
                            w = h = 0
                        scanner.make_thumb(dst, uid)
                    elif k == "video":
                        w, h, duration = scanner.analyze_video(dst, uid)
                    elif k == "audio":
                        duration = scanner._audio_duration(dst)
                    item_prompt = prompt or (scanner.find_prompt_for(dst) if k in ("image", "video") else "")
                    extra = {"song_title": (song_title or "").strip() or os.path.splitext(name)[0],
                             "song_artist": song_artist} if k == "audio" else {}
                    item_id, _ = db.upsert_item(
                        dst, kind=k, uuid=uid, size=size, mtime=st.st_mtime,
                        width=w, height=h, duration=duration, filename=name,
                        ext=ext.lstrip("."), type=use_type, project=project,
                        tags=tags, prompt=item_prompt, note=note, source="迁移上传", **extra)
                except Exception:
                    if created:
                        try: os.remove(dst)
                        except Exception: pass
                    raise
                if not same_place:
                    try:
                        os.remove(src)
                    except Exception as e:
                        source_remove_failed.append({"path": src, "error": str(e), "item_id": item_id})
                saved.append(item_id)
                kinds.append(k)
                if k == "video":
                    video_ids.append((item_id, _safe_name(name, k)))
            except Exception as e:
                skipped.append((name or src) + "（" + str(e)[:100] + "）")

    # 参考图：只挂给这次上传的第一个视频，落到 data\refs\<条目id>\，路径写进条目的 refs
    # 每张参考图自己的提示词另存 ref_prompts（跟 refs 同序）
    ref_saved = []
    ref_ps = []
    if refs and video_ids:
        vid_id = video_ids[0][0]
        rdir = os.path.join(REFS_DIR, str(vid_id))
        os.makedirs(rdir, exist_ok=True)
        try:
            given_ps = json.loads(ref_prompts) if ref_prompts else []
        except Exception:
            given_ps = []
        if not isinstance(given_ps, list):
            given_ps = []
        for i, rf in enumerate(refs, 1):
            rname = _fix_filename(rf.filename or f"ref{i}.png")
            rext = os.path.splitext(rname)[1].lower() or ".png"
            rstem = _safe_name(rname, f"ref{i}")
            dst = os.path.join(rdir, f"{i:02d}_{rstem}{rext}")
            with open(dst, "wb") as out:
                shutil.copyfileobj(rf.file, out)
            ref_saved.append(dst)
            ref_ps.append(str(given_ps[i - 1] or "") if i - 1 < len(given_ps) else "")
        if ref_saved:
            db.update_item(vid_id, refs=ref_saved, ref_prompts=ref_ps)

    return {"saved": saved, "skipped": skipped, "kinds": kinds,
            "source_remove_failed": source_remove_failed,
            "refs": len(ref_saved), "ref_for": video_ids[0][0] if (ref_saved and video_ids) else None}


class PathIn(BaseModel):
    paths: List[str]
    type: str = ""
    project: str = ""
    tags: List[str] = []
    prompt: str = ""


@router.post("/api/add_paths")
def api_add_paths(body: PathIn, request: Request):
    """把已经存在于磁盘上的素材登记进库（不复制）。供 AI / 脚本调用。"""
    check_auth(request)
    added, skipped = [], []
    for p in body.paths:
        p = os.path.abspath(p)
        if not os.path.isfile(p):
            skipped.append({"path": p, "reason": "not found"})
            continue
        ext = os.path.splitext(p)[1].lower()
        kind = scanner.classify(ext)
        if not kind:
            skipped.append({"path": p, "reason": "unsupported ext"})
            continue
        st = os.stat(p)
        uid = scanner._ensure_uuid(p, st.st_size)
        w = h = 0
        duration = 0.0
        if kind == "image":
            try:
                from PIL import Image
                with Image.open(p) as im:
                    w, h = im.size
            except Exception:
                pass
            scanner.make_thumb(p, uid)
        elif kind == "video":
            w, h, duration = scanner.analyze_video(p, uid)
        elif kind == "audio":
            duration = scanner._audio_duration(p)
        prompt = body.prompt
        if not prompt and kind in ("image", "video"):
            prompt = scanner.find_prompt_for(p)
        item_id, is_new = db.upsert_item(
            p, kind=kind, uuid=uid, size=st.st_size, mtime=st.st_mtime,
            width=w, height=h, duration=duration, ext=ext.lstrip("."),
            type=body.type, project=body.project, tags=body.tags,
            prompt=prompt, source="登记")
        added.append({"id": item_id, "path": p, "kind": kind, "is_new": is_new})
    return {"added": added, "skipped": skipped}


# ---------------------------------------------------------------- 扫描
@router.get("/api/roots")
def api_roots(request: Request):
    check_auth(request)
    return {"roots": scanner.load_roots(), "file": scanner.roots_file()}


@router.post("/api/scan")
def api_scan(request: Request, path: str = "", type: str = "", project: str = "",
             kind: str = ""):
    check_auth(request)
    if scanner.scanning():
        return {"started": False, "reason": "已有扫描任务在运行"}
    roots = [{"path": path, "type": type, "project": project, "kind": kind}] if path else None
    ok = scanner.start_async(roots)
    return {"started": ok}


@router.get("/api/scan/status")
def api_scan_status(request: Request):
    check_auth(request)
    return db.get_meta("scan_state") or {"running": False}


@router.post("/api/export")
def api_export(request: Request):
    check_auth(request)
    path, n = db.export_index()
    return {"path": path, "count": n}


@router.get("/api/stats")
def api_stats(request: Request):
    check_auth(request)
    out = db.facets()
    out["last_scan"] = db.get_meta("last_scan")
    out["last_backup"] = db.get_meta("last_backup")
    out["db_path"] = db.current_db_path()
    out["index_json"] = os.path.join(db.DATA_DIR, "index.json")
    return out


def _save_links(links):
    os.makedirs(os.path.dirname(scanner.LINKS_FILE), exist_ok=True)
    with open(scanner.LINKS_FILE, "w", encoding="utf-8") as f:
        json.dump(links, f, ensure_ascii=False, indent=1)


@router.get("/api/links")
def api_links(request: Request):
    check_auth(request)
    return {"links": _load_links(), "file": scanner.LINKS_FILE}


@router.delete("/api/links")
def api_link_del(request: Request, url: str):
    check_auth(request)
    key = (url or "").strip().rstrip("/")
    links = _load_links()
    keep = [x for x in links if (x.get("url") or "").strip().rstrip("/") != key]
    _save_links(keep)
    conn = db.get_conn()
    for row in conn.execute("SELECT id, path FROM items WHERE kind = 'link'").fetchall():
        if (row["path"] or "").strip().rstrip("/") == key:
            conn.execute("DELETE FROM items WHERE id = ?", (row["id"],))
    conn.commit()
    return {"ok": True, "left": len(keep)}


def _purge_one(item_id: int):
    """删一个条目，并把磁盘上的原文件一起抹掉（不可恢复）。
    链接条目：删 links.json 记录 + 封面图。条目不存在返回 None。
    """
    it = db.get_item(item_id)
    if not it:
        return None
    removed, failed = [], []
    freed = 0

    def _rm(p, note=""):
        nonlocal freed
        p = (p or "").strip()
        if not p:
            return
        try:
            if os.path.isfile(p):
                freed += os.path.getsize(p)
                os.remove(p)
                removed.append(p)
        except Exception as e:
            failed.append({"path": p, "error": str(e), "note": note})

    kind = it.get("kind") or ""
    path = it.get("path") or ""
    low = path.lower()
    if not low.startswith(("http://", "https://", "file://", "link:")):
        _rm(path, "source")

    if kind == "link":
        key = path.strip().rstrip("/")
        links = _load_links()
        for x in links:
            if (x.get("url") or "").strip().rstrip("/") == key and x.get("cover_file"):
                _rm(x["cover_file"], "cover")
        keep = [x for x in links if (x.get("url") or "").strip().rstrip("/") != key]
        if len(keep) != len(links):
            _save_links(keep)

    # 视频条目带的参考图：连图带目录一起清
    rl = it.get("refs") or []
    if isinstance(rl, str):
        try:
            rl = json.loads(rl)
        except Exception:
            rl = []
    for p in rl:
        _rm(p, "ref")
    rdir = os.path.join(REFS_DIR, str(item_id))
    if os.path.isdir(rdir):
        shutil.rmtree(rdir, ignore_errors=True)

    db.delete_item(item_id)          # 顺带清掉缩略图缓存
    return {"kind": kind, "removed": removed, "failed": failed, "freed_bytes": freed}


@router.delete("/api/item/{item_id}/purge")
def api_purge(item_id: int, request: Request):
    check_auth(request)
    r = _purge_one(item_id)
    if r is None:
        raise HTTPException(404)
    return {"purged": item_id, "kind": r["kind"], "removed": r["removed"],
            "failed": r["failed"], "freed_bytes": r["freed_bytes"],
            "freed_mb": round(r["freed_bytes"] / 1048576, 2)}


class PurgeManyIn(BaseModel):
    ids: list = []


@router.post("/api/items/purge")
def api_purge_many(body: PurgeManyIn, request: Request):
    """批量删除：勾中的一批条目连同原文件一起抹掉（不可恢复）。"""
    check_auth(request)
    gone, missing, failed, freed = [], [], [], 0
    for raw in (body.ids or []):
        try:
            iid = int(raw)
        except Exception:
            continue
        r = _purge_one(iid)
        if r is None:
            missing.append(iid)
            continue
        gone.append(iid)
        freed += r["freed_bytes"]
        failed.extend(r["failed"])
    return {"purged": gone, "missing": missing, "count": len(gone), "failed": failed,
            "freed_bytes": freed, "freed_mb": round(freed / 1048576, 2)}


@router.get("/api/item/{item_id}/ref/{idx}")
def api_item_ref(item_id: int, idx: int):
    """视频条目第 idx 张参考图（0 起）。"""
    it = db.get_item(item_id)
    if not it:
        raise HTTPException(404, "条目不存在")
    rl = _item_refs(it)
    if idx < 0 or idx >= len(rl):
        raise HTTPException(404, "没有这张参考图")
    p = rl[idx]
    if not os.path.isfile(p):
        raise HTTPException(404, "参考图文件不在了")
    import mimetypes
    mt = mimetypes.guess_type(p)[0] or "image/png"
    return FileResponse(p, media_type=mt, headers={"Cache-Control": "max-age=600"})


def _item_refs(it):
    rl = (it or {}).get("refs") or []
    if isinstance(rl, str):
        try:
            rl = json.loads(rl)
        except Exception:
            rl = []
    return list(rl)


def _item_ref_prompts(it, n=None):
    """参考图提示词数组，长度按参考图数量补齐（短了补空串）。"""
    ps = (it or {}).get("ref_prompts") or []
    if isinstance(ps, str):
        try:
            ps = json.loads(ps)
        except Exception:
            ps = []
    if not isinstance(ps, list):
        ps = []
    ps = [str(x or "") for x in ps]
    if n:
        while len(ps) < n:
            ps.append("")
        ps = ps[:max(n, 0)]
    return ps


@router.post("/api/item/{item_id}/refs")
async def api_item_refs_add(item_id: int, request: Request,
                            files: List[UploadFile] = File(...),
                            prompts: str = Form("")):
    """给已入库的视频补参考图：追加到 data\\refs\\<id>\\，编号接着往下排。

    prompts 是这次新加几张图各自提示词的 JSON 数组（可空，按顺序对上）。
    """
    check_auth(request)
    it = db.get_item(item_id)
    if not it:
        raise HTTPException(404, "条目不存在")
    rl = _item_refs(it)
    rps = _item_ref_prompts(it, len(rl))
    try:
        given = json.loads(prompts) if prompts else []
    except Exception:
        given = []
    if not isinstance(given, list):
        given = []
    rdir = os.path.join(REFS_DIR, str(item_id))
    os.makedirs(rdir, exist_ok=True)
    added = 0
    for f in files:
        n = len(rl) + 1
        rname = _fix_filename(f.filename or f"ref{n}.png")
        rext = os.path.splitext(rname)[1].lower() or ".png"
        rstem = _safe_name(rname, f"ref{n}")
        dst = _unique_path(rdir, f"{n:02d}_{rstem}", rext)
        with open(dst, "wb") as out:
            shutil.copyfileobj(f.file, out)
        rl.append(dst)
        rps.append(str(given[added] or "") if added < len(given) else "")
        added += 1
    if added:
        db.update_item(item_id, refs=rl, ref_prompts=rps)
    return {"ok": True, "added": added, "refs": len(rl)}


@router.delete("/api/item/{item_id}/ref/{idx}")
def api_item_ref_del(item_id: int, idx: int, request: Request):
    """去掉某一张参考图（文件一起删，后面的编号往前收，提示词一起对位收缩）。"""
    check_auth(request)
    it = db.get_item(item_id)
    if not it:
        raise HTTPException(404, "条目不存在")
    rl = _item_refs(it)
    if idx < 0 or idx >= len(rl):
        raise HTTPException(404, "没有这张参考图")
    rps = _item_ref_prompts(it, len(rl))
    p = rl.pop(idx)
    if 0 <= idx < len(rps):
        rps.pop(idx)
    try:
        if os.path.isfile(p):
            os.remove(p)
    except Exception:
        pass
    db.update_item(item_id, refs=rl, ref_prompts=rps)
    return {"ok": True, "refs": len(rl)}


class RefPromptIn(BaseModel):
    prompt: str = ""


@router.post("/api/item/{item_id}/ref/{idx}/prompt")
def api_item_ref_prompt(item_id: int, idx: int, payload: RefPromptIn, request: Request):
    """改写某一张参考图自己的提示词。"""
    check_auth(request)
    it = db.get_item(item_id)
    if not it:
        raise HTTPException(404, "条目不存在")
    rl = _item_refs(it)
    if idx < 0 or idx >= len(rl):
        raise HTTPException(404, "没有这张参考图")
    rps = _item_ref_prompts(it, len(rl))
    while len(rps) <= idx:
        rps.append("")
    rps[idx] = payload.prompt or ""
    db.update_item(item_id, ref_prompts=rps)
    return {"ok": True, "ref_prompts": rps}


class MoveIn(BaseModel):
    folder: str = ""


@router.post("/api/item/{item_id}/move")
def api_item_move(item_id: int, body: MoveIn, request: Request):
    """把音乐文件搬进 素材库\\音乐\\<folder>\\ 下（同名加序号不覆盖），索引原地更新。"""
    check_auth(request)
    it = db.get_item(item_id)
    if not it:
        raise HTTPException(404, "条目不存在")
    if it["kind"] != "audio":
        raise HTTPException(400, "只有音乐条目能按标签归档")
    src = it["path"]
    if not src or not os.path.exists(src):
        raise HTTPException(400, "源文件已不存在，没法移动")
    sub = _safe_name(body.folder or "", "")
    root = os.path.abspath(UPLOAD_DIRS["audio"])
    dest_dir = root if not sub else os.path.abspath(os.path.join(root, sub))
    if dest_dir != root and not dest_dir.startswith(root + os.sep):
        raise HTTPException(400, "文件夹名不合法")
    src_path = os.path.abspath(src)
    if os.path.dirname(src_path) == dest_dir:
        return {"path": src_path, "dir": dest_dir, "moved": False,
                "note": "已经在这个文件夹里了"}
    stem, ext = os.path.splitext(os.path.basename(src_path))
    dst = _unique_path(dest_dir, _safe_name(stem, "track"), ext)
    shutil.move(src_path, dst)
    size = os.path.getsize(dst)
    st = os.stat(dst)
    uid = scanner._ensure_uuid(dst, size)
    db.relocate_item(item_id, dst, size=size, mtime=st.st_mtime, uuid=uid)
    return {"path": dst, "dir": dest_dir, "moved": True}


@router.post("/api/item/{item_id}/cover")
async def api_item_cover(item_id: int, request: Request,
                         cover: Optional[List[UploadFile]] = File(None)):
    """给链接条目换封面：落新图、改 links.json 与库里的 uuid，旧封面连同旧缩略图一起删。"""
    check_auth(request)
    it = db.get_item(item_id)
    if not it:
        raise HTTPException(404)
    if not cover:
        raise HTTPException(400, "没有收到图片")
    f = cover[0]
    cname = _fix_filename(f.filename or "")
    cext = os.path.splitext(cname)[1].lower()
    if cext not in scanner.IMG_EXTS:
        raise HTTPException(400, f"只支持图片格式，收到 {cext or '未知'}")

    url = (it.get("path") or "").strip()
    title = it.get("filename") or it.get("dir") or "cover"

    # 先找这条链接原来的封面：能原地覆盖就不生成 "_2" 副本
    links = _load_links()
    rec = None
    for x in links:
        if (x.get("url") or "").strip().rstrip("/") == url.rstrip("/"):
            rec = x
            break
    old_cover = (rec or {}).get("cover_file") or ""
    base = None
    if old_cover:
        d = os.path.dirname(os.path.abspath(old_cover))
        if d == os.path.abspath(LINK_COVER_DIR):
            base = re.sub(r"_\d+$", "", os.path.splitext(os.path.basename(old_cover))[0])
    if base:
        dst = os.path.join(LINK_COVER_DIR, _safe_name(base, "cover") + cext)
    else:
        dst = _unique_path(LINK_COVER_DIR, _safe_name(f"{title}_封面", "cover"), cext)

    with open(dst, "wb") as out:
        shutil.copyfileobj(f.file, out)
    new_uid = scanner._ensure_uuid(dst, os.path.getsize(dst))
    scanner.make_thumb(dst, new_uid)

    old_files = [old_cover]
    if rec is not None:
        rec["cover_uuid"] = new_uid
        rec["cover_file"] = dst
        _save_links(links)

    old_uid = it.get("uuid") or ""
    conn = db.get_conn()
    conn.execute(
        "UPDATE items SET uuid=?, size=?, mtime=?, updated_at=? WHERE id=?",
        (new_uid, os.path.getsize(dst), os.path.getmtime(dst),
         datetime.now().strftime("%Y-%m-%d %H:%M:%S"), item_id))
    conn.commit()

    removed = []
    for p in old_files:
        if p and os.path.abspath(p) != os.path.abspath(dst) and os.path.isfile(p):
            try:
                os.remove(p)
                removed.append(p)
            except Exception:
                pass
    if old_uid and old_uid != new_uid:
        for ext in (".webp", ".fail"):
            p = os.path.join(db.THUMB_DIR, old_uid + ext)
            if os.path.isfile(p):
                try:
                    os.remove(p)
                    removed.append(p)
                except Exception:
                    pass
    return {"ok": True, "id": item_id, "cover_file": dst,
            "uuid": new_uid, "old_removed": removed}


@router.post("/api/upload_link")
async def api_upload_link(request: Request,
                          url: str = Form(""), type: str = Form(""),
                          title: str = Form(""), note: str = Form(""),
                          project: str = Form(""), tags: str = Form(""),
                          account_name: str = Form(""), account: str = Form(""),
                          password: str = Form(""), replace: int = Form(0),
                          cover: Optional[List[UploadFile]] = File(None)):
    """链接上传 / 编辑回写：网址 + 封面图（可选）+ 用途/项目/标签 + 说明。

    replace=1 时按表单原样覆盖（编辑抽屉回写用，允许清空字段）；
    默认 0 则保留已有值，和旧的「再次收藏同一网址」行为一致。
    """
    check_auth(request)
    u = (url or "").strip()
    if not u:
        raise HTTPException(400, "网址不能为空")
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    host = u.split("//", 1)[-1].split("/")[0]
    tag_list = [s.strip() for s in re.split(r"[,，]", tags or "") if s.strip()]

    uid = ""
    cover_path = ""
    if cover:
        f = cover[0]
        cname = _fix_filename(f.filename or "")
        cext = os.path.splitext(cname)[1].lower()
        if cext in scanner.IMG_EXTS:
            dst = _unique_path(LINK_COVER_DIR, _safe_name(cname, "cover"), cext)
            with open(dst, "wb") as out:
                shutil.copyfileobj(f.file, out)
            uid = scanner._ensure_uuid(dst, os.path.getsize(dst))
            scanner.make_thumb(dst, uid)
            cover_path = dst

    links = _load_links()
    rec = None
    for it in links:
        if (it.get("url") or "").strip().rstrip("/") == u.rstrip("/"):
            rec = it
            break
    if rec is None:
        is_new = True
        rec = {"url": u, "title": title or host, "type": type,
               "project": project, "tags": tag_list, "note": note,
               "account_name": account_name, "account": account,
               "password": password}
        links.append(rec)
    elif replace:
        is_new = False
        rec["title"] = title or rec.get("title") or host
        rec["type"] = type
        rec["project"] = project
        rec["tags"] = tag_list
        rec["note"] = note
        rec["account_name"] = account_name
        rec["account"] = account
        rec["password"] = password
    else:
        is_new = False
        rec["type"] = type or rec.get("type", "")
        rec["project"] = project or rec.get("project", "")
        rec["note"] = note or rec.get("note", "")
        rec["title"] = title or rec.get("title") or host
        if tag_list:
            rec["tags"] = list(dict.fromkeys(list(rec.get("tags", [])) + tag_list))
        if account_name:
            rec["account_name"] = account_name
        if account:
            rec["account"] = account
        if password:
            rec["password"] = password
    if uid:
        rec["cover_uuid"] = uid
    if cover_path:
        rec["cover_file"] = cover_path
    _save_links(links)

    item_id, _ = db.upsert_item(
        u, kind="link", uuid=uid or rec.get("cover_uuid", ""), dir=host,
        filename=rec.get("title") or host, ext="url",
        type=rec.get("type", ""), project=rec.get("project", ""),
        tags=rec.get("tags", []), note=rec.get("note", ""), source="上传")
    return {"ok": True, "id": item_id, "has_cover": bool(uid),
            "update": not is_new}


# ---------------------------------------------------------------- 用途（自定义标签）
class TypeIn(BaseModel):
    kind: str = "image"
    name: str


@router.get("/api/types")
def api_types(request: Request):
    check_auth(request)
    return {"groups": db.type_groups()}


@router.post("/api/types")
def api_type_add(body: TypeIn, request: Request):
    check_auth(request)
    return db.add_type(body.kind, body.name)


@router.delete("/api/types")
def api_type_del(request: Request, kind: str = "image", name: str = ""):
    check_auth(request)
    return db.remove_type(kind, name)


# 子标签：挂在「主标签 + 副标签」底下（图片 → 角色 → 写实 / 3D / 真人）
class SubTagIn(BaseModel):
    kind: str = "image"
    type: str = ""
    name: str = ""


@router.get("/api/subtags")
def api_subtags(request: Request, kind: str = ""):
    check_auth(request)
    return {"groups": db.sub_groups(kind or None)}


@router.post("/api/subtags")
def api_subtag_add(body: SubTagIn, request: Request):
    check_auth(request)
    r = db.add_sub(body.type, body.name, body.kind)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "添加失败")
    return {"ok": True, "groups": db.sub_groups(body.kind or None)}


@router.delete("/api/subtags")
def api_subtag_del(request: Request, type: str = "", name: str = "", kind: str = ""):
    check_auth(request)
    return db.remove_sub(type, name, kind)


# ---------------------------------------------------------------- skill / 备份
@router.post("/api/skills/import")
def api_skills_import(request: Request):
    check_auth(request)
    return scanner.import_skills()


@router.post("/api/skill/upload")
async def api_skill_upload(request: Request,
                           files: List[UploadFile] = File(...),
                           type: str = Form(""), note: str = Form("")):
    """skill 专用上传：选 SKILL.md（可多选）+ 用途 + 说明。"""
    check_auth(request)
    root = SKILL_UP_DIR
    os.makedirs(root, exist_ok=True)
    saved, skipped = [], []
    for f in files:
        name = _fix_filename(f.filename or "SKILL.md")
        if os.path.splitext(name)[1].lower() not in (".md", ".markdown"):
            skipped.append(name)
            continue
        raw = f.file.read()
        text = raw.decode("utf-8", "ignore")
        head = scanner._parse_frontmatter(text)
        slug = (head.get("name") or os.path.splitext(os.path.basename(name))[0] or "skill").strip()
        slug = re.sub(r"[\s\\/:*?\"<>|]+", "_", slug)[:60] or "skill"
        d = os.path.join(root, slug)
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, "SKILL.md")
        with open(dst, "wb") as out:
            out.write(raw)
        uid = "s" + hashlib.sha1(os.path.abspath(dst).encode("utf-8")).hexdigest()
        iid, is_new = db.upsert_item(
            dst, kind="skill", uuid=uid, filename=head.get("name") or slug,
            ext="md", dir=d, size=os.path.getsize(dst),
            mtime=os.stat(dst).st_mtime, type=type, project="上传",
            note=(head.get("description") or note or "")[:1500], source="上传")
        saved.append({"id": iid, "name": head.get("name") or slug, "is_new": is_new})
    return {"saved": saved, "skipped": skipped}

# ---------------------------------------------------------------- 站点反代（剥离 iframe 拦截头）
# DeepSeek：主站写了 CSP frame-ancestors 'none'，且静态 CDN 限制 CORS，
# iframe 直连会白屏/报「页面资源加载异常」。这里主站 + CDN 都走本机反代。
_PROXY_SITES = {
    "deepseek": "https://chat.deepseek.com",
    # 椒图：站点按 outerWidth/innerWidth 判「页面缩放」，嵌 iframe 必弹「缩放异常」；
    # 走反代后可以注入脚本把 outer 尺寸按成 iframe 自己的尺寸，弹窗就不会出现
    "jiaotu": "https://www.jiaotuai.cn",
}
# deepseek 的静态资源在另一个域（限制 CORS，带 crossorigin 的脚本会被浏览器拒载），
# 统一走 /api/proxy/deepseek/cdn/... 反代，让资源变成同源。
_PROXY_CDN_HOST = {"deepseek": "fe-static.deepseek.com"}
# 其余站点的额外域名（静态资源 / 鉴权），统一走 /api/proxy/<site>/h/<host>/<path>
_PROXY_ALT_HOSTS = {
    "jiaotu": ["static.jiaotuai.cn"],
}
_PROXY_ALT_SUB = "h/"
_PROXY_CDN_SUB = "cdn/"
# CDN 资源 URL 附加的版本参数：早期反代有 bug 返回过 404，浏览器把 404 缓存了，
# 这里换一个 URL key 强制所有浏览器重新拉取（响应体不变，SRI 仍能过）。
_PROXY_CB = "_v=20261128"
_PROXY_BLOCK_RESP_HDRS = {
    "x-frame-options", "content-security-policy", "content-security-policy-report-only",
    "cross-origin-opener-policy", "cross-origin-embedder-policy",
}

# 注入到 DeepSeek 反代页：把运行时 fetch / XHR 发往主站 & CDN 的请求改写到代理前缀，
# 否则页面里的相对/绝对 API 地址会跑出代理，回到被 CSP 拦截的直连。
_DEEPSEEK_REWRITE_JS = r"""
<script>
(function(){
  var HOSTMAP = __HOSTMAP__;
  var PREFIX = "__PREFIX__";
  function rewrite(u){
    if (!u || typeof u !== 'string') return u;
    if (u.indexOf('/api/proxy/') === 0) return u;
    if (/^data:|^blob:|^#/i.test(u)) return u;
    if (/^(https?:)?\/\//i.test(u)) {
      try {
        var p = new URL(u, location.href);
        var pre = HOSTMAP[p.hostname];
        if (pre) return pre + p.pathname.replace(/^\//,'') + p.search + p.hash;
        // 页面用 location.origin 拼出来的同源 /api/...（telemetry、聊天等）也转给代理，
        // 否则会直接打在我们源上 404
        if (p.hostname === location.hostname &&
            p.pathname.indexOf('/api/') === 0 &&
            p.pathname.indexOf('/api/proxy/') !== 0) {
          return PREFIX + p.pathname.replace(/^\//,'') + p.search + p.hash;
        }
        return u;
      } catch(e){ return u; }
    }
    return PREFIX + u.replace(/^\//,'');
  }
  var of = window.fetch;
  if (of) {
    window.fetch = function(input, init){
      try {
        if (typeof input === 'string') input = rewrite(input);
        else if (input && typeof input.url === 'string')
          input = new Request(rewrite(input.url), input);
      } catch(e){}
      return of.apply(this, arguments);
    };
  }
  var oo = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url){
    try { arguments[1] = rewrite(url); } catch(e){}
    return oo.apply(this, arguments);
  };
  try {
    var osb = navigator.sendBeacon;
    if (osb) {
      navigator.sendBeacon = function(url, data){
        try { url = rewrite(url); } catch(e){}
        return osb.call(this, url, data);
      };
    }
  } catch(e){}
})();
</script>
"""

# 椒图 / 类似的站点会拿 outerWidth 比对 innerWidth，判断「页面被缩放」。
# 在 iframe 里 outer 是主窗口的尺寸，必然对不上，所以按 iframe 自己的内尺寸顶上。
_PROXY_SCALE_FIX_JS = r"""
<script>
(function(){
  try { Object.defineProperty(window, 'outerWidth', { get: function(){ return window.innerWidth; }, configurable: true }); } catch(e){}
  try { Object.defineProperty(window, 'outerHeight', { get: function(){ return window.innerHeight; }, configurable: true }); } catch(e){}
})();
</script>
"""


def _proxy_resolve(site, sub):
    """返回 ((base_url, rewrite_prefix), is_cdn, upstream_sub) 或 None。"""
    base = _PROXY_SITES.get(site)
    if not base:
        return None
    prefix = "/api/proxy/%s/" % site
    cdn_host = _PROXY_CDN_HOST.get(site)
    if cdn_host and sub.startswith(_PROXY_CDN_SUB):
        return (("https://" + cdn_host, prefix + _PROXY_CDN_SUB), True, sub[len(_PROXY_CDN_SUB):])
    # 额外域名：/api/proxy/jiaotu/h/static.jiaotuai.cn/xxx
    if sub.startswith(_PROXY_ALT_SUB):
        rest = sub[len(_PROXY_ALT_SUB):]
        host, _, path = rest.partition("/")
        if host in (_PROXY_ALT_HOSTS.get(site) or []):
            return (("https://" + host, prefix + _PROXY_ALT_SUB + host + "/"), False, path)
        return None
    return ((base, prefix), False, sub)


def _proxy_hostmap(site, prefix):
    """运行时要改写的「上游域名 -> 本机前缀」映射。"""
    m = {}
    main_host = urllib.parse.urlparse(_PROXY_SITES[site]).netloc
    m[main_host] = prefix
    cdn_host = _PROXY_CDN_HOST.get(site)
    if cdn_host:
        m[cdn_host] = prefix + _PROXY_CDN_SUB
    for h in (_PROXY_ALT_HOSTS.get(site) or []):
        m[h] = prefix + _PROXY_ALT_SUB + h + "/"
    return m


def _proxy_rewrite_abs(html, host, prefix, cb=None):
    """把页面里指向 host 的绝对/协议相对地址改写到代理前缀；cb 非空时附加版本参数。"""
    def _with_cb(u):
        if not cb:
            return u
        return u + ("&" if "?" in u else "?") + cb
    html = re.sub(r"""(https?://""" + re.escape(host) + r"""[^"'\\\s]*)""",
                  lambda m: _with_cb(prefix + urllib.parse.quote(
                      urllib.parse.urlparse(m.group(1)).path.lstrip("/"), safe="/?=&%")),
                  html)
    html = re.sub(r"""//""" + re.escape(host) + r"""([^"'\\\s]*)""",
                  lambda m: _with_cb(prefix + urllib.parse.quote(
                      m.group(1).lstrip("/"), safe="/?=&%")),
                  html)
    return html


def _proxy_fix_set_cookie(v):
    """改写成本机源能收下的 cookie：

    - 剥 Domain=：域名 cookie 挂不到 127.0.0.1 上，只能落成 host-only
    - 剥 Secure：我们跑在 http://127.0.0.1，带 Secure 的 cookie 会被浏览器直接丢掉
      （登录态就是这样丢的：上游发了一堆 Secure cookie，浏览器一条都没存）
    - SameSite=None 没有 Secure 是非法组合，降成 Lax
    """
    parts = [p.strip() for p in v.split(";")]
    keep = []
    for p in parts:
        low = p.lower()
        if low.startswith("domain=") or low.startswith("secure"):
            continue
        if low.startswith("samesite=none"):
            p = "SameSite=Lax"
        keep.append(p)
    return "; ".join(keep)


def _proxy_apply_cookies(resp, set_cookies):
    """多条 Set-Cookie 必须逐条塞进原始头，塞字典只留第一条（登录态会缺一半 cookie）。"""
    for c in set_cookies:
        try:
            resp.raw_headers.append((b"set-cookie", c.encode("latin-1")))
        except Exception:
            pass
    return resp


def _proxy_rewrite_html(html, site, base, prefix=None, cdn_prefix=None):
    """把页面里指向上游各域名的绝对地址改写到代理前缀，相对地址交给浏览器按代理基址解析。"""
    if prefix is None:
        prefix = "/api/proxy/%s/" % site
    origin = urllib.parse.urlparse(base)
    # 绝对地址：https://chat.deepseek.com/xxx -> /api/proxy/deepseek/xxx
    html = re.sub(r"""(https?://""" + re.escape(origin.netloc) + r"""[^"'\\\s]*)""",
                  lambda m: prefix + urllib.parse.quote(
                      urllib.parse.urlparse(m.group(1)).path.lstrip("/"), safe="/?=&%"),
                  html)
    # 协议相对地址：//chat.deepseek.com/xxx
    html = re.sub(r"""//""" + re.escape(origin.netloc) + r"""([^"'\\\s]*)""",
                  lambda m: prefix + urllib.parse.quote(m.group(1).lstrip("/"), safe="/?=&%"),
                  html)
    # DeepSeek：静态资源在 fe-static.deepseek.com（限制 CORS），一并改写到 CDN 反代前缀
    if site == "deepseek":
        cdn = cdn_prefix or (prefix + _PROXY_CDN_SUB)
        html = _proxy_rewrite_abs(html, "fe-static.deepseek.com", cdn, cb=_PROXY_CB)
    # 额外域名（椒图的静态域）逐个改写到 /h/<host>/ 前缀
    for host in (_PROXY_ALT_HOSTS.get(site) or []):
        if host == origin.netloc:
            continue
        html = _proxy_rewrite_abs(html, host, prefix + _PROXY_ALT_SUB + host + "/", cb=_PROXY_CB)
    # 注入运行时改写脚本：让页面里的 fetch / XHR / sendBeacon 也留在代理内。
    # DeepSeek 的脚本资源走 cdn/ 前缀；其余站点用统一的 HOSTMAP。
    # 根相对地址（href="/assets/x.js"）：页面现在挂在 /api/proxy/<site>/ 下，
    # 不补前缀就会跑到我们自己的根目录去 404
    html = re.sub(r"""(\b(?:href|src|action)=["'])/(?!api/proxy/)([^"']*)""",
                  lambda m: m.group(1) + prefix + m.group(2), html)
    hostmap = _proxy_hostmap(site, prefix)
    js = _DEEPSEEK_REWRITE_JS.replace(
        "__HOSTMAP__", json.dumps(hostmap, ensure_ascii=False)).replace("__PREFIX__", prefix)
    if site == "jiaotu":
        js = _PROXY_SCALE_FIX_JS + js
    # 页面自带的 CSP meta 也一并摘掉（有些站点把 frame-ancestors 写进 meta）
    html = re.sub(r"""<meta[^>]*http-equiv=["']?content-security-policy["']?[^>]*>""",
                  "", html, flags=re.I)
    if "</head>" in html:
        html = html.replace("</head>", js + "</head>", 1)
    elif "<head>" in html:
        html = html.replace("<head>", "<head>" + js, 1)
    else:
        html = js + html
    return html


@router.api_route("/api/proxy/{site}/{sub:path}",
               methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
async def api_proxy_site(site: str, sub: str, request: Request):
    # 本机访问直接放行：网页版（8848 多用户模式）没登录时 check_auth 会回 401，
    # 四个 AI 站点的 iframe 就全卡在转圈。反代只对本机开放，不往外网开口子。
    ip = (request.client.host if request.client else "") or ""
    if not _ip_private(ip):
        check_auth(request)
    resolved = _proxy_resolve(site, sub)
    if not resolved:
        raise HTTPException(404, "未知代理站点")
    (base, prefix), is_cdn, up_sub = resolved
    target = base.rstrip("/") + "/" + (up_sub or "").lstrip("/")
    if request.url.query:
        target += "?" + str(request.url.query)
    # 必须透传浏览器带来的 cookie / content-type / 请求体，登录态和聊天
    # （POST + SSE 流式）才能端到端打通。
    headers = {"User-Agent": _PROXY_UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    body = None
    if not is_cdn:
        # 除了逐跳头，其余请求头全透传：DeepSeek 会带一堆自定义鉴权头
        # （x-ds-* 之类），以前只透传固定白名单，登录和聊天接口直接被判非法请求
        skip = {"host", "content-length", "connection", "keep-alive",
                "transfer-encoding", "upgrade", "proxy-connection", "te", "trailer"}
        for k, v in request.headers.items():
            if k.lower() in skip:
                continue
            headers[k] = v
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            body = await request.body()
    try:
        # 这一步是同步 curl，必须丢到线程池：否则一个 iframe 的资源请求会把整个
        # 事件循环堵住，四站页面的几十个 js/css 只能排队，用户看到就是「比豆包慢十倍」
        up = await run_in_threadpool(
            _proxy_upstream_request, request.method, target, headers, body, site)
    except Exception as e:
        # 页面请求失败就给一张说明页，别让用户对着空白 iframe 猜
        if "text/html" in (request.headers.get("accept") or ""):
            tip = "上游站点连接失败"
            return HTMLResponse(
                "<html><body style='margin:0;height:100vh;display:flex;align-items:center;"
                "justify-content:center;background:#16161a;color:#c9c9d1;"
                "font:15px/1.9 system-ui,sans-serif;text-align:center'>"
                "<div><div style='font-size:20px;margin-bottom:10px'>暂时打不开%s</div>"
                "%s<br><span style='opacity:.65'>%s</span></div></body></html>"
                % (_PROXY_SITES.get(site, ("", ""))[0] and site, tip, str(e)[:120]),
                status_code=502)
        raise HTTPException(502, "代理拉取失败：%s" % repr(e))
    out_headers = {}
    set_cookies = []
    # 上游的 Set-Cookie 是好几条同名头，curl_cffi 的 .items() 会把它们用「, 」拼成一条，
    # 再原样回写浏览器就只算一条 cookie（登录态丢一半）。multi_items() 能拿到逐条。
    try:
        pairs = up.headers.multi_items()
    except Exception:
        pairs = list(up.headers.items())
    for k, v in pairs:
        kl = k.lower()
        if kl in _PROXY_BLOCK_RESP_HDRS:
            continue
        if kl in ("transfer-encoding", "content-length", "connection",
                  "content-encoding", "content-type"):
            continue
        if kl == "set-cookie":
            # 万一还是拼在一起，按「, 名字=」切回多条，Secure/SameSite 才能逐条剥干净
            for one in re.split(r",\s*(?=[A-Za-z0-9_\-]+=)", v):
                one = one.strip()
                if one:
                    set_cookies.append(_proxy_fix_set_cookie(one))
            continue
        # 上游重定向回自己的域名时，把 Location 改回代理前缀，避免跳出 iframe
        if kl == "location":
            try:
                pu = urllib.parse.urlparse(v)
                hit = _proxy_hostmap(site, prefix).get(pu.netloc)
                if hit:
                    v = hit + pu.path.lstrip("/") + (
                        ("?" + pu.query) if pu.query else "") + pu.fragment
            except Exception:
                pass
        out_headers[k] = v
    ctype = (up.headers.get("Content-Type") or "").lower()
    # 页面 HTML：收齐后剥头 + 链接/脚本改写；其余资源（脚本/样式/图片/视频/JSON/SSE）流式透传
    if "text/html" in ctype:
        chunks = []
        for chunk in up.iter_content():
            if chunk:
                chunks.append(chunk)
        up.close()
        raw = b"".join(chunks).decode("utf-8", "replace")
        cdn_prefix = (prefix + _PROXY_CDN_SUB) if site == "deepseek" else None
        body_txt = _proxy_rewrite_html(raw, site, base, prefix=prefix, cdn_prefix=cdn_prefix)
        out_headers["Content-Security-Policy"] = "frame-ancestors 'self'"
        # 反代页面绝不能让浏览器缓存：改过一次注入脚本，缓存里的旧 HTML 会让人以为没改
        out_headers["Cache-Control"] = "no-store, max-age=0"
        return _proxy_apply_cookies(HTMLResponse(body_txt, headers=out_headers), set_cookies)
    if request.method == "HEAD":
        up.close()
        return _proxy_apply_cookies(Response(status_code=up.status_code, headers=out_headers), set_cookies)

    def _iter():
        try:
            for chunk in up.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            up.close()

    resp = StreamingResponse(_iter(), status_code=up.status_code, headers=out_headers,
                             media_type=up.headers.get("Content-Type") or "application/octet-stream")
    return _proxy_apply_cookies(resp, set_cookies)
