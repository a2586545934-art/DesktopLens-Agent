@echo off
set PYTHONUTF8=1
cd /d "%~dp0"
if exist "D:\python\python.exe" (
    "D:\python\python.exe" "%~dp0launch_agent.py"
) else (
    python "%~dp0launch_agent.py"
)
if errorlevel 1 (
    echo.
    echo [ERROR] DesktopLens Agent failed to start.
    pause
)
