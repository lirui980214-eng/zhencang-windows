"""视觉参考资产库 · 扫描入库

只建索引 + 缩略图，不动原文件。
支持五类条目：image / video / audio / link / skill。

几条约定：
1. 视频抽一帧做封面（优先 PyAV，失败退回 ffmpeg 命令行），同时记下时长与分辨率；
2. 同目录下若存在「提示词.txt」这类文本，自动配对该文件的 prompt（仅在该条 prompt 为空时写入，不覆盖手改内容）；
3. 链接来自「素材库/链接/links.json」，skill 来自「素材库/skill归档」下的 SKILL.md；
4. 目录遍历在后台线程跑，进度写进 meta，网页可轮询。
"""
import hashlib
import json
import os
import re
import subprocess
import threading
import time

from PIL import Image, ImageOps

import db

IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
            ".tif", ".tiff", ".psd", ".avif", ".heic", ".jfif"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v",
              ".flv", ".wmv", ".mpg", ".mpeg", ".ts", ".mxf", ".rmvb"}
AUDIO_EXTS = {".mp3", ".wav", ".flac", ".m4a", ".aac",
              ".ogg", ".wma", ".opus", ".ape", ".aiff"}

# 出现这些文件名/后缀，就当作该目录的提示词来源
PROMPT_KEYWORDS = ("提示词", "prompt", "反推", "咒语")

# 明显不该扫的目录
SKIP_DIR_NAMES = {
    "$recycle.bin", "system volume information", "windowsapps", "program files",
    "program files (x86)", "node_modules", ".git", "__pycache__", ".venv", "venv",
    "site-packages", "cache", "code cache", "gpucache", "dawncache", "blob_storage",
    "appdata", "windows", "temp", "tmp", "thumbnails", "licenses",
    "备份",
}

THUMB_MAX = 360
THUMB_QUALITY = 78
SHA1_MAX_SIZE = 24 * 1024 * 1024   # 超过这个体积只按 size+mtime 判重
PROMPT_MAX_CHARS = 4000

FFMPEG = None

_lock = threading.Lock()

DEFAULT_ROOTS = [
    {"path": r"E:\素材", "type": "", "project": "素材"},
    {"path": r"D:\下载", "type": "", "project": "下载"},
    {"path": r"D:\百度网盘下载", "type": "", "project": "网盘"},
    {"path": r"E:\AI视频", "type": "参考", "project": "AI视频"},
    {"path": r"E:\社群核心资源共享", "type": "", "project": "社群资源"},
    {"path": r"D:\素材管理器", "type": "", "project": "素材管理器"},
]


def roots_file():
    return os.path.join(db.BASE_DIR, "scan_roots.json")


def load_roots():
    p = roots_file()
    if not os.path.exists(p):
        with open(p, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_ROOTS, f, ensure_ascii=False, indent=1)
        return list(DEFAULT_ROOTS)
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        return [r for r in data if os.path.isdir(r.get("path", ""))]
    except Exception:
        return list(DEFAULT_ROOTS)


def classify(ext):
    ext = (ext or "").lower()
    if ext in IMG_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    return None


def _sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 256)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def thumb_path(uuid_):
    return os.path.join(db.THUMB_DIR, uuid_ + ".webp")


def fail_mark(uuid_):
    return os.path.join(db.THUMB_DIR, uuid_ + ".fail")


# ---------------------------------------------------------------- 缩略图
def make_thumb(src, uuid_):
    """图片缩略图。失败留 .fail 标记，避免每次请求重试。"""
    dst = thumb_path(uuid_)
    if os.path.exists(dst):
        return True
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            if getattr(im, "is_animated", False):
                im.seek(0)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im.thumbnail((THUMB_MAX, THUMB_MAX), Image.LANCZOS)
            im.save(dst, "WEBP", quality=THUMB_QUALITY, method=3)
        return True
    except Exception:
        try:
            open(fail_mark(uuid_), "w").close()
        except Exception:
            pass
        return False


def _find_ffmpeg():
    global FFMPEG
    if FFMPEG:
        return FFMPEG
    candidates = [
        os.path.expanduser(r"~\.local\share\ffmpeg\bin\ffmpeg.exe"),
        r"C:\Users\Administrator\.local\share\ffmpeg\bin\ffmpeg.exe",
        "ffmpeg",
    ]
    for c in candidates:
        if c == "ffmpeg" or os.path.isfile(c):
            FFMPEG = c
            return c
    return None


def _video_meta_ffmpeg(src):
    """ffmpeg 兜底：只取第一帧并落成 webp，返回 (w, h, 0)。"""
    exe = _find_ffmpeg()
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "-hide_banner", "-loglevel", "error", "-ss", "1",
             "-i", src, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
            capture_output=True, timeout=60)
        if not out.stdout:
            out = subprocess.run(
                [exe, "-hide_banner", "-loglevel", "error",
                 "-i", src, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                capture_output=True, timeout=60)
        if not out.stdout:
            return None
        import io
        im = Image.open(io.BytesIO(out.stdout)).convert("RGB")
        return im
    except Exception:
        return None


def _audio_duration(src):
    """音频时长：先 PyAV，再退回 ffmpeg 解析 Duration。"""
    try:
        import av
        with av.open(src) as c:
            if c.duration:
                return float(c.duration) / 1e6
            st = c.streams.audio[0]
            if st.duration and st.time_base:
                return float(st.duration * st.time_base)
    except Exception:
        pass
    exe = _find_ffmpeg()
    if exe:
        try:
            out = subprocess.run(
                [exe, "-hide_banner", "-i", src, "-f", "null", "-"],
                capture_output=True, timeout=40)
            txt = (out.stderr or b"").decode("utf-8", "ignore")
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", txt)
            if m:
                return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        except Exception:
            pass
    return 0.0


def analyze_video(src, uuid_):
    """抽帧存封面 + 返回 (w, h, duration)。两条路径互为兜底。"""
    dst = thumb_path(uuid_)
    w = h = 0
    duration = 0.0

    # 路径一：PyAV（能同时拿到分辨率、时长、帧）
    try:
        import av
        with av.open(src) as c:
            vs = c.streams.video[0]
            if vs.codec_context.width:
                w, h = vs.codec_context.width, vs.codec_context.height
            try:
                if vs.duration and vs.time_base:
                    duration = float(vs.duration * vs.time_base)
                elif c.duration:
                    duration = float(c.duration) / 1e6
            except Exception:
                duration = 0.0
            if not os.path.exists(dst):
                seek_us = int(max(1.0, duration * 0.1) * 1e6) if duration else 1000000
                try:
                    c.seek(seek_us, backward=True)
                except Exception:
                    pass
                frame = None
                for f in c.decode(video=0):
                    frame = f.to_image()
                    break
                if frame is None:
                    raise RuntimeError("no frame")
                if frame.mode not in ("RGB", "L"):
                    frame = frame.convert("RGB")
                frame.thumbnail((THUMB_MAX, THUMB_MAX), Image.LANCZOS)
                frame.save(dst, "WEBP", quality=THUMB_QUALITY, method=3)
        return w, h, duration
    except Exception:
        pass

    # 路径二：ffmpeg 子进程
    if not os.path.exists(dst):
        im = _video_meta_ffmpeg(src)
        if im is not None:
            try:
                if not w or not h:
                    w, h = im.size
                im.thumbnail((THUMB_MAX, THUMB_MAX), Image.LANCZOS)
                im.save(dst, "WEBP", quality=THUMB_QUALITY, method=3)
            except Exception:
                pass
    if not os.path.exists(dst):
        try:
            open(fail_mark(uuid_), "w").close()
        except Exception:
            pass
    return w, h, duration


# ---------------------------------------------------------------- 提示词配对
def _read_text(path, limit=PROMPT_MAX_CHARS):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return f.read(limit).strip()
    except Exception:
        return ""


def find_prompt_for(path):
    """在同目录里找与当前文件相关的提示词文本。找不到返回 ''。"""
    d = os.path.dirname(path)
    try:
        entries = os.listdir(d)
    except OSError:
        return ""
    stem = os.path.splitext(os.path.basename(path))[0]

    # 1) 同名文本：1.png 旁边有 1.txt
    for e in entries:
        if os.path.splitext(e)[0] == stem and os.path.splitext(e)[1].lower() in (".txt", ".md"):
            txt = _read_text(os.path.join(d, e))
            if txt:
                return txt

    # 2) 目录级提示词文件：提示词.txt / prompt.md / 提示词版本1.txt …
    cands = []
    for e in entries:
        low = e.lower()
        ext = os.path.splitext(e)[1].lower()
        if ext not in (".txt", ".md"):
            continue
        if any(k in low for k in PROMPT_KEYWORDS):
            p = os.path.join(d, e)
            try:
                cands.append((os.path.getsize(p), p))
            except OSError:
                continue
    if not cands:
        return ""
    # 优先「提示词.txt」这类最短命名的，其次取体积最大（通常信息最全）
    cands.sort(key=lambda x: (len(os.path.basename(x[1])), -x[0]))
    for _sz, p in cands[:3]:
        txt = _read_text(p)
        if txt:
            return txt
    return ""


# ---------------------------------------------------------------- 遍历
def _iter_media(root):
    root = os.path.abspath(root)
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, onerror=lambda e: None):
        dirnames[:] = [d for d in dirnames
                       if d.lower() not in SKIP_DIR_NAMES and not d.startswith(".")]
        for fn in filenames:
            ext = os.path.splitext(fn)[1].lower()
            kind = classify(ext)
            if kind:
                yield os.path.join(dirpath, fn), kind


def _ensure_uuid(path, size):
    if size and size <= SHA1_MAX_SIZE:
        try:
            return _sha1(path)
        except Exception:
            pass
    return "p" + hashlib.sha1(os.path.abspath(path).encode("utf-8")).hexdigest()


def scan(root, default_type="", default_project="", with_thumbs=True,
         progress_hook=None, default_kind="", pair_prompt=True):
    """扫描单个根目录，返回统计。已入库文件按 (size, mtime) 判重。"""
    root = os.path.abspath(root)
    stats = {"root": root, "seen": 0, "added": 0, "updated": 0,
             "skipped": 0, "failed": 0, "thumbs": 0, "prompts": 0,
             "by_kind": {}}
    errors = []
    t0 = time.time()
    conn = db.get_conn()
    existing = {}
    for row in conn.execute("SELECT id, path, size, mtime, uuid, prompt FROM items"):
        existing[row["path"]] = (row["id"], row["size"], row["mtime"],
                                 row["uuid"], row["prompt"] or "")

    for path, kind in _iter_media(root):
        if default_kind and kind != default_kind:
            continue
        stats["seen"] += 1
        try:
            st = os.stat(path)
            size, mtime = int(st.st_size), float(st.st_mtime)
        except OSError:
            stats["failed"] += 1
            continue

        hit = existing.get(path)
        if hit and hit[1] == size and abs(hit[2] - mtime) < 0.001:
            stats["skipped"] += 1
            if with_thumbs and hit[3] and kind in ("image", "video"):
                if kind == "image":
                    make_thumb(path, hit[3])
                else:
                    if not os.path.exists(thumb_path(hit[3])):
                        analyze_video(path, hit[3])
            if progress_hook and stats["seen"] % 50 == 0:
                progress_hook(stats)
            continue

        uid = hit[3] if hit and hit[3] else _ensure_uuid(path, size)
        w = h = 0
        duration = 0.0
        if kind == "image":
            try:
                with Image.open(path) as im:
                    w, h = im.size
            except Exception:
                w = h = 0
        elif kind == "video":
            if with_thumbs:
                w, h, duration = analyze_video(path, uid)
            else:
                try:
                    import av
                    with av.open(path) as c:
                        vs = c.streams.video[0]
                        w, h = vs.codec_context.width, vs.codec_context.height
                        duration = float(vs.duration * vs.time_base) if vs.duration else 0.0
                except Exception:
                    pass
        elif kind == "audio":
            duration = _audio_duration(path)

        fields = {
            "kind": kind, "uuid": uid, "size": size, "mtime": mtime,
            "width": w, "height": h, "duration": duration,
            "dir": os.path.dirname(path), "filename": os.path.basename(path),
            "ext": os.path.splitext(path)[1].lower().lstrip("."),
            "source": "扫描",
        }

        # 提示词配对：新建时写入；老记录仅在原值为空时补
        if pair_prompt and kind in ("image", "video"):
            old_prompt = (hit[4] if hit else "") or ""
            if not old_prompt:
                txt = find_prompt_for(path)
                if txt:
                    fields["prompt"] = txt
                    stats["prompts"] += 1

        if hit:
            stats["updated"] += 1
        else:
            stats["added"] += 1
            if default_type:
                fields["type"] = default_type
            if default_project:
                fields["project"] = default_project

        try:
            db.upsert_item(path, **fields)
        except Exception as e:
            stats["failed"] += 1
            if len(errors) < 30:
                errors.append({"path": path, "error": repr(e)})
            continue

        existing[path] = (0, size, mtime, uid, fields.get("prompt", hit[4] if hit else ""))
        stats["by_kind"][kind] = stats["by_kind"].get(kind, 0) + 1
        if with_thumbs and kind == "image" and make_thumb(path, uid):
            stats["thumbs"] += 1
        if with_thumbs and kind == "video" and os.path.exists(thumb_path(uid)):
            stats["thumbs"] += 1
        if progress_hook and stats["seen"] % 50 == 0:
            progress_hook(stats)

    stats["elapsed"] = round(time.time() - t0, 1)
    if errors:
        stats["errors"] = errors[:5]
        db.set_meta("scan_errors", errors)
    if progress_hook:
        progress_hook(stats)
    return stats


def scan_all(roots=None, with_thumbs=True):
    roots = roots or load_roots()
    total = {"roots": [], "added": 0, "updated": 0, "skipped": 0,
             "seen": 0, "failed": 0, "prompts": 0}
    for r in roots:
        p = r.get("path")
        if not p or not os.path.isdir(p):
            continue
        st = scan(p, r.get("type", ""), r.get("project", ""), with_thumbs,
                  default_kind=r.get("kind", ""),
                  pair_prompt=r.get("pair_prompt", True))
        total["roots"].append(st)
        for k in ("added", "updated", "skipped", "seen", "failed", "prompts"):
            total[k] += st.get(k, 0)
    db.set_meta("last_scan", {"at": db.now_str(), **total})
    return total


# ---------------------------------------------------------------- 链接导入
LINKS_DIR = os.path.join(db.BASE_DIR, "素材库", "链接")
LINKS_FILE = os.path.join(LINKS_DIR, "links.json")


def import_links(path=None):
    """把 links.json 里的网页收藏导入为 kind=link 的条目。

    文件格式（数组）：
      [{"url": "...", "title": "...", "type": "教程", "project": "",
        "tags": ["参考"], "note": ""}]
    """
    path = path or LINKS_FILE
    if not os.path.isfile(path):
        return {"added": 0, "updated": 0, "note": "links.json 不存在"}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        return {"error": repr(e)}
    if isinstance(data, dict):
        data = data.get("links", [])
    added = updated = 0
    for it in data:
        url = (it.get("url") or "").strip()
        if not url:
            continue
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        host = re.sub(r"^https?://", "", url).split("/")[0]
        # 有封面就把 uuid 绑到封面上，缩略图 /thumb 才找得到图；没封面才退回 url 指纹
        uid = "l" + hashlib.sha1(url.encode("utf-8")).hexdigest()
        cu = (it.get("cover_uuid") or "").strip()
        cf = (it.get("cover_file") or "").strip()
        if cu:
            if not os.path.exists(thumb_path(cu)) and cf and os.path.isfile(cf):
                try:
                    make_thumb(cf, cu)
                except Exception:
                    pass
            if os.path.exists(thumb_path(cu)):
                uid = cu
        fields = {
            "kind": "link",
            "uuid": uid,
            "filename": it.get("title") or host,
            "ext": "url",
            "dir": host,
            "source": "链接",
            "type": it.get("type", ""),
            "project": it.get("project", ""),
            "tags": it.get("tags", []),
            "note": it.get("note", ""),
            "account_name": it.get("account_name", ""),
            "account": it.get("account", ""),
            "password": it.get("password", ""),
        }
        _id, is_new = db.upsert_item(url, **fields)
        if is_new:
            added += 1
        else:
            updated += 1
    return {"added": added, "updated": updated, "total": len(data)}


# ---------------------------------------------------------------- skill 导入
SKILL_DIR = os.path.join(db.BASE_DIR, "素材库", "skill归档")


def _parse_frontmatter(text):
    """从 SKILL.md 的 YAML 头里取 name / description。

    支持单行值和块标量（description: | 后面缩进的多行），
    不做完整 YAML 解析——够用即可。
    """
    out = {}
    if not text.startswith("---"):
        return out
    end = text.find("\n---", 3)
    if end == -1:
        return out
    lines = text[3:end].splitlines()
    key = None
    buf = []

    def flush():
        nonlocal key, buf
        if key and buf:
            out[key] = " ".join(buf).strip()
        key, buf = None, []

    for line in lines:
        m = re.match(r"^(name|description)\s*:\s*(.*)$", line.strip(), re.I)
        if m:
            flush()
            k = m.group(1).lower()
            val = m.group(2).strip()
            if val in ("|", ">", "|-", ">-", "|+", ">+"):
                key = k
                buf = []
            else:
                out[k] = val.strip('"').strip("'")
        elif key and (line.startswith((" ", "\t")) and line.strip()):
            buf.append(line.strip())
    flush()
    return out


def import_skills(root=None):
    """把 skill归档 目录下的每个 SKILL.md 索引进库，kind=skill。"""
    root = root or SKILL_DIR
    if not os.path.isdir(root):
        return {"added": 0, "note": "skill归档 目录不存在"}
    added = updated = 0
    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
        if "SKILL.md" not in filenames:
            continue
        dirnames[:] = []          # 找到 skill 就不再深入
        md = os.path.join(dirpath, "SKILL.md")
        text = _read_text(md, 8000)
        head = _parse_frontmatter(text)
        name = head.get("name") or os.path.basename(dirpath)
        desc = head.get("description") or ""
        group = os.path.relpath(dirpath, root).split(os.sep)[0]
        fields = {
            "kind": "skill",
            "uuid": "s" + hashlib.sha1(os.path.abspath(md).encode("utf-8")).hexdigest(),
            "filename": name,
            "ext": "md",
            "dir": os.path.dirname(md),
            "source": "skill归档",
            "type": "skill",
            "project": group if group != os.path.basename(dirpath) else "skill",
            "note": desc[:1500],
        }
        # 已入库的 skill：重新导入只刷新文件信息，别把用户在抽屉里改过的用途/项目冲掉
        if db.get_item_by_path(md):
            fields.pop("type", None)
            fields.pop("project", None)
        _id, is_new = db.upsert_item(md, **fields)
        if is_new:
            added += 1
        else:
            updated += 1
    return {"added": added, "updated": updated}


# ---------------------------------------------------------------- 后台任务
def start_async(roots=None, with_thumbs=True, label="scan"):
    """后台启动扫描；已有扫描在跑则返回 False。"""
    if not _lock.acquire(blocking=False):
        return False

    def _run():
        state = {"running": True, "label": label, "started_at": db.now_str(),
                 "current": "", "stats": {"seen": 0, "added": 0, "updated": 0,
                                          "skipped": 0, "failed": 0, "prompts": 0}}
        db.set_meta("scan_state", state)
        try:
            rs = roots or load_roots()
            for r in rs:
                p = r.get("path")
                if not p or not os.path.isdir(p):
                    continue
                state["current"] = p
                db.set_meta("scan_state", state)

                def hook(st, _p=p):
                    state["current"] = _p
                    state["stats"] = {k: st.get(k, 0) for k in
                                      ("seen", "added", "updated", "skipped",
                                       "failed", "prompts")}
                    state["by_kind"] = st.get("by_kind", {})
                    db.set_meta("scan_state", state)

                st = scan(p, r.get("type", ""), r.get("project", ""), with_thumbs, hook,
                          r.get("kind", ""), r.get("pair_prompt", True))
                state.setdefault("roots", []).append(st)

            # 扫完文件顺手把链接和 skill 也导进来
            state["current"] = "链接 / skill 导入"
            db.set_meta("scan_state", state)
            state["links"] = import_links()
            state["skills"] = import_skills()

            state["running"] = False
            state["finished_at"] = db.now_str()
            state["total"] = {k: sum(x.get(k, 0) for x in state.get("roots", []))
                              for k in ("seen", "added", "updated", "skipped",
                                        "failed", "prompts")}
            db.set_meta("scan_state", state)
            db.set_meta("last_scan", {"at": db.now_str(), **state.get("total", {})})
        except Exception as e:  # noqa
            state["running"] = False
            state["error"] = repr(e)
            db.set_meta("scan_state", state)
        finally:
            _lock.release()

    threading.Thread(target=_run, daemon=True).start()
    return True


def scanning():
    st = db.get_meta("scan_state") or {}
    return bool(st.get("running"))


if __name__ == "__main__":
    import sys
    target = sys.argv[1] if len(sys.argv) > 1 else None
    if target == "links":
        print(json.dumps(import_links(), ensure_ascii=False, indent=1))
    elif target == "skills":
        print(json.dumps(import_skills(), ensure_ascii=False, indent=1))
    elif target:
        print(json.dumps(scan(target, with_thumbs=True), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(scan_all(), ensure_ascii=False, indent=1))
