r"""帧藏路由 · 客户端热更新

流程：用户点更新 → 后台下载热更新包（服务器签名的 zip）→ 校验 sha256 →
解压到安装目录 _update\\staging\\<版本> → 交给独立的 PowerShell 助手在旧服务退出后
原地替换程序文件（程序本体、依赖、相关文件、文档、文件夹一起更新，保留用户数据）→
新服务启动后把状态标成 done → 页面弹窗提示 Ctrl+F5 刷新。

这个模块只做「下一次更新」的接收端；热更新包由发布端从干净构建产物生成。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile

from fastapi import APIRouter, Request

from zc_core import *  # noqa: F401,F403

router = APIRouter()

_ACTIVE_STATUS = ("downloading", "verifying", "extracting", "applying")
_LOCK = threading.RLock()
_RUNNING = {"thread": None, "pid": 0}

# 热更新包允许包含的顶层文件和目录（完整程序载荷，但不含任何个人数据）
_ALLOWED_TOP_FILES = {
    "ZhenCangServer.exe",
    "ZhenCang.exe",
    "ZhenCang.ico",
    "Microsoft.Web.WebView2.Core.dll",
    "Microsoft.Web.WebView2.WinForms.dll",
    "WebView2Loader.dll",
    "hot_manifest.json",
}
_ALLOWED_TOP_DIRS = ("_internal/", "tools/", "runtime/", "lx-sources/", "docs/")


def _home() -> str:
    return licensemod.home()


def _update_dir() -> str:
    d = os.path.join(_home(), "update")
    os.makedirs(d, exist_ok=True)
    return d


def _state_path() -> str:
    return os.path.join(_update_dir(), "state.json")


def _read_state():
    try:
        with open(_state_path(), "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}


def _write_state(d: dict):
    os.makedirs(_update_dir(), exist_ok=True)
    d = dict(d)
    d["updated_at"] = int(time.time())
    tmp = _state_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, _state_path())


def _set_state(**kw):
    with _LOCK:
        d = _read_state()
        d.update(kw)
        d["pid"] = os.getpid()
        _write_state(d)


def _current_state():
    """读当前进程视角的状态；服务重启后把 applying 收尾成 done。"""
    with _LOCK:
        d = _read_state()
    if not d:
        return {"status": "idle"}
    stt = d.get("status")
    mypid = os.getpid()
    if stt in ("downloading", "verifying", "extracting") and d.get("pid") != mypid:
        d = {"status": "error", "version": d.get("version", ""), "msg": "上次更新被中断，请重试"}
        _set_state(**d)
    elif stt == "applying" and d.get("pid") != mypid:
        if str(d.get("version") or "") == str(licensemod.APP_VERSION or ""):
            d = {"status": "done", "version": d.get("version", ""),
                 "msg": "更新完成，请按 Ctrl+F5 刷新体验新版本"}
            _set_state(**d)
        else:
            d = {"status": "error", "version": d.get("version", ""),
                 "msg": "自动更新未完成，已恢复原版本"}
            _set_state(**d)
    return d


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


@router.post("/api/update/download")
def api_update_download(request: Request):
    """开始后台热更新：下载 → 校验 → 解压 → 自动应用；立刻返回给前端轮询。"""
    check_auth(request)
    with _LOCK:
        cur = _current_state()
        if cur.get("status") in _ACTIVE_STATUS and cur.get("pid") == os.getpid():
            return {"ok": True, "version": cur.get("version", ""), "already": True}
        d = center_client.check_update()
        if not d.get("has_new"):
            return {"ok": False, "msg": "已经是最新版本"}
        url = (d.get("hot_url") or "").strip()
        if not url:
            return {"ok": False, "msg": "这个版本没有提供静默更新包，请到官网下载安装包"}
        if not url.lower().startswith("http"):
            base = center_client._center()
            url = (base or "") + ("/" + url.lstrip("/"))
        if not url.lower().startswith("http"):
            return {"ok": False, "msg": "更新地址不完整"}
        ver = str(d.get("latest") or "new")
        total = int(d.get("hot_size") or 0)
        sha = str(d.get("hot_sha256") or "").strip().lower()
        _write_state({
            "status": "downloading", "version": ver, "got": 0, "total": total,
            "pct": 0, "msg": "", "pid": os.getpid(),
        })
        th = threading.Thread(
            target=_run_job, args=(url, ver, sha, total),
            daemon=True, name="zc-hot-update",
        )
        _RUNNING["thread"] = th
        th.start()
    time.sleep(0.15)
    return {"ok": True, "version": ver}


@router.get("/api/update/progress")
def api_update_progress(request: Request):
    """前端轮询。服务重启期间前端会安静重试；新服务起来后返回 done。"""
    check_auth(request)
    return _current_state()


@router.post("/api/update/ack")
def api_update_ack(request: Request):
    """前端弹出「请按 Ctrl+F5 刷新」后清掉完成提示。"""
    check_auth(request)
    with _LOCK:
        d = _read_state()
        if d.get("status") in ("done", "error"):
            _write_state({"status": "idle", "version": d.get("version", ""), "msg": "", "pid": os.getpid()})
    return {"ok": True}


def _download_to(url: str, dst: str, expected_sha: str, expected_size: int):
    part = dst + ".part"
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "VisualAssetLib/%s" % licensemod.APP_VERSION})
        with urllib.request.urlopen(req, timeout=900) as r, open(part, "wb") as f:
            cl = r.headers.get("Content-Length")
            total = int(cl) if cl and str(cl).isdigit() else expected_size
            got = 0
            last = 0.0
            _set_state(status="downloading", got=0, total=total or 0, pct=0, msg="")
            while True:
                chunk = r.read(512 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                now = time.time()
                if now - last >= 0.25:
                    last = now
                    pct = (got * 100.0 / total) if total else 0
                    _set_state(got=got, pct=min(99.0, pct))
        size = os.path.getsize(part)
        if expected_size and size != expected_size:
            raise ValueError("更新包大小不对（%d / %d）" % (size, expected_size))
        if size < 1024 * 1024:
            raise ValueError("更新包不完整（%d 字节）" % size)
        _set_state(status="verifying", got=size, total=size, pct=100, msg="")
        h = hashlib.sha256()
        with open(part, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        actual = h.hexdigest()
        if expected_sha and actual.lower() != expected_sha.lower():
            raise ValueError("更新包校验失败，已丢弃")
        os.replace(part, dst)
    except Exception:
        try:
            if os.path.exists(part):
                os.remove(part)
        except Exception:
            pass
        raise


def _check_hot_name(nn: str):
    if nn.startswith("/") or ".." in nn.split("/"):
        raise ValueError("更新包路径不安全")
    if nn == "hot_manifest.json" or nn in _ALLOWED_TOP_FILES:
        return
    if any(nn.startswith(d) for d in _ALLOWED_TOP_DIRS):
        low = nn.lower()
        # 用户数据/登录态/日志绝不能进通用更新包
        if low.startswith("tools/bili-host/profile-") or low == "tools/bili-host/host.log":
            raise ValueError("更新包包含用户数据：%s" % nn[:80])
        if low.startswith("_internal/data/"):
            rel = low[len("_internal/data/"):]
            if not rel.startswith("anime_yh/"):
                raise ValueError("更新包包含用户数据：%s" % nn[:80])
        return
    raise ValueError("更新包包含未知文件：%s" % nn[:80])


def _extract_hot(zip_path: str, ver: str, root: str) -> str:
    staging_root = os.path.join(root, "_update", "staging", ver)
    if os.path.isdir(staging_root):
        shutil.rmtree(staging_root, ignore_errors=True)
    os.makedirs(staging_root, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        total = sum((i.file_size for i in infos), 0)
        if total > 4 * 1024 * 1024 * 1024:
            raise ValueError("更新包解压后过大")
        for info in infos:
            nn = info.filename.replace("\\", "/")
            if nn.endswith("/"):
                nn_dir = nn.rstrip("/")
                if nn_dir.startswith("/") or ".." in nn_dir.split("/"):
                    raise ValueError("更新包路径不安全")
                continue
            _check_hot_name(nn)
        total = total or 1
        done = 0
        last = 0.0
        for info in infos:
            if info.is_dir():
                continue
            zf.extract(info, staging_root)
            done += info.file_size
            now = time.time()
            if now - last >= 0.4:
                last = now
                _set_state(status="extracting", pct=min(99.0, done * 100.0 / total),
                           got=done, total=total, msg="")
    if not os.path.isfile(os.path.join(staging_root, "ZhenCangServer.exe")):
        raise ValueError("更新包缺少 ZhenCangServer.exe")
    if not os.path.isdir(os.path.join(staging_root, "_internal")):
        raise ValueError("更新包缺少 _internal")
    mf = os.path.join(staging_root, "hot_manifest.json")
    if os.path.isfile(mf):
        try:
            with open(mf, "r", encoding="utf-8") as f:
                m = json.load(f) or {}
            mv = str(m.get("version") or "")
            if mv and mv != str(ver):
                raise ValueError("更新包版本不符（包内 %s / 中心 %s）" % (mv, ver))
        except ValueError:
            raise
        except Exception:
            pass
    return staging_root


_HELPER_PS = r'''param([string]$PlanPath)
$ErrorActionPreference = "Stop"
$plan = Get-Content -LiteralPath $PlanPath -Raw -Encoding UTF8 | ConvertFrom-Json
$root = [string]$plan.root
$staging = [string]$plan.staging
$backup = [string]$plan.backup
$statePath = [string]$plan.state_file
$log = [string]$plan.log
$oldPid = [int]$plan.old_pid
$hostPid = [int]$plan.host_pid
$port = [int]$plan.port
$ver = [string]$plan.version
$zipPath = [string]$plan.zip_path
$backupOld = Join-Path $backup "old"
$preserve = Join-Path $backup "preserve"
$failed = Join-Path $backup "failed"

function Say([string]$m) {
  $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
  try { Add-Content -LiteralPath $log -Value ("$ts [apply] $m") -Encoding UTF8 } catch {}
}
function Set-State([string]$status, [string]$msg) {
  try {
    $s = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
    $s | Add-Member -NotePropertyName status -NotePropertyValue $status -Force
    $s | Add-Member -NotePropertyName msg -NotePropertyValue $msg -Force
    $s | Add-Member -NotePropertyName pid -NotePropertyValue $PID -Force
    $s | Add-Member -NotePropertyName updated_at -NotePropertyValue ([int][double]::Parse((Get-Date -UFormat %s))) -Force
    $json = $s | ConvertTo-Json -Depth 6
    $tmp = $statePath + ".tmp"
    [System.IO.File]::WriteAllText($tmp, $json, (New-Object System.Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $tmp -Destination $statePath -Force
  } catch { Say "Set-State failed: $_" }
}
function Port-Free([int]$p) {
  try {
    $c = New-Object Net.Sockets.TcpClient
    $ar = $c.BeginConnect("127.0.0.1", $p, $null, $null)
    $ok = $ar.AsyncWaitHandle.WaitOne(180)
    $busy = ($ok -and $c.Connected)
    $c.Close()
    return -not $busy
  } catch { return $true }
}
function Wait-Health([int]$p, [int]$sec) {
  $deadline = (Get-Date).AddSeconds($sec)
  while ((Get-Date) -lt $deadline) {
    try {
      $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$p/health" -TimeoutSec 2
      if ($r.StatusCode -eq 200) { return $true }
    } catch {}
    Start-Sleep -Milliseconds 500
  }
  return $false
}
function Same-Bytes([string]$a, [string]$b) {
  if (-not (Test-Path -LiteralPath $a) -or -not (Test-Path -LiteralPath $b)) { return $false }
  $fa = Get-Item -LiteralPath $a; $fb = Get-Item -LiteralPath $b
  if ($fa.Length -ne $fb.Length) { return $false }
  $sha = [System.Security.Cryptography.SHA256]::Create()
  try {
    $fsa = [System.IO.File]::OpenRead($a); $ha = $sha.ComputeHash($fsa); $fsa.Close()
    $fsb = [System.IO.File]::OpenRead($b); $hb = $sha.ComputeHash($fsb); $fsb.Close()
    return ([BitConverter]::ToString($ha) -eq [BitConverter]::ToString($hb))
  } finally { $sha.Dispose() }
}
function Move-Backup([string]$rel) {
  $src = Join-Path $root $rel
  if (-not (Test-Path -LiteralPath $src)) { return }
  $dst = Join-Path $backupOld $rel
  $dir = Split-Path -Path $dst -Parent
  if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
  if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force -ErrorAction SilentlyContinue }
  Move-Item -LiteralPath $src -Destination $dst -Force
}
function Install-Rel([string]$rel) {
  $src = Join-Path $staging $rel
  if (-not (Test-Path -LiteralPath $src)) { return }
  $dst = Join-Path $root $rel
  $dir = Split-Path -Path $dst -Parent
  if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
  if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force -ErrorAction SilentlyContinue }
  Move-Item -LiteralPath $src -Destination $dst -Force
}
function Restore-Backup([string]$rel) {
  $bak = Join-Path $backupOld $rel
  if (-not (Test-Path -LiteralPath $bak)) { return $false }
  $dst = Join-Path $root $rel
  if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force -ErrorAction SilentlyContinue }
  $dir = Split-Path -Path $dst -Parent
  if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
  Move-Item -LiteralPath $bak -Destination $dst -Force
  return $true
}
function Sync-File([string]$rel) {
  $src = Join-Path $staging $rel
  if (-not (Test-Path -LiteralPath $src)) { return }
  $dst = Join-Path $root $rel
  if (Test-Path -LiteralPath $dst -PathType Leaf) {
    if (Same-Bytes $dst $src) { Say "same skip $rel"; return }
    Move-Backup $rel
  }
  Install-Rel $rel
  Say "replaced $rel"
}
function Backup-Copy([string]$rel) {
  $src = Join-Path $root $rel
  if (-not (Test-Path -LiteralPath $src)) { return }
  $dst = Join-Path $backupOld $rel
  $dir = Split-Path -Path $dst -Parent
  if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
  if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force -ErrorAction SilentlyContinue }
  Copy-Item -LiteralPath $src -Destination $dst -Recurse -Force
}
function Copy-TreeContents([string]$src, [string]$dst) {
  if (-not (Test-Path -LiteralPath $src)) { return }
  if (-not (Test-Path -LiteralPath $dst)) { New-Item -ItemType Directory -Force -Path $dst | Out-Null }
  foreach ($it in Get-ChildItem -LiteralPath $src -Force) {
    $target = Join-Path $dst $it.Name
    if ($it.PSIsContainer) {
      if (-not (Test-Path -LiteralPath $target)) { New-Item -ItemType Directory -Force -Path $target | Out-Null }
      Copy-TreeContents $it.FullName $target
    } else {
      Copy-Item -LiteralPath $it.FullName -Destination $target -Force
    }
  }
}
function Copy-UserData([string]$src, [string]$dst, [string]$prefix) {
  if (-not (Test-Path -LiteralPath $src)) { return }
  if (-not (Test-Path -LiteralPath $dst)) { New-Item -ItemType Directory -Force -Path $dst | Out-Null }
  foreach ($it in Get-ChildItem -LiteralPath $src -Force) {
    $rel = if ($prefix) { "$prefix/$($it.Name)" } else { $it.Name }
    if ($rel -eq "anime_yh" -or $rel.StartsWith("anime_yh/")) { continue }
    $target = Join-Path $dst $it.Name
    if ($it.PSIsContainer) {
      if (-not (Test-Path -LiteralPath $target)) { New-Item -ItemType Directory -Force -Path $target | Out-Null }
      Copy-UserData $it.FullName $target $rel
    } else {
      Copy-Item -LiteralPath $it.FullName -Destination $target -Force
    }
  }
}
function Kill-TreePid([int]$p) {
  if ($p -le 0) { return }
  try { & taskkill.exe /F /T /PID $p *> $null } catch {}
}
function Ensure-Env() {
  $env:GALLERY_PORT = "$port"
  if ($hostPid -gt 0) { $env:ZC_HOST_PID = "$hostPid" }
  $env:GALLERY_NO_BROWSER = "1"
}
function Rollback-All([string]$why, $newProc) {
  Say "rolling back: $why"
  try {
    if ($newProc) {
      try {
        if (-not $newProc.HasExited) { Kill-TreePid ([int]$newProc.Id); Start-Sleep -Milliseconds 500 }
      } catch {}
    }
    # 1) restore _internal
    if (Test-Path -LiteralPath (Join-Path $backupOld "_internal")) {
      $ri = Join-Path $root "_internal"
      if (Test-Path -LiteralPath $ri) { Remove-Item -LiteralPath $ri -Recurse -Force -ErrorAction SilentlyContinue }
      Restore-Backup "_internal" | Out-Null
    }
    # 2) restore tools (profiles currently live inside new tools\bili-host)
    if (Test-Path -LiteralPath (Join-Path $backupOld "tools")) {
      $curBili = Join-Path $root "tools\bili-host"
      if (Test-Path -LiteralPath $curBili) {
        $pre = Join-Path $preserve "bili-host"
        if (-not (Test-Path -LiteralPath $pre)) { New-Item -ItemType Directory -Force -Path $pre | Out-Null }
        foreach ($it in (Get-ChildItem -LiteralPath $curBili -Force)) {
          if ($it.Name -eq "host.log" -or $it.Name -like "profile-*") {
            $t = Join-Path $pre $it.Name
            if (Test-Path -LiteralPath $t) { Remove-Item -LiteralPath $t -Recurse -Force -ErrorAction SilentlyContinue }
            Move-Item -LiteralPath $it.FullName -Destination $t -Force
          }
        }
      }
      $rt = Join-Path $root "tools"
      if (Test-Path -LiteralPath $rt) { Remove-Item -LiteralPath $rt -Recurse -Force -ErrorAction SilentlyContinue }
      Restore-Backup "tools" | Out-Null
      $pre = Join-Path $preserve "bili-host"
      $newBili = Join-Path $root "tools\bili-host"
      if (Test-Path -LiteralPath $pre) {
        if (-not (Test-Path -LiteralPath $newBili)) { New-Item -ItemType Directory -Force -Path $newBili | Out-Null }
        foreach ($it in (Get-ChildItem -LiteralPath $pre -Force)) {
          $t = Join-Path $newBili $it.Name
          if (Test-Path -LiteralPath $t) { Remove-Item -LiteralPath $t -Recurse -Force -ErrorAction SilentlyContinue }
          Move-Item -LiteralPath $it.FullName -Destination $t -Force
        }
      }
    }
    # 3) restore docs
    if (Test-Path -LiteralPath (Join-Path $backupOld "docs")) {
      $rd = Join-Path $root "docs"
      if (Test-Path -LiteralPath $rd) { Remove-Item -LiteralPath $rd -Recurse -Force -ErrorAction SilentlyContinue }
      Restore-Backup "docs" | Out-Null
    } elseif (Test-Path -LiteralPath (Join-Path $root "docs")) {
      Remove-Item -LiteralPath (Join-Path $root "docs") -Recurse -Force -ErrorAction SilentlyContinue
    }
    # 4) restore lx-sources (copied backup, directory must stay in place for running node cwd)
    $lxRoot = Join-Path $root "lx-sources"
    $lxBak = Join-Path $backupOld "lx-sources"
    if (Test-Path -LiteralPath $lxBak) {
      if (Test-Path -LiteralPath $lxRoot) {
        foreach ($it in (Get-ChildItem -LiteralPath $lxRoot -Force)) {
          Remove-Item -LiteralPath $it.FullName -Recurse -Force -ErrorAction SilentlyContinue
        }
      }
      Copy-TreeContents $lxBak $lxRoot
    }
    # 5) restore root files (and runtime files)
    foreach ($it in (Get-ChildItem -LiteralPath $backupOld -Recurse -File -Force -ErrorAction SilentlyContinue)) {
      $rel = $it.FullName.Substring($backupOld.Length).TrimStart('\')
      if ($rel -like "_internal\*" -or $rel -like "tools\*" -or $rel -like "docs\*" -or $rel -like "lx-sources\*") { continue }
      $dst = Join-Path $root $rel
      $dir = Split-Path -Path $dst -Parent
      if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
      if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force -ErrorAction SilentlyContinue }
      Copy-Item -LiteralPath $it.FullName -Destination $dst -Force
    }
    # 6) restart old server
    Ensure-Env
    $oldServer = Join-Path $root "ZhenCangServer.exe"
    if (Test-Path -LiteralPath $oldServer) {
      $logs = Join-Path $root "logs"
      if (-not (Test-Path -LiteralPath $logs)) { New-Item -ItemType Directory -Force -Path $logs | Out-Null }
      $oldProc = Start-Process -FilePath $oldServer -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logs "update-rollback-out.log") -RedirectStandardError (Join-Path $logs "update-rollback-err.log")
      Say "rolled back to old server pid=$($oldProc.Id)"
    } else { Say "rollback: old server missing" }
  } catch { Say "rollback failed: $_" }
}
Say "----- begin v$ver oldPid=$oldPid hostPid=$hostPid port=$port"
Ensure-Env
try {
  $proc = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
  if ($proc) { try { Wait-Process -Id $oldPid -Timeout 25 -ErrorAction SilentlyContinue } catch {} }
  $proc = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
  if ($proc) { Say "old server still alive, force stop"; Stop-Process -Id $oldPid -Force -ErrorAction SilentlyContinue }
  # 清掉旧服务拉起的子进程树（BiliHost / WebView2 等）；这个助手自己也可能列在旧服务的子进程里，必须排除
  try {
    $kids = Get-CimInstance Win32_Process -Filter "ParentProcessId=$oldPid"
    foreach ($k in $kids) {
      if ([int]$k.ProcessId -ne $PID) {
        Say "stopping old child $($k.Name) $($k.ProcessId)"
        Kill-TreePid ([int]$k.ProcessId)
      }
    }
  } catch { Say "child cleanup: $_" }
  for ($i = 0; $i -lt 40 -and -not (Port-Free $port); $i++) { Start-Sleep -Milliseconds 250 }
  Start-Sleep -Milliseconds 250

  $rootServer = Join-Path $root "ZhenCangServer.exe"
  $stgServer = Join-Path $staging "ZhenCangServer.exe"
  if (-not (Test-Path -LiteralPath $stgServer)) { throw "staging 缺少 ZhenCangServer.exe" }
  if (-not (Test-Path -LiteralPath (Join-Path $staging "_internal"))) { throw "staging 缺少 _internal" }
  if (-not (Test-Path -LiteralPath $rootServer)) { throw "安装目录缺少 ZhenCangServer.exe" }

  if (Test-Path -LiteralPath $backupOld) { Remove-Item -LiteralPath $backupOld -Recurse -Force -ErrorAction SilentlyContinue }
  if (Test-Path -LiteralPath $preserve) { Remove-Item -LiteralPath $preserve -Recurse -Force -ErrorAction SilentlyContinue }
  New-Item -ItemType Directory -Force -Path $backupOld | Out-Null

  # ---- tools（保留 bili-host 登录态 profile-* 和 host.log）----
  if (Test-Path -LiteralPath (Join-Path $staging "tools")) {
    $biliOld = Join-Path $root "tools\bili-host"
    if (Test-Path -LiteralPath $biliOld) {
      $pre = Join-Path $preserve "bili-host"
      New-Item -ItemType Directory -Force -Path $pre | Out-Null
      foreach ($it in (Get-ChildItem -LiteralPath $biliOld -Force)) {
        if ($it.Name -eq "host.log" -or $it.Name -like "profile-*") {
          Move-Item -LiteralPath $it.FullName -Destination (Join-Path $pre $it.Name) -Force
        }
      }
    }
    Move-Backup "tools"
    Install-Rel "tools"
    $preBili = Join-Path $preserve "bili-host"
    if (Test-Path -LiteralPath $preBili) {
      $newBili = Join-Path $root "tools\bili-host"
      if (-not (Test-Path -LiteralPath $newBili)) { New-Item -ItemType Directory -Force -Path $newBili | Out-Null }
      foreach ($it in (Get-ChildItem -LiteralPath $preBili -Force)) {
        Move-Item -LiteralPath $it.FullName -Destination (Join-Path $newBili $it.Name) -Force
      }
    }
    Say "tools updated"
  }

  # ---- docs ----
  if (Test-Path -LiteralPath (Join-Path $staging "docs")) {
    Move-Backup "docs"
    Install-Rel "docs"
    Say "docs updated"
  }

  # ---- lx-sources（逐文件复制更新；目录是运行中 node 的 cwd，不能整体挪走）----
  if (Test-Path -LiteralPath (Join-Path $staging "lx-sources")) {
    $lxRoot = Join-Path $root "lx-sources"
    if (Test-Path -LiteralPath $lxRoot) {
      Backup-Copy "lx-sources"
      foreach ($it in (Get-ChildItem -LiteralPath $lxRoot -Force)) {
        Remove-Item -LiteralPath $it.FullName -Recurse -Force -ErrorAction SilentlyContinue
      }
      Copy-TreeContents (Join-Path $staging "lx-sources") $lxRoot
      Say "lx-sources updated"
    } else {
      Install-Rel "lx-sources"
    }
  }

  # ---- runtime（node.exe 可能在运行，内容未变跳过，变了则先改名备份再放新文件）----
  if (Test-Path -LiteralPath (Join-Path $staging "runtime")) {
    $rtRoot = Join-Path $staging "runtime"
    foreach ($f in (Get-ChildItem -LiteralPath $rtRoot -Recurse -File -Force)) {
      $rel = "runtime" + $f.FullName.Substring($rtRoot.Length)
      Sync-File $rel
    }
    Say "runtime synced"
  }

  # ---- 根目录程序文件（服务 exe / 宿主 exe / 图标 / WebView2 DLL）----
  foreach ($name in @("ZhenCangServer.exe","ZhenCang.exe","ZhenCang.ico",
                       "Microsoft.Web.WebView2.Core.dll","Microsoft.Web.WebView2.WinForms.dll","WebView2Loader.dll")) {
    if (Test-Path -LiteralPath (Join-Path $staging $name) -PathType Leaf) { Sync-File $name }
  }
  Say "root files synced"

  # ---- _internal（整目录替换，保留旧 data 里的用户数据，anime_yh 用新 seed）----
  if (Test-Path -LiteralPath (Join-Path $staging "_internal")) {
    Move-Backup "_internal"
    Install-Rel "_internal"
    $oldData = Join-Path $backupOld "_internal\data"
    $newData = Join-Path $root "_internal\data"
    if (Test-Path -LiteralPath $oldData) {
      Copy-UserData $oldData $newData ""
      Say "preserved user data from _internal/data"
    }
    Say "_internal updated"
  }

  Ensure-Env
  $logs = Join-Path $root "logs"
  if (-not (Test-Path -LiteralPath $logs)) { New-Item -ItemType Directory -Force -Path $logs | Out-Null }
  $newProc = Start-Process -FilePath $rootServer -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logs "update-server-out.log") -RedirectStandardError (Join-Path $logs "update-server-err.log")
  Say "started new server pid=$($newProc.Id)"
  if (-not (Wait-Health $port 45)) {
    Say "new server health check failed, rolling back"
    Rollback-All "new server health check failed" $newProc
    Set-State "error" "自动更新失败，已恢复原版本（新服务没有启动）"
    exit 1
  }
  Say "new server healthy, update applied"
  Set-State "done" "更新完成，请按 Ctrl+F5 刷新页面"
  # 成功：清掉暂存、下载包和本次备份；日志保留在 data_home/update/apply.log
  try { if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue } } catch {}
  try { if ($zipPath -and (Test-Path -LiteralPath $zipPath)) { Remove-Item -LiteralPath $zipPath -Force -ErrorAction SilentlyContinue } } catch {}
  try { if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Recurse -Force -ErrorAction SilentlyContinue } } catch {}
} catch {
  Say "ERROR: $_"
  Rollback-All ("apply exception: " + $_.Exception.Message) $null
  Set-State "error" ("自动更新失败：" + $_.Exception.Message)
  exit 1
}
'''


def _write_plan_and_helper(root: str, staging: str, ver: str, host_pid: int, port: int, state_path: str, zip_path: str) -> str:
    upd = os.path.join(root, "_update")
    os.makedirs(upd, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    plan = {
        "root": root,
        "staging": staging,
        "backup": os.path.join(upd, "backup_" + stamp),
        "state_file": state_path,
        "log": os.path.join(upd, "apply.log"),
        "old_pid": os.getpid(),
        "host_pid": int(host_pid or 0),
        "port": int(port),
        "version": ver,
        "zip_path": zip_path,
    }
    plan_path = os.path.join(upd, "plan.json")
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False)
    helper = os.path.join(upd, "zc_apply_update.ps1")
    with open(helper, "w", encoding="utf-8-sig") as f:
        f.write(_HELPER_PS)
    return plan_path


def _abs_url(url: str) -> str:
    if url.lower().startswith("http"):
        return url
    base = center_client._center()
    return (base or "") + ("/" + url.lstrip("/"))


def _run_job(url: str, ver: str, expected_sha: str, expected_size: int):
    try:
        root = _install_dir()
        dst = os.path.join(_update_dir(), "hot_%s.zip" % ver)
        _download_to(url, dst, expected_sha, expected_size)
        _set_state(status="extracting", pct=0, got=0, total=0, msg="")
        staging = _extract_hot(dst, ver, root)
        # 记下宿主 PID：新版服务由助手启动后会看门狗盯宿主，宿主退出就跟着退
        host_pid = 0
        try:
            host_pid = int(os.environ.get("ZC_HOST_PID") or 0)
        except Exception:
            host_pid = 0
        if not host_pid:
            try:
                host_pid = int(os.getppid())
            except Exception:
                host_pid = 0
        port = int(os.environ.get("GALLERY_PORT") or 8948)
        state_path = _state_path()
        plan_path = _write_plan_and_helper(root, staging, ver, host_pid, port, state_path, dst)
        _set_state(status="applying", pct=100, msg="正在切换新版本", version=ver,
                   staging=staging, plan=plan_path)
        flags = 0
        if os.name == "nt":
            # PowerShell 在 DETACHED_PROCESS 下会直接静默退出，不执行脚本；
            # 用独立的不可见控制台（CREATE_NO_WINDOW）让它能运行且不随旧服务退出
            flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-WindowStyle", "Hidden", "-File",
             os.path.join(root, "_update", "zc_apply_update.ps1"), plan_path],
            close_fds=True, creationflags=flags,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        # 让旧服务立刻退出，释放 exe/_internal 的文件锁；助手等我们退出后接管
        threading.Timer(0.6, lambda: os._exit(0)).start()
    except Exception as e:
        try:
            _set_state(status="error", msg=str(e)[:160], pct=0)
        except Exception:
            pass
