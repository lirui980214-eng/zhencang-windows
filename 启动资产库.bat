@echo off
chcp 65001 >nul
cd /d E:\视觉参考资产库
set GALLERY_MULTI=1
echo.
echo   视觉参考资产库 · 多用户版（邀请制）
echo   本机：   http://127.0.0.1:8848
echo   局域网： http://192.168.1.6:8848
echo   管理员密码在 data\admin_password.txt
echo.
echo   这个窗口别关，关掉服务就停了。
echo.
"C:\Users\Administrator\AppData\Local\Programs\Python\Python313\python.exe" -m uvicorn app:app --host 0.0.0.0 --port 8848
pause
