"""腾空间接口：/api/disk/*

扫描只读；删除走 /clean，只认后端自己保存的候选清单，前端只递 id。

除扫描/清理外，这里还管三件事：
  drives   多盘容量与每盘阈值（阈值落盘在 disk_config.json）
  config   提醒频率、提醒冷却、清理方式、白名单、开机自启
  checks   守护的检查记录（保留 7 天）
"""

import json
import os
import sys
import subprocess
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request

from disk import config as dcfg
import pulse
from disk import boundary, gate, tier
from disk.scan import scan

RULES_FILE = Path(__file__).with_name("disk") / "rules_win.json"

_ST = {
    "running": False, "pct": 0, "msg": "", "started": 0, "finished": 0,
    "items": [], "counts": {}, "reclaim": 0, "limited": [], "error": "",
    "freeBytes": 0, "totalBytes": 0, "thresholdGB": 15, "drive": "",
    "cleaning": False, "cleanPct": 0, "cleanMsg": "", "result": None, "cleanError": "",
    "ruleReport": [],
}
_LK = threading.Lock()
_STOP = threading.Event()


def load_rules():
    with open(RULES_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def _snapshot(include_items=True):
    with _LK:
        d = dict(_ST)
        d["items"] = list(_ST["items"]) if include_items else []
    return d


def _run(rules, extra_protect, drive=None):
    def progress(msg, pct):
        with _LK:
            _ST["msg"] = msg
            if pct is not None:
                _ST["pct"] = max(_ST["pct"], int(pct))

    try:
        result = scan(rules, progress=progress, cancelled=_STOP.is_set,
                      extra_protect=extra_protect, drive=drive)
        stat = tier.decide_all(result["items"], rules, extra_protect)
        with _LK:
            _ST.update({
                "items": result["items"], "counts": stat["counts"], "reclaim": stat["reclaim"],
                "limited": result.get("limited") or [], "freeBytes": result["freeBytes"],
                "totalBytes": result["totalBytes"], "thresholdGB": result["thresholdGB"],
                "drive": result.get("drive") or "",
                "pct": 100, "msg": "扫描完成", "error": "", "finished": time.time(),
                "ruleReport": result.get("ruleReport") or [],
            })
        dcfg.add_scan({
            "count": len(result["items"]),
            "primary": stat["counts"].get("primary", 0),
            "optional": stat["counts"].get("optional", 0),
            "keep": stat["counts"].get("keep", 0),
            "reclaim": stat["reclaim"],
            "freeBytes": result["freeBytes"],
            "limited": len(result.get("limited") or []),
            "freed": 0,
        })
    except Exception as e:
        with _LK:
            _ST.update({"error": str(e)[:300], "msg": "扫描失败", "finished": time.time()})
    finally:
        with _LK:
            _ST["running"] = False
        _STOP.clear()


def _run_clean(ids, rules, extra_protect):
    def progress(done, total, name):
        with _LK:
            _ST["cleanPct"] = int(done / total * 100) if total else 100
            _ST["cleanMsg"] = ("正在删除：" + name) if name else "正在删除…"

    with _LK:
        items = list(_ST["items"])

    try:
        res = gate.execute(items, ids, progress=progress)
    except Exception as e:
        with _LK:
            _ST.update({"cleaning": False, "cleanMsg": "删除出错", "cleanError": str(e)[:200]})
        return

    handled = {r["id"] for r in res["rows"] if r["status"] in ("done", "gone")}
    with _LK:
        rest = []
        for it in _ST["items"]:
            if it["id"] in handled:
                continue
            for r in res["rows"]:
                if r["id"] == it["id"] and r["status"] == "partial":
                    it["sizeBytes"] = gate.size_of(it["path"])       # 清了一半的，按剩下的算
            rest.append(it)
        stat = tier.decide_all(rest, rules, extra_protect)
        free, total = _disk_usage(_ST.get("drive"))
        _ST.update({"items": rest, "counts": stat["counts"], "reclaim": stat["reclaim"],
                    "result": res, "cleaning": False, "cleanPct": 100,
                    "cleanMsg": "删除完成", "cleanError": "",
                    "freeBytes": free, "totalBytes": total,
                    "finished": time.time()})
    dcfg.bump_freed(res.get("freed") or 0)
    ok = sum(1 for r in res["rows"] if r["status"] == "done")
    skip = len(res["rows"]) - ok
    dcfg.add_event("clean", "永久删除 %d 项%s" % (ok, ("，跳过 %d 项" % skip) if skip else ""),
                   res.get("freed") or 0)


# ---------------------------------------------------------------- 路由

def build_router(check_auth, lib_root_fn, data_dir_fn):
    router = APIRouter(prefix="/api/disk", tags=["disk"])
    dcfg.init(data_dir_fn())
    dcfg.start_guard()

    def _extra_protect():
        out = []
        for fn in (lib_root_fn, data_dir_fn):
            try:
                v = fn()
                if v:
                    out.append(str(v))
            except Exception:
                pass
        out.append(str(Path(sys.executable).parent))     # 帧藏自己的程序目录
        for w in (dcfg.cfg().get("whitelist") or []):     # 用户加的白名单
            if w:
                out.append(w)
        return out

    def _public_config():
        c = dcfg.cfg()
        rules = load_rules()
        return {
            "ok": True,
            "intervalMin": c.get("intervalMin", 30),
            "cooldownHours": c.get("cooldownHours", 6),
            "guardOn": bool(c.get("guardOn")),
            "whitelist": c.get("whitelist") or [],
            "alert": c.get("alert"),
            "nextCheckAt": dcfg.next_check_at(),
            "lastCheckAt": c.get("lastCheckAt") or 0,
            "lastScanAt": c.get("lastScanAt") or 0,
            "totalFreed": c.get("totalFreed") or 0,
            "rules": len(rules.get("rules", [])),
            "protected": len(rules.get("protected", [])),
            "version": rules.get("version", ""),
            "drives": dcfg.drives_view(),
        }

    @router.get("/info")
    def api_info(request: Request):
        check_auth(request)
        rules = load_rules()
        free, total = _disk_usage()
        return {"ok": True, "freeBytes": free, "totalBytes": total,
                "thresholdGB": rules.get("thresholdGB", 15),
                "rules": len(rules.get("rules", [])),
                "protected": len(rules.get("protected", [])),
                "version": rules.get("version", ""),
                "drives": dcfg.drives_view()}

    @router.get("/drives")
    def api_drives(request: Request):
        check_auth(request)
        return {"ok": True, "drives": dcfg.drives_view()}

    @router.get("/config")
    def api_config(request: Request):
        check_auth(request)
        return _public_config()

    @router.post("/config")
    def api_config_set(request: Request, payload: dict = Body(...)):
        check_auth(request)
        dcfg.update(payload or {})
        if "guardOn" in (payload or {}):
            dcfg.start_guard()
        return _public_config()

    @router.post("/guard")
    def api_guard(request: Request, payload: dict = Body(...)):
        check_auth(request)
        on = bool((payload or {}).get("on", True))
        dcfg.update({"guardOn": on})
        if on:
            dcfg.start_guard()
        return _public_config()

    @router.get("/alert")
    def api_alert(request: Request):
        """取走一条提醒。前端点掉之后再清，避免同一条反复弹。"""
        check_auth(request)
        c = dcfg.cfg()
        return {"ok": True, "alert": c.get("alert")}

    @router.post("/alert/ack")
    def api_alert_ack(request: Request):
        check_auth(request)
        dcfg.update({"clearAlert": True})
        return {"ok": True}

    @router.post("/scan")
    def api_scan(request: Request, payload: dict = Body(default=None)):
        check_auth(request)
        drive = ""
        if isinstance(payload, dict):
            drive = str(payload.get("drive") or "")[:1].upper()
        with _LK:
            if _ST["running"]:
                raise HTTPException(429, "正在扫描，请先等这一轮结束")
            _ST.update({"running": True, "pct": 0, "msg": "准备扫描…", "started": time.time(),
                        "finished": 0, "items": [], "counts": {}, "reclaim": 0,
                        "limited": [], "error": "", "result": None, "cleanPct": 0,
                        "cleanMsg": "", "drive": drive})
        _STOP.clear()
        rules = load_rules()
        extra = _extra_protect()
        threading.Thread(target=_run, args=(rules, extra, drive or None), daemon=True).start()
        return {"ok": True}

    @router.get("/status")
    def api_status(request: Request):
        check_auth(request)
        return {"ok": True, **_snapshot()}

    @router.post("/cancel")
    def api_cancel(request: Request):
        check_auth(request)
        _STOP.set()
        with _LK:
            _ST["msg"] = "正在停止…"
        return {"ok": True}

    @router.post("/clean")
    def api_clean(request: Request, payload: dict = Body(...)):
        """删。只认本次候选的 id，路径一律以后端保存的清单为准。

        权限边界：删除只认「用户勾选 + confirm=yes」，引擎给的建议不算确认。
        """
        check_auth(request)
        ids = payload.get("ids")
        if not boundary.user_confirmed(payload.get("confirm"), ids):
            raise HTTPException(400, "没有勾选任何项，或缺少确认标记，未执行")
        ids = [str(i)[:32] for i in ids][:2000]
        with _LK:
            if _ST["running"]:
                raise HTTPException(429, "正在扫描，等这一轮结束再清理")
            if _ST["cleaning"]:
                raise HTTPException(429, "正在清理，别重复点")
            if not _ST["items"]:
                raise HTTPException(400, "还没有候选清单，先扫描")
            _ST.update({"cleaning": True, "cleanPct": 0, "cleanMsg": "准备删除…",
                        "result": None, "cleanError": ""})
        rules = load_rules()
        extra = _extra_protect()
        threading.Thread(target=_run_clean, args=(ids, rules, extra), daemon=True).start()
        return {"ok": True, "count": len(ids)}

    @router.get("/trash")
    def api_trash(request: Request):
        """回收站里现有多少项、占多大。只读。"""
        check_auth(request)
        info = gate.trash_info()
        return {"ok": True, "items": info["items"], "bytes": info["bytes"],
                "known": info["ok"]}

    @router.post("/empty-trash")
    def api_empty_trash(request: Request, payload: dict = Body(...)):
        """清空回收站。永久删除，必须带 confirm。"""
        check_auth(request)
        if str(payload.get("confirm") or "") != "yes":
            raise HTTPException(400, "缺少确认标记，未执行")
        with _LK:
            if _ST["running"] or _ST["cleaning"]:
                raise HTTPException(429, "正在扫描或清理，等这一轮结束再清空回收站")
        ok, msg, blocked = gate.empty_trash(via_shell=str(payload.get("via") or "") == "shell")
        return {"ok": ok, "msg": msg, "blocked": blocked,
                "shell": ok and str(payload.get("via") or "") == "shell"}

    @router.get("/reveal")
    def api_reveal(request: Request, path: str = ""):
        """在资源管理器里定位。只认本次候选清单里的路径，不看别处。"""
        check_auth(request)
        hit = next((x for x in _snapshot()["items"]
                    if os.path.normcase(x["path"]) == os.path.normcase(path)), None)
        if not hit or not os.path.exists(hit["path"]):
            raise HTTPException(404, "不在本次候选里")
        return reveal(hit["path"])

    @router.post("/ai-judge")
    @router.post("/ai-judge")
    def api_ai_judge(request: Request, payload: dict = Body(default=None)):
        """让已连接的 AI 引擎看一遍候选（默认全部，带 id 时只看这一项），给出档位和理由。

        AI 只拿到清单（路径、体积、多久没用过），给回的只是建议：
        不改候选的规则档位，不算用户确认，删除仍然只认 /clean 里的勾选与确认。
        """
        check_auth(request)
        with _LK:
            running = bool(_ST["running"] or _ST["cleaning"])
            items = list(_ST["items"])
        if running:
            raise HTTPException(429, "正在扫描或清理，等这一轮结束再让 AI 判断")
        if not items:
            raise HTTPException(400, "还没有候选清单，先扫描")
        only = str((payload or {}).get("id") or "")     # 前端点开哪一项，就只让 AI 看这一项
        if only:
            items = [it for it in items if str(it.get("id")) == only]
            if not items:
                raise HTTPException(400, "这一项不在候选清单里")
        res = pulse.judge(items)
        if not res.get("ok"):
            raise HTTPException(502, res.get("error") or "AI 没有给出判断")
        return {"ok": True, "engine": res["engine"], "model": res.get("model", ""),
                "summary": res.get("summary", ""), "items": res["items"], "count": res.get("count", 0)}

    return router


def reveal(path):
    """在资源管理器里选中这个文件或文件夹。"""
    try:
        subprocess.Popen(["explorer.exe", "/select,", os.path.normpath(path)])
    except OSError as e:
        raise HTTPException(500, "没能打开资源管理器：%s" % str(e)[:80])
    return {"ok": True}


def _disk_usage(drive=None):
    import shutil
    letter = (drive or os.environ.get("SystemDrive", "C:"))[:1].upper()
    try:
        u = shutil.disk_usage(letter + ":\\")
        return u.free, u.total
    except OSError:
        return 0, 0
