@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
if "%~1"=="" (
    ".venv\Scripts\python.exe" -m biliwatch --help
    echo.
    echo usage: bili-watch.cmd ^<command^> [args]   e.g. login / status / add / once / run
    pause
    exit /b 0
)
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m biliwatch %*
) else (
    echo venv python not found: .venv\Scripts\python.exe
)
echo.
