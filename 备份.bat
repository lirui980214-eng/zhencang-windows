@echo off
chcp 65001 >nul
cd /d "%~dp0"
"C:\Users\Administrator\AppData\Local\Programs\Python\Python313\python.exe" backup.py --keep 10
echo.
echo 备份完成，按任意键关闭。
pause >nul
