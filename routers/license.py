"""帧藏路由 · 授权 / 更新

从 app.py 拆出，装饰器由 @app.* 改为 @router.*；本板块专用工具与常量就近放在本文件。
"""
from fastapi import APIRouter

from zc_core import *  # noqa: F401,F403

router = APIRouter()


class _KeyIn(BaseModel):
    key: str = ""


@router.get("/license")
def page_license():
    return FileResponse(os.path.join(db.WEB_DIR, "license.html"))


@router.get("/api/license/status")
def api_license_status():
    return {"ok": True, "status": licensemod.status(), "client": CLIENT_MODE,
            "version": licensemod.APP_VERSION}


@router.get("/api/update/check")
def api_update_check(request: Request):
    """客户端问：授权中心有没有比我新的版本。断网/没配中心都返回 has_new=False。"""
    check_auth(request)
    return center_client.check_update()


@router.post("/api/update/report")
def api_update_report(request: Request):
    """让前端/更新器手动触发一次上报（比如激活成功后立刻报一次）。"""
    check_auth(request)
    try:
        center_client.report("register")
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)[:80]}


# ---------------------------------------------------------------- 静默更新
# 下载放后台线程里跑，前端只轮询进度，用户该干嘛干嘛；下完再问要不要装。
_UPD = {"status": "idle", "got": 0, "total": 0, "pct": 0, "path": "",
        "version": "", "msg": ""}
_UPD_LOCK = threading.Lock()


def _upd_set(**kw):
    with _UPD_LOCK:
        _UPD.update(kw)


def _upd_download(url: str, ver: str, dst: str):
    part = dst + ".part"
    try:
        _upd_set(status="downloading", got=0, total=0, pct=0, msg="", version=ver, path="")
        req = urllib.request.Request(url, headers={
            "User-Agent": "VisualAssetLib/%s" % licensemod.APP_VERSION})
        with urllib.request.urlopen(req, timeout=600) as r, open(part, "wb") as f:
            total = 0
            cl = r.headers.get("Content-Length")
            if cl and str(cl).isdigit():
                total = int(cl)
            _upd_set(total=total)
            got = 0
            while True:
                chunk = r.read(512 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                pct = (got * 100.0 / total) if total else 0
                _upd_set(got=got, pct=min(99.0, pct))
        size = os.path.getsize(part)
        if size < 20 * 1024 * 1024:
            os.remove(part)
            _upd_set(status="error", msg="下载到的包不完整（%d 字节）" % size)
            return
        os.replace(part, dst)
        _upd_set(status="ready", got=size, total=size, pct=100, path=dst,
                 version=ver, msg="下载完成")
    except Exception as e:
        try:
            if os.path.exists(part):
                os.remove(part)
        except Exception:
            pass
        _upd_set(status="error", msg=str(e)[:140])


@router.post("/api/update/download")
def api_update_download(request: Request):
    """后台线程下载新版本安装包，立刻返回；前端轮询 /api/update/progress。"""
    check_auth(request)
    with _UPD_LOCK:
        if _UPD["status"] == "downloading":
            return {"ok": True, "version": _UPD["version"], "already": True}
    d = center_client.check_update()
    if not d.get("has_new"):
        return {"ok": False, "msg": "已经是最新版本"}
    url = (d.get("url") or "").strip()
    if not url:
        return {"ok": False, "msg": "中心没给下载地址"}
    if not url.lower().startswith("http"):
        base = center_client._center()
        url = (base or "") + ("/" + url.lstrip("/"))
    if not url.lower().startswith("http"):
        return {"ok": False, "msg": "下载地址不完整"}
    ver = d.get("latest") or "new"
    upd = os.path.join(licensemod.home(), "update")
    os.makedirs(upd, exist_ok=True)
    dst = os.path.join(upd, "帧藏_Setup_%s.exe" % ver)
    threading.Thread(target=_upd_download, args=(url, ver, dst), daemon=True).start()
    time.sleep(0.2)
    return {"ok": True, "version": ver}


@router.get("/api/update/progress")
def api_update_progress(request: Request):
    check_auth(request)
    with _UPD_LOCK:
        return dict(_UPD)


def _write_update_helper(setup: str) -> str:
    """生成独立安装脚本：等本进程退出 → 清占用 → 静默安装 → 装完拉起。

    为什么要独立脚本：这段逻辑必须杀掉我们自己（ZhenCangServer），
    自己杀自己是做不到的。所以交给一个 detached 的 PowerShell 去等、去杀、去装。
    另外 lx 的 node 宿主（runtime\\node\\node.exe 跑 _host.js）在客户端退出后
    会变成孤儿进程，占着 node.exe 让安装回滚——必须按路径清掉它。
    """
    idir = _install_dir()
    exe = os.path.join(idir, "ZhenCang.exe")
    helper = os.path.join(tempfile.gettempdir(), "zc_apply_update.ps1")
    ps = r'''$ErrorActionPreference = "SilentlyContinue"
Start-Sleep -Seconds 2
Get-Process -Name ZhenCang,ZhenCangServer -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 1
Get-CimInstance Win32_Process -Filter "Name='node.exe'" |
  Where-Object { $_.CommandLine -and $_.CommandLine -like "*_host.js*" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep -Seconds 2
$p = Start-Process -FilePath "__SETUP__" -ArgumentList "/SILENT","/SUPPRESSMSGBOXES","/NORESTART" -Wait -PassThru
if ($p.ExitCode -eq 0) {
  Start-Sleep -Milliseconds 800
  Start-Process -FilePath "__EXE__"
} else {
  Add-Type -AssemblyName System.Windows.Forms
  [void][System.Windows.Forms.MessageBox]::Show("自动更新没能完成（错误码 $($p.ExitCode)）。请双击安装包手动更新：" + "`r`n" + "__SETUP__", "帧藏 更新")
}
'''
    ps = ps.replace("__SETUP__", setup).replace("__EXE__", exe)
    with open(helper, "w", encoding="utf-8-sig") as f:
        f.write(ps)
    return helper


@router.post("/api/update/install")
def api_update_install(request: Request):
    """把「杀自己 → 清占用 → 静默装 → 拉起新版」交给独立脚本，然后退出。"""
    check_auth(request)
    with _UPD_LOCK:
        p = _UPD.get("path") or ""
    if not p or not os.path.isfile(p):
        return {"ok": False, "msg": "更新包还没下好"}
    flags = 0
    try:
        if os.name == "nt":
            flags = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        helper = _write_update_helper(p)
        subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                          "-WindowStyle", "Hidden", "-File", helper],
                         close_fds=True, creationflags=flags)
    except Exception as e:
        return {"ok": False, "msg": "启动安装失败：%s" % str(e)[:100]}
    threading.Timer(2.5, lambda: os._exit(0)).start()
    return {"ok": True}


@router.post("/api/license/activate")
def api_license_activate(body: _KeyIn):
    r = licensemod.activate(body.key)
    _LIC_CACHE["v"] = None
    # 卡密本身无效时 activate 只回 ok/msg，不带 status，这里补一次当前状态
    st = r.get("status") or licensemod.status()
    return {"ok": r["ok"], "msg": r["msg"], "status": st}
