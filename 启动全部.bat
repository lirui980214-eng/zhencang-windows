@echo off
chcp 65001 >nul
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\start_all.ps1"
echo.
echo 完成。窗口会在 5 秒后自动关闭。
timeout /t 5 >nul
endlocal
