@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem 真正的逻辑在 run.py（Windows / Linux / macOS 共用）：
rem   run.bat                  启动
rem   run.bat --install        建 .venv 并安装依赖
rem   run.bat --port 3201      换端口
rem   run.bat --kill           结束占用端口的旧实例
rem
rem 解释器优先级：SIMPLE_PYTHON -> .venv -> py -3 -> python

set "PY="
if defined SIMPLE_PYTHON set "PY=%SIMPLE_PYTHON%"
if not defined PY if exist ".venv\Scripts\python.exe" set "PY=%CD%\.venv\Scripts\python.exe"
if not defined PY (
  where py >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY set "PY=python"

%PY% run.py %*
if errorlevel 1 pause
