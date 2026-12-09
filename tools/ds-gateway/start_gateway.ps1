# Start DeepSeek local gateway on 443 (ASCII only)
$py = "C:\Users\Administrator\AppData\Local\Programs\Python\Python313\python.exe"
$gw = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "gateway.py"
$log = Join-Path (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)) "logs\ds-gateway.out"
$err = Join-Path (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)) "logs\ds-gateway.err"
$running = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*ds-gateway\gateway.py*" }
if ($running) { "already running: PID " + ($running.ProcessId -join ","); exit 0 }
Start-Process -FilePath $py -ArgumentList ('"' + $gw + '"') -WorkingDirectory "E:\视觉参考资产库\tools\ds-gateway" -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError $err
Start-Sleep -Seconds 2
$p = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*ds-gateway\gateway.py*" }
if ($p) { "started: PID " + ($p.ProcessId -join ",") } else { "failed, see " + $err }
