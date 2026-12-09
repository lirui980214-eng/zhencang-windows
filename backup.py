"""视觉参考图鉴 · 备份

备份什么：
  1. gallery.db        —— 元数据主库（用 SQLite 官方 backup API，保证一致性）
  2. data/index.json   —— 给 AI 读的全量索引
  3. 代码与配置         —— app.py / db.py / scanner.py / cli.py / web/* / scan_roots.json
  4. manifest.json     —— 本次备份的清单，含每条素材的原始路径，用于校验原文件是否还在

不备份什么：原图、视频、音乐等素材本体（体积大，属于另一条线的手动备份）。

用法：
  python backup.py                 # 备份一次，保留最近 10 份
  python backup.py --keep 20       # 自定义保留份数
  python backup.py --to D:\\bak    # 换备份目标
  python backup.py --list          # 看已有备份
"""
import argparse
import json
import os
import shutil
import sqlite3
import zipfile
from datetime import datetime

import db

BASE = db.BASE_DIR
BACKUP_ROOT = os.path.join(BASE, "备份")
# 备份进 zip 的代码与配置：缺哪个就跳过哪个（不因为一个文件没在就整包失败）
CODE_FILES = [
    "app.py", "db.py", "scanner.py", "cli.py", "backup.py", "loader.py",
    "auth.py", "license.py", "center_auth.py", "center_client.py", "ds_gateway.py",
    "anime_web.py", "anime_yh.py", "anime_mpv.py", "anime_bar.py",
    "VisualAssetLib.spec", "requirements.txt",
    "scan_roots.json", "启动资产库.bat", "README.md",
]


def snapshot_db(dst_path):
    """用 SQLite backup API 拷一份一致的库（避开 WAL 半写状态）。"""
    src = sqlite3.connect(db.DB_PATH)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def build_manifest(conn_items):
    """把索引导成便于人工/程序核对的清单。"""
    missing = 0
    items = []
    for it in conn_items:
        p = it.get("path", "")
        is_url = (it.get("kind") == "link") or p.lower().startswith(("http://", "https://", "file://"))
        if is_url:
            # 链接条目存的是网址，不是本地文件，不算缺失
            alive = True
        else:
            alive = os.path.isfile(p)
            if not alive:
                missing += 1
        items.append({
            "id": it["id"],
            "kind": it.get("kind", "image"),
            "path": p,
            "size": it.get("size", 0),
            "exists": alive,
            "is_url": is_url,
            "type": it.get("type", ""),
            "project": it.get("project", ""),
        })
    return {
        "generated_at": db.now_str(),
        "count": len(items),
        "missing": missing,
        "items": items,
    }


def run(target=None, keep=10, quiet=False):
    target = target or BACKUP_ROOT
    os.makedirs(target, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    work = os.path.join(target, "_tmp_" + stamp)
    os.makedirs(work, exist_ok=True)

    # 1) 库
    db_file = os.path.join(work, "gallery.db")
    snapshot_db(db_file)

    # 2) 索引（重新导出，保证与库同步）
    index_path, count = db.export_index(os.path.join(work, "index.json"))

    # 3) 代码与配置
    code_dir = os.path.join(work, "code")
    os.makedirs(code_dir, exist_ok=True)
    for fn in CODE_FILES:
        src = os.path.join(BASE, fn)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(code_dir, fn))
    web_src = os.path.join(BASE, "web")
    if os.path.isdir(web_src):
        shutil.copytree(web_src, os.path.join(code_dir, "web"), dirs_exist_ok=True)

    # 4) 清单
    rows = db.query_items(limit=10**9)
    manifest = build_manifest(rows)
    with open(os.path.join(work, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    # 5) 打包
    zip_path = os.path.join(target, f"gallery-{stamp}.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for dirpath, _dirnames, filenames in os.walk(work):
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, work)
                z.write(full, rel)
    shutil.rmtree(work, ignore_errors=True)

    size = os.path.getsize(zip_path)

    # 6) 清理旧备份，只留最近 keep 份
    removed = []
    if keep and keep > 0:
        olds = sorted(
            (os.path.join(target, f) for f in os.listdir(target)
             if f.startswith("gallery-") and f.endswith(".zip")),
            key=lambda p: os.path.getmtime(p), reverse=True)
        for p in olds[keep:]:
            try:
                size_old = os.path.getsize(p)
                os.remove(p)
                removed.append({"file": os.path.basename(p), "mb": round(size_old / 1048576, 2)})
            except OSError:
                pass

    info = {
        "ok": True,
        "zip": zip_path,
        "mb": round(size / 1048576, 2),
        "items": count,
        "missing_files": manifest["missing"],
        "removed_old": removed,
        "at": db.now_str(),
    }
    db.set_meta("last_backup", info)
    if not quiet:
        print(json.dumps(info, ensure_ascii=False, indent=1))
    return info


def cleanup_thumbs():
    """清掉库里已无记录引用的缩略图缓存。"""
    conn = db.get_conn()
    uuids = {r["uuid"] for r in conn.execute(
        "SELECT DISTINCT uuid FROM items WHERE uuid != ''")}
    removed = 0
    kept_mb = 0
    for fn in os.listdir(db.THUMB_DIR):
        base = fn.rsplit(".", 1)[0]
        if base not in uuids:
            try:
                p = os.path.join(db.THUMB_DIR, fn)
                kept_mb += os.path.getsize(p)
                os.remove(p)
                removed += 1
            except OSError:
                pass
    print(json.dumps({"removed_thumbs": removed,
                      "freed_mb": round(kept_mb / 1048576, 2)}, ensure_ascii=False))
    return removed


def list_backups(target=None):
    target = target or BACKUP_ROOT
    if not os.path.isdir(target):
        print("没有备份目录")
        return []
    out = []
    for fn in sorted(os.listdir(target), reverse=True):
        if fn.startswith("gallery-") and fn.endswith(".zip"):
            p = os.path.join(target, fn)
            out.append({"file": fn, "mb": round(os.path.getsize(p) / 1048576, 2),
                        "at": datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d %H:%M")})
    for o in out:
        print(f"{o['file']}  {o['mb']} MB  {o['at']}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--to", default=None, help="备份目标目录")
    ap.add_argument("--keep", type=int, default=10, help="保留最近几份，0 表示不清理")
    ap.add_argument("--list", action="store_true", help="列出已有备份")
    ap.add_argument("--clean-thumbs", action="store_true", help="清理无引用缩略图")
    args = ap.parse_args()

    if args.list:
        list_backups(args.to)
        return
    if args.clean_thumbs:
        cleanup_thumbs()
        return
    run(args.to, args.keep)


if __name__ == "__main__":
    main()
