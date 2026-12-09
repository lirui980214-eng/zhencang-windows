"""视觉参考图鉴 · 命令行入口（供 AI / 脚本调取）

示例：
  python cli.py stats
  python cli.py list --type 角色 --project 丙字七号楼 --limit 20
  python cli.py list --q 血渍 --prompt --short
  python cli.py get 12
  python cli.py add --path "E:\\素材\\a.png" --type 场景 --tags 冷光,夜景 --prompt "…"
  python cli.py set 12 --tags 冷光,特写 --prompt "…"
  python cli.py scan --root "E:\\素材" --type 参考 --project 素材库
  python cli.py export
  python cli.py unlink 12

所有命令输出 UTF-8 JSON，方便直接解析。
"""
import argparse
import json
import os
import sys

import db
import scanner

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def out(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=1))


def brief(it):
    p = (it.get("prompt") or "").replace("\n", " ")
    return {
        "id": it["id"],
        "kind": it.get("kind") or "image",
        "filename": it["filename"],
        "type": it["type"],
        "project": it["project"],
        "subject": it["subject"],
        "tags": it["tags"],
        "duration": round(float(it.get("duration") or 0), 1),
        "path": it["path"],
        "prompt": p[:120] + ("…" if len(p) > 120 else ""),
        "favorite": it["favorite"],
    }


def cmd_stats(a):
    f = db.facets()
    f["last_scan"] = db.get_meta("last_scan")
    f["db_path"] = db.DB_PATH
    out(f)


def cmd_list(a):
    items = db.query_items(
        q=a.q or "", kind=a.kind or "", type=a.type or "", project=a.project or "",
        tag=a.tag or "", subject=a.subject or "",
        fav=True if a.fav else None,
        has_prompt=True if a.prompt else None,
        sort=a.sort, limit=a.limit, offset=a.offset)
    data = [brief(i) if a.short else i for i in items]
    if a.count_only:
        out({"count": len(data)})
    else:
        out({"count": len(data), "items": data})


def cmd_get(a):
    it = db.get_item(a.id)
    if not it:
        out({"error": "not found", "id": a.id})
        sys.exit(2)
    it["path_exists"] = os.path.exists(it["path"])
    out(it)


def cmd_add(a):
    if not os.path.isfile(a.path):
        out({"error": "file not found", "path": a.path})
        sys.exit(2)
    st = os.stat(a.path)
    ext = os.path.splitext(a.path)[1].lower()
    kind = a.kind or scanner.classify(ext)
    if not kind:
        out({"error": "不支持的文件类型", "path": a.path, "ext": ext})
        sys.exit(2)
    uid = scanner._ensure_uuid(a.path, st.st_size)
    w = h = 0
    duration = 0.0
    thumb = False
    if kind == "image":
        try:
            from PIL import Image
            with Image.open(a.path) as im:
                w, h = im.size
        except Exception:
            pass
        thumb = scanner.make_thumb(a.path, uid)
    elif kind == "video":
        w, h, duration = scanner.analyze_video(a.path, uid)
        thumb = os.path.exists(scanner.thumb_path(uid))
    elif kind == "audio":
        duration = scanner._audio_duration(a.path)
    prompt = a.prompt or (scanner.find_prompt_for(a.path)
                          if kind in ("image", "video") else "")
    item_id, is_new = db.upsert_item(
        a.path, kind=kind, uuid=uid, size=st.st_size, mtime=st.st_mtime,
        width=w, height=h, duration=duration,
        ext=ext.lstrip("."),
        type=a.type or "", project=a.project or "", subject=a.subject or "",
        tags=a.tags or "", prompt=prompt, negative=a.negative or "",
        model=a.model or "", params=a.params or "", note=a.note or "",
        source=a.source or "登记")
    out({"id": item_id, "is_new": is_new, "kind": kind,
         "thumb": thumb, "prompt_pair": bool(prompt), "path": a.path})


def cmd_set(a):
    fields = {}
    for k in ("type", "project", "subject", "tags", "prompt", "negative",
              "model", "params", "note"):
        v = getattr(a, k, None)
        if v is not None:
            fields[k] = v
    if a.favorite is not None:
        fields["favorite"] = a.favorite
    if not fields:
        out({"error": "没有要修改的字段"})
        sys.exit(2)
    if not db.get_item(a.id):
        out({"error": "not found", "id": a.id})
        sys.exit(2)
    db.update_item(a.id, **fields)
    out(brief(db.get_item(a.id)))


def cmd_scan(a):
    if a.root:
        st = scanner.scan(a.root, a.type or "", a.project or "",
                          with_thumbs=not a.no_thumb,
                          default_kind=a.kind or "")
        db.set_meta("last_scan", {"at": db.now_str(), **st})
        out(st)
    else:
        res = scanner.scan_all(with_thumbs=not a.no_thumb)
        res["links"] = scanner.import_links()
        res["skills"] = scanner.import_skills()
        out(res)


def cmd_link(a):
    if a.url:
        import re
        url = a.url.strip()
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        links = json.load(open(scanner.LINKS_FILE, encoding="utf-8")) \
            if os.path.isfile(scanner.LINKS_FILE) else []
        if isinstance(links, dict):
            links = links.get("links", [])
        links = [x for x in links if (x.get("url") or "").rstrip("/") != url.rstrip("/")]
        links.append({"url": url, "title": a.title or "", "type": a.type or "",
                      "project": a.project or "",
                      "tags": [t for t in (a.tags or "").replace("，", ",").split(",") if t.strip()],
                      "note": a.note or ""})
        os.makedirs(os.path.dirname(scanner.LINKS_FILE), exist_ok=True)
        with open(scanner.LINKS_FILE, "w", encoding="utf-8") as f:
            json.dump(links, f, ensure_ascii=False, indent=1)
        out({"ok": True, "saved": url, **scanner.import_links()})
    else:
        out({"links": scanner.import_links(), "file": scanner.LINKS_FILE})


def cmd_skill(a):
    out(scanner.import_skills())


def cmd_backup(a):
    import backup
    out(backup.run(a.to, a.keep))


def cmd_export(a):
    path, n = db.export_index(a.out)
    out({"path": path, "count": n})


def cmd_unlink(a):
    ok = db.delete_item(a.id)
    out({"unlinked": ok, "id": a.id, "note": "原文件未删除"})


def cmd_prune(a):
    if not a.yes:
        out({"error": "需要 --yes 确认（只在索引里移除，磁盘文件不动）"})
        sys.exit(2)
    n = db.delete_items(project=a.project or None, type=a.type or None,
                        dir_prefix=a.dir_prefix or None, path_like=a.path_like or None)
    out({"removed": n, "note": "原文件未删除"})


def build():
    p = argparse.ArgumentParser(prog="gallery", description="视觉参考图鉴 CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("stats", help="库统计")
    s.set_defaults(func=cmd_stats)

    s = sub.add_parser("list", help="按条件检索")
    s.add_argument("--q", default="")
    s.add_argument("--kind", default="", choices=["", "image", "video", "audio", "link", "skill"],
                   help="条目类型：image/video/audio/link/skill")
    s.add_argument("--type", default="")
    s.add_argument("--project", default="")
    s.add_argument("--tag", default="")
    s.add_argument("--subject", default="")
    s.add_argument("--fav", action="store_true")
    s.add_argument("--prompt", action="store_true", help="只看含提示词的")
    s.add_argument("--sort", default="new", choices=["new", "old", "name", "fav"])
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--short", action="store_true", help="精简输出")
    s.add_argument("--count-only", action="store_true")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("get", help="按 id 取单条完整元数据")
    s.add_argument("id", type=int)
    s.set_defaults(func=cmd_get)

    s = sub.add_parser("add", help="登记一个已存在的文件（不复制），图片/视频/音频均可")
    s.add_argument("--path", required=True)
    s.add_argument("--kind", default="", choices=["", "image", "video", "audio", "link", "skill"])
    s.add_argument("--type", default="")
    s.add_argument("--project", default="")
    s.add_argument("--subject", default="")
    s.add_argument("--tags", default="")
    s.add_argument("--prompt", default="")
    s.add_argument("--negative", default="")
    s.add_argument("--model", default="")
    s.add_argument("--params", default="")
    s.add_argument("--note", default="")
    s.add_argument("--source", default="")
    s.set_defaults(func=cmd_add)

    s = sub.add_parser("set", help="修改某条元数据")
    s.add_argument("id", type=int)
    for f in ("type", "project", "subject", "tags", "prompt", "negative",
              "model", "params", "note"):
        s.add_argument("--" + f, default=None)
    s.add_argument("--favorite", type=int, default=None)
    s.set_defaults(func=cmd_set)

    s = sub.add_parser("scan", help="扫描目录入库")
    s.add_argument("--root", default=None, help="不填则扫 scan_roots.json")
    s.add_argument("--kind", default="",
                   choices=["", "image", "video", "audio", "link", "skill"],
                   help="只收某一类文件")
    s.add_argument("--type", default="")
    s.add_argument("--project", default="")
    s.add_argument("--no-thumb", action="store_true")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("export", help="导出 index.json")
    s.add_argument("--out", default=None)
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("link", help="加/看网址收藏")
    s.add_argument("--url", default=None, help="填了就新增，不填则只打印现有链接")
    s.add_argument("--title", default="")
    s.add_argument("--type", default="")
    s.add_argument("--project", default="")
    s.add_argument("--tags", default="")
    s.add_argument("--note", default="")
    s.set_defaults(func=cmd_link)

    s = sub.add_parser("skill", help="把 skill归档 目录里的 SKILL.md 索引进库")
    s.set_defaults(func=cmd_skill)

    s = sub.add_parser("backup", help="备份索引、库与代码")
    s.add_argument("--to", default=None)
    s.add_argument("--keep", type=int, default=10)
    s.set_defaults(func=cmd_backup)

    s = sub.add_parser("unlink", help="只移除索引，不删原图")
    s.add_argument("id", type=int)
    s.set_defaults(func=cmd_unlink)

    s = sub.add_parser("prune", help="按条件批量移除索引（不删原图）")
    s.add_argument("--project", default=None)
    s.add_argument("--type", default=None)
    s.add_argument("--dir-prefix", default=None)
    s.add_argument("--path-like", default=None)
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_prune)

    return p


if __name__ == "__main__":
    args = build().parse_args()
    args.func(args)
