# 视觉参考资产库 · 更新脚本
# 只替换程序文件（exe + _internal），绝不碰 data_home —— 库、素材、授权状态全在那儿。
# 也绝不碰动画/抖音/B站/红果这些客户端目录 —— 那是内置好的，更新不许冲掉。
# 用的是 robocopy /E（不是 /MIR），它只会覆盖和新增，不会删目标里多出来的东西。

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$home = Join-Path $root "data_home"
$upd  = Join-Path $home "update"

Write-Host ""
Write-Host "  视觉参考资产库 · 更新" -ForegroundColor Cyan
Write-Host "  程序目录：$root"

if (-not (Test-Path $upd)) {
    Write-Host "  没找到 $upd" -ForegroundColor Yellow
    Write-Host "  请先在软件里点「检查更新 → 下载」，让它把更新包下下来。" -ForegroundColor Yellow
    exit 1
}

$zip = Get-ChildItem -LiteralPath $upd -Filter *.zip -ErrorAction SilentlyContinue |
       Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $zip) {
    Write-Host "  update 目录里没有 .zip 更新包。" -ForegroundColor Yellow
    Write-Host "  请先在软件里点「检查更新 → 下载」。" -ForegroundColor Yellow
    exit 1
}
Write-Host "  更新包：$($zip.Name)  ($([math]::Round($zip.Length/1MB,1)) MB)" -ForegroundColor Gray

# 1) 先解压到临时目录
$tmp = Join-Path $env:TEMP ("valupd_" + [guid]::NewGuid().ToString("N"))
Write-Host "  正在解压…" -ForegroundColor Gray
Expand-Archive -LiteralPath $zip.FullName -DestinationPath $tmp -Force

# 2) 关掉正在跑的程序（它不退出，exe 覆盖会失败）
$procs = Get-Process -Name "VisualAssetLib" -ErrorAction SilentlyContinue
if ($procs) {
    Write-Host "  正在关闭程序…" -ForegroundColor Gray
    $procs | Stop-Process -Force
    Start-Sleep -Seconds 2
}

# 3) 找解压出来的根目录（zip 里可能多套一层 VisualAssetLib）
$src = $tmp
if (Test-Path (Join-Path $tmp "VisualAssetLib")) { $src = Join-Path $tmp "VisualAssetLib" }
if (-not (Test-Path (Join-Path $src "VisualAssetLib.exe"))) {
    Write-Host "  更新包内容不对，里面没有 VisualAssetLib.exe。" -ForegroundColor Red
    exit 1
}

# 4) 覆盖程序文件。排除项是保命的，别删：
#    data_home = 库和数据；douyin/bili/hongguo = 内置客户端，更新不许动
Write-Host "  正在替换程序文件…" -ForegroundColor Gray
$roboArgs = @($src, $root, "/E", "/XD", "data_home", "douyin", "bili", "hongguo",
              "/NFL", "/NDL", "/NJH", "/NJS", "/NC", "/NS")
& robocopy @roboArgs | Out-Null
$rc = $LASTEXITCODE
if ($rc -ge 8) {
    Write-Host "  替换失败（robocopy 返回 $rc）" -ForegroundColor Red
    exit 1
}

# 5) 收拾现场并重启
Remove-Item -LiteralPath $zip.FullName -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue

$dbFile = Join-Path $home "gallery.db"
if (Test-Path $dbFile) {
    Write-Host "  库还在：$dbFile ($([math]::Round((Get-Item $dbFile).Length/1MB,1)) MB)" -ForegroundColor Green
} else {
    Write-Host "  注意：data_home 里没看到 gallery.db（首次使用的话正常）" -ForegroundColor Yellow
}

# 6) 顺手确认内置客户端还在（少一个就提醒，不自己补）
foreach ($c in "douyin", "bili", "hongguo") {
    $cd = Join-Path $root $c
    if (Test-Path $cd) { Write-Host "  客户端目录还在：$c" -ForegroundColor Gray }
}

Write-Host "  更新完成，正在启动…" -ForegroundColor Green
Start-Sleep -Seconds 1
Start-Process -FilePath (Join-Path $root "VisualAssetLib.exe")
