@echo off
rem 手动启动画布服务（窗口会一直挂着，关掉窗口即停服务）
cd /d "%~dp0"
if not exist "logs" mkdir "logs"
".venv\Scripts\python.exe" run.py --no-browser >> "logs\service.out.log" 2>&1
