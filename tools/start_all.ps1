# 一键启动 / 自愈脚本（幂等：端口已经在听就什么都不做，不会打断正在用的服务）
# 由「启动全部.bat」双击调用，也被计划任务「视觉参考资产库-自启」每 5 分钟跑一次。
#
# 为什么用 Win32_Process.Create 而不是 Start-Process：
#   计划任务会把自己拉起的所有进程放进一个 job，任务一结束 job 关闭，
#   Start-Process 起的子进程会被一起杀掉——服务看着起来了，几分钟后又没了。
#   走 WMI 创建出来的进程挂在 WmiPrvSE 下，与调用方生命周期无关，才留得住。
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$ErrorActionPreference = 'SilentlyContinue'
$LIB  = 'E:\视觉参考资产库'
# 运行时按机器自适应：装了哪个版本的 Python / Node 就用哪个，找不到再退回 PATH
$PY = ''
foreach ($c in @(
    'C:\Users\Administrator\AppData\Local\Programs\Python\Python313\python.exe',
    'C:\Users\Administrator\AppData\Local\Programs\Python\Python314\python.exe',
    'C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe',
    'C:\Python313\python.exe',
    'C:\Python314\python.exe')) {
    if (Test-Path $c) { $PY = $c; break }
}
if (-not $PY) { $PY = 'python' }

$NODE = ''
foreach ($c in @(
    'C:\Program Files\nodejs\node.exe',
    'C:\Users\Administrator\AppData\Local\Programs\nodejs\node.exe',
    'C:\Users\Administrator\AppData\Local\OpenClaw\deps\portable-node\node.exe')) {
    if (Test-Path $c) { $NODE = $c; break }
}
if (-not $NODE) { $NODE = 'node' }
$LOG  = Join-Path $LIB 'logs'
$HOSTDIR = Join-Path $LIB 'lx-sources'
New-Item -ItemType Directory -Force -Path $LOG | Out-Null

# ---------- 静默拉起器 ----------
# 直接用 Win32_Process.Create 拉起控制台程序，会由「默认终端」接管成一个可见的终端窗口
# （系统默认终端被设成 Windows Terminal 时，开机就会蹦出 node/python 的黑窗口，而且常驻不关）。
# 改为 WmiPrvSE -> wscript -> WshShell.Run(...,0)：进程照样脱离计划任务的 job（活得过任务结束），
# 但窗口自始至终都不显示。spawn_hidden.vbs 不存在时会自动重建。
$SPAWN_VBS = Join-Path $LIB 'tools\spawn_hidden.vbs'
# 每次都重写：命令要用 Unicode 读，否则中文路径（E:\视觉参考资产库）会被写成问号，python 直接找不到脚本
@'
Set fso = CreateObject("Scripting.FileSystemObject")
wd  = WScript.Arguments(0)
cmd = fso.OpenTextFile(WScript.Arguments(1), 1, False, -1).ReadAll
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = wd
sh.Run cmd, 0, False
'@ | Set-Content -LiteralPath $SPAWN_VBS -Encoding ASCII

function Start-Hidden([string]$cmdLine, [string]$workDir, [string]$tag) {
    # 命令文件保留不删：wscript 是异步读文件的，删早了会读到空文件导致服务起不来（至少两次踩坑）
    # 必须用 Unicode 写：ASCII 会把中文路径写成 ???，GBK(Default) 又依赖代码页，Unicode 最稳
    $tmp = Join-Path $LOG ('spawn_' + $tag + '.cmd.txt')
    Set-Content -LiteralPath $tmp -Value $cmdLine -NoNewline -Encoding Unicode
    $line = 'wscript.exe //nologo "' + $SPAWN_VBS + '" "' + $workDir + '" "' + $tmp + '"'
    $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $line }
    if ($r.ReturnValue -ne 0) {
        # wscript 不可用时的兜底：退回直连 WMI（会弹窗，但服务至少起得来）
        $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create `
                -Arguments @{ CommandLine = $cmdLine; CurrentDirectory = $workDir }
    }
    return $r
}

function Test-Port([int]$port) {
    $c = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    return [bool]($c | Where-Object { $_.OwningProcess -ne 0 })
}

$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'

# ---------- 1. 音源宿主 8868 ----------
$HOST_JS = Join-Path $HOSTDIR '_host.js'

function Start-Host8868 {
    $nodeExe = $NODE
    if (-not (Test-Path $nodeExe)) { $nodeExe = 'node' }
    # 脚本必须给绝对路径：登录触发时 wscript 设当前目录不稳定，
    # 相对路径 "_host.js" 会变成找不到脚本，node 秒退且不留任何日志（8848 一直用绝对路径，所以从没这个问题）
    $cmd = '"' + $nodeExe + '" "' + $HOST_JS + '" "--port" "8868"'
    $r = Start-Hidden $cmd $HOSTDIR 'host8868'
    Write-Output "$stamp  spawn 8868(hidden) rc=$($r.ReturnValue) launcher_pid=$($r.ProcessId)"
}

function Wait-Host8868([int]$tries) {
    for ($i = 0; $i -lt $tries; $i++) {
        Start-Sleep -Seconds 2
        try {
            $h = Invoke-RestMethod 'http://127.0.0.1:8868/health' -TimeoutSec 3
            if ($h.ok) { return $true }
        } catch { }
    }
    return $false
}

if (-not (Test-Port 8868)) {
    Start-Host8868
    # 等它就绪（最多 20 秒），再往下走，免得 8848 启动时第一条搜索打到空端口
    $ok = Wait-Host8868 10
    if (-not $ok) {
        # 一轮没起来就地重试一次，不必等 5 分钟后的下一轮自查
        Write-Output "$stamp  8868 首次 20 秒没就绪，重试"
        Start-Host8868
        $ok = Wait-Host8868 10
    }
    if (-not $ok) {
        $diag = @(
            "$stamp  8868 两次启动都没就绪",
            "node      : $NODE",
            "script    : $HOST_JS (exists=$(Test-Path $HOST_JS))",
            "listening : $((Get-NetTCPConnection -LocalPort 8868 -State Listen -ErrorAction SilentlyContinue | Measure-Object).Count)"
        )
        $diag | Set-Content -LiteralPath (Join-Path $LOG 'host8868.fail.log') -Encoding UTF8
        Write-Output "$stamp  8868 两次都没就绪，诊断已写入 $LOG\host8868.fail.log"
    }
} else {
    Write-Output "$stamp  8868 已在运行"
}

# ---------- 2. 主服务 8848（多用户版） ----------
# GALLERY_MULTI=1 写在 tools\serve_8848.py 里，避免依赖外部环境变量
if (-not (Test-Port 8848)) {
    $cmd = '"' + $PY + '" "' + (Join-Path $LIB 'tools\serve_8848.py') + '"'
    $r = Start-Hidden $cmd $LIB 'serve8848'
    Write-Output "$stamp  spawn 8848(hidden) rc=$($r.ReturnValue) launcher_pid=$($r.ProcessId)"
    $ok = $false
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 1
        try {
            $h = Invoke-RestMethod 'http://127.0.0.1:8848/health' -TimeoutSec 3
            if ($h.ok) { $ok = $true; Write-Output "$stamp  8848 就绪 multi=$($h.multi)"; break }
        } catch { }
    }
    if (-not $ok) { Write-Output "$stamp  8848 15 秒内没就绪，检查 $LOG\u8848.err" }
} else {
    Write-Output "$stamp  8848 已在运行"
}
