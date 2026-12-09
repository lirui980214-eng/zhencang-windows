# Stop DeepSeek local gateway (ASCII only)
$p = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*ds-gateway\gateway.py*" }
if ($p) {
    $p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    "stopped: " + ($p.ProcessId -join ",")
} else {
    "gateway not running"
}
