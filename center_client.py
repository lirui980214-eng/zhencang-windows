r"""客户端侧：给授权中心发心跳、问有没有新版本。

设计原则（很重要，别改坏）
--------------------------
1. **断网绝不挡人用**：发不出去就安静地塞进本地队列，下次启动补发。
   任何异常都吞掉，绝不冒泡到界面上。
2. **只发指纹，不发卡密**：key_fp 是卡密字符串的 sha256 前 16 位，
   服务器拿它配对台账，但反推不出卡密。
3. **地址三级回退**：环境变量 GALLERY_CENTER > data_home\center_url.txt >
   license.CENTER_URL 常量。换服务器不用重新打包。
"""
import hashlib
import json
import os
import platform
import sys
import threading
import time
import urllib.request

HEARTBEAT_GAP = 6 * 3600      # 6 小时一次
FIRST_DELAY = 8               # 起来先喘口气，别跟启动抢带宽
QUEUE_MAX = 200


def _read_url_file(p: str) -> str:
    """从 txt 里读第一条有效地址；允许 # 注释行。"""
    try:
        if not os.path.exists(p):
            return ""
        with open(p, "r", encoding="utf-8-sig") as f:
            for line in f:
                s = line.strip()
                if s and not s.startswith("#"):
                    return s.rstrip("/")
    except Exception:
        pass
    return ""


def _center() -> str:
    """授权中心根地址，没有就返回空串（空 = 不联网）。"""
    env = (os.environ.get("GALLERY_CENTER") or "").strip()
    if env:
        return env.rstrip("/")
    try:
        import license as lic
        cands = []
        # exe 同级（发给别人的测试包里就放这一份，改地址不用重装）
        if getattr(sys, "frozen", False):
            cands.append(os.path.join(os.path.dirname(sys.executable), "center_url.txt"))
        cands.append(os.path.join(lic.home(), "center_url.txt"))
        for p in cands:
            u = _read_url_file(p)
            if u:
                return u
        return (getattr(lic, "CENTER_URL", "") or "").rstrip("/")
    except Exception:
        return ""


def _queue_path() -> str:
    import license as lic
    d = lic.home()
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "heartbeat_queue.jsonl")


def _payload(kind: str) -> dict:
    import license as lic
    import db
    s = lic.status()
    key = ""
    try:
        with open(lic.state_path(), "r", encoding="utf-8") as f:
            key = (json.load(f) or {}).get("key") or ""
    except Exception:
        key = ""
    fp = hashlib.sha256(key.encode()).hexdigest()[:16] if key else ""
    return {
        "machine": s.get("machine") or lic.machine_id(),
        "key_fp": fp,
        "activated": 1 if s.get("activated") else 0,
        "until": int(s.get("until") or 0),
        "trial_left": int(s.get("trial_left") or 0),
        "first_run": 0,
        "version": getattr(lic, "APP_VERSION", "0.0.0"),
        "items": int(db.count_items() or 0),
        "os": "%s %s" % (platform.system(), platform.release()),
        "kind": kind,
        "ts": int(time.time()),
    }


def _post(path: str, obj: dict, timeout: float = 8):
    base = _center()
    if not base:
        return None
    req = urllib.request.Request(
        base + path, data=json.dumps(obj).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "User-Agent": "VisualAssetLib/%s" % _ver()})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _ver() -> str:
    try:
        import license as lic
        return getattr(lic, "APP_VERSION", "0.0.0")
    except Exception:
        return "0.0.0"


def _enqueue(body: dict):
    try:
        p = _queue_path()
        lines = []
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        lines = lines[-(QUEUE_MAX - 1):]
        lines.append(json.dumps(body, ensure_ascii=False))
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass


def _flush():
    """把攒下的补发出去；发成功了才删。"""
    p = _queue_path()
    if not os.path.exists(p):
        return
    try:
        with open(p, "r", encoding="utf-8") as f:
            lines = [x for x in f.read().splitlines() if x.strip()]
    except Exception:
        return
    left = []
    for line in lines:
        try:
            body = json.loads(line)
            _post("/api/heartbeat", body, timeout=6)
        except Exception:
            left.append(line)
    try:
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(left) + ("\n" if left else ""))
    except Exception:
        pass


def report(kind: str = "heartbeat"):
    """发一次上报。失败入队，永远不抛。"""
    if not _center():
        return
    try:
        body = _payload(kind)
        _post("/api/" + kind, body)
    except Exception:
        try:
            _enqueue(_payload(kind))
        except Exception:
            pass


def check_update() -> dict:
    """问授权中心有没有新版本。拿不到就当作没有（不要让界面卡住）。"""
    ver = _ver()
    if not _center():
        return {"ok": False, "has_new": False, "current": ver, "reason": "未配置授权中心"}
    try:
        import urllib.parse
        q = urllib.parse.quote(ver)
        base = _center()
        req = urllib.request.Request("%s/api/update?ver=%s" % (base, q),
                                     headers={"User-Agent": "VisualAssetLib/%s" % ver})
        with urllib.request.urlopen(req, timeout=8) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        d["current"] = ver
        return d
    except Exception as e:
        return {"ok": False, "has_new": False, "current": ver,
                "reason": str(e)[:60]}


def _loop():
    time.sleep(FIRST_DELAY)
    while True:
        try:
            report("heartbeat")
        except Exception:
            pass
        time.sleep(HEARTBEAT_GAP)


_started = False


def _boot():
    """补发积压 + 立刻开始心跳。整段都在后台线程里跑。"""
    try:
        _flush()
    except Exception:
        pass
    _loop()


_started = False


def start():
    """启动心跳线程（进程内只启一次）。没配授权中心就直接不启。

    注意：这里绝不能同步发请求。app.py 是在模块导入期调 start() 的，
    跨境链路一抖，TLS 握手就能卡好几秒，整个启动会跟着停在那里。
    """
    global _started
    if _started or not _center():
        return False
    _started = True
    threading.Thread(target=_boot, daemon=True, name="center-boot").start()
    return True
