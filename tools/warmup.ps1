# 安装收尾预热：直接跑一次服务端本体，让 Windows 把新解压的两千多个文件
# 做一次 AV 扫描 + 建立页缓存。之后用户第一次点客户端就是 2 秒级。
#
# 为什么不跑宿主 ZhenCang.exe：宿主等本地服务只有 30 秒窗口，而首次冷启动光是
# 杀软扫描就要 20 秒以上，一超时就自己退出，等于从来没预热成功过。
$ErrorActionPreference = 'SilentlyContinue'
$app = Split-Path -Parent $PSScriptRoot
$server = Join-Path $app 'ZhenCangServer.exe'
if (-not (Test-Path -LiteralPath $server)) { exit 0 }
# 已经有服务在监听就不折腾，免得抢端口
if (Get-NetTCPConnection -LocalPort 8948 -State Listen) { exit 0 }

$env:GALLERY_PORT = '8948'
$p = Start-Process -FilePath $server -WorkingDirectory $app -WindowStyle Hidden -PassThru
$deadline = (Get-Date).AddSeconds(150)
$ready = $false
while (-not $ready -and (Get-Date) -lt $deadline) {
    if ($p.HasExited) { break }
    try {
        $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8948/health' -UseBasicParsing -TimeoutSec 2
        if ($r.StatusCode -eq 200) { $ready = $true }
    } catch { }
    if (-not $ready) { Start-Sleep -Milliseconds 500 }
}
if ($ready) { Start-Sleep -Seconds 2 }
& taskkill.exe /PID $p.Id /T /F | Out-Null
Start-Sleep -Seconds 1
$conn = Get-NetTCPConnection -LocalPort 8948 -State Listen
if ($conn) { & taskkill.exe /PID $conn.OwningProcess /T /F | Out-Null }
exit 0
