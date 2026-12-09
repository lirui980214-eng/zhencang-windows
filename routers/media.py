"""帧藏路由 · 首页 / 缩略图 / 媒体文件

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


PORT = int(os.environ.get("GALLERY_PORT") or 8848)
ALLOWED_EXT = scanner.IMG_EXTS | scanner.VIDEO_EXTS | scanner.AUDIO_EXTS


# ---------------------------------------------------------------- 页面与静态
@router.get("/")
def index(request: Request):
    check_auth(request)
    # 首页必须每次回源：页面里用 ?v= 抬版本号来换掉 app.js/style.css，
    # 但 index.html 本身一旦被缓存，那个新 ?v= 就带不出来（改了界面用户一直是旧的）。
    return FileResponse(os.path.join(db.WEB_DIR, "index.html"),
                        headers={"Cache-Control": "no-cache"})


@router.get("/health")
def health():
    # 多用户模式不对外暴露库里的条目数，只回一个可用信号
    if MULTI_USER:
        return {"ok": True, "multi": True}
    return {"ok": True, "port": PORT, "count": db.count_items(), "multi": False}


@router.get("/thumb/{item_id}")
def thumb(item_id: int):
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "not found")
    uid = item.get("uuid") or ""
    if uid:
        tp = scanner.thumb_path(uid)
        if not os.path.exists(tp) and not os.path.exists(scanner.fail_mark(uid)):
            kind = item.get("kind") or "image"
            if kind == "video":
                scanner.analyze_video(item["path"], uid)
            elif kind == "image":
                scanner.make_thumb(item["path"], uid)
        if os.path.exists(tp):
            return FileResponse(tp, media_type="image/webp",
                                headers={"Cache-Control": "max-age=604800"})
    # 链接兜底：库里 uuid 没绑封面时，按 links.json 记录的封面现取一张
    if (item.get("kind") or "") == "link":
        try:
            key = (item.get("path") or "").strip().rstrip("/")
            for x in _load_links():
                if (x.get("url") or "").strip().rstrip("/") != key:
                    continue
                cf = (x.get("cover_file") or "").strip()
                cu = (x.get("cover_uuid") or "").strip()
                if not cf or not os.path.isfile(cf):
                    break
                if cu and not os.path.exists(scanner.thumb_path(cu)):
                    try:
                        scanner.make_thumb(cf, cu)
                    except Exception:
                        pass
                if cu and os.path.exists(scanner.thumb_path(cu)):
                    return FileResponse(scanner.thumb_path(cu), media_type="image/webp",
                                        headers={"Cache-Control": "max-age=604800"})
                return FileResponse(cf)
        except Exception:
            pass
    return Response(content=PLACEHOLDER, media_type="image/svg+xml")


@router.get("/media/{item_id}")
def media(item_id: int, request: Request):
    """视频 / 音频流式播放（支持 Range，可拖动进度条）。"""
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "not found")
    p = item["path"]
    if not os.path.exists(p):
        raise HTTPException(404, "源文件已不存在（可能被移动或删除）")
    import mimetypes
    mt = mimetypes.guess_type(p)[0] or "application/octet-stream"
    return FileResponse(p, media_type=mt)


@router.head("/media/{item_id}")
def media_head(item_id: int):
    """播放器 / 下载器探测文件大小时会发 HEAD。"""
    item = db.get_item(item_id)
    if not item or not os.path.exists(item["path"]):
        raise HTTPException(404)
    import mimetypes
    p = item["path"]
    mt = mimetypes.guess_type(p)[0] or "application/octet-stream"
    return Response(headers={
        "Content-Length": str(os.path.getsize(p)),
        "Content-Type": mt,
        "Accept-Ranges": "bytes",
    })


@router.get("/img/{item_id}")
def image(item_id: int):
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "not found")
    p = item["path"]
    if not os.path.exists(p):
        raise HTTPException(404, "源文件已不存在（可能被移动或删除）")
    return FileResponse(p, headers={"Cache-Control": "max-age=3600"})


@router.get("/cover/{item_id}")
def link_cover(item_id: int, request: Request):
    """链接条目的封面原图：优先 links.json 记的 cover_file，退回归缩略图。"""
    check_auth(request)
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "not found")
    url = (item.get("path") or "").strip().rstrip("/")
    for it in _load_links():
        if (it.get("url") or "").strip().rstrip("/") != url:
            continue
        cf = it.get("cover_file") or ""
        if cf and os.path.isfile(cf):
            return FileResponse(cf)
    uid = item.get("uuid") or ""
    if uid:
        tp = scanner.thumb_path(uid)
        if os.path.exists(tp):
            return FileResponse(tp, media_type="image/webp")
    raise HTTPException(404, "这条链接没有封面图")


@router.get("/file/{item_id}")
def raw_file(item_id: int):
    """skill 的 SKILL.md、链接的说明等纯文本，供网页里直接阅读。"""
    item = db.get_item(item_id)
    if not item or not os.path.exists(item["path"]):
        raise HTTPException(404)
    return FileResponse(item["path"], media_type="text/plain; charset=utf-8")


@router.get("/download/{item_id}")
def download(item_id: int):
    item = db.get_item(item_id)
    if not item or not os.path.exists(item["path"]):
        raise HTTPException(404)
    return FileResponse(item["path"], filename=item["filename"])


# ---------------------------------------------------------------- 上传 / 按路径加入
@router.get("/api/native_file")
def api_native_file(request: Request, path: str):
    """原生文件选择后的上传预览，只允许素材媒体扩展名。"""
    check_auth(request)
    p = os.path.abspath((path or "").strip().strip('"'))
    if not os.path.isfile(p):
        raise HTTPException(404, "文件不存在")
    if os.path.splitext(p)[1].lower() not in ALLOWED_EXT:
        raise HTTPException(403, "这个格式不能预览")
    return FileResponse(p)
