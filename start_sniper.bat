@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Roblox Limited Sniper

if not exist ".venv\Scripts\activate.bat" (
    echo [ERROR] Virtual environment not found at "%~dp0.venv".
    pause
    exit /b 1
)

if exist sniper.pid (
    set /p EXISTING_PID=<sniper.pid
    if not "!EXISTING_PID!"=="" (
        tasklist /FI "PID eq !EXISTING_PID!" 2>NUL | find /I "!EXISTING_PID!" >NUL
        if not errorlevel 1 (
            echo [WARN] Sniper is already running ^(PID !EXISTING_PID!^).
            echo Close the existing sniper or run stop_background.bat first.
            pause
            exit /b 1
        )
    )
    del /q sniper.pid >NUL 2>&1
)

call ".venv\Scripts\activate.bat"
echo ============================================================================
echo   Roblox Classic Limited Sniper — Starting (Press Ctrl+C to stop)
echo ============================================================================
python -u main.py
set EXIT_CODE=%ERRORLEVEL%
echo.
echo Sniper exited with code %EXIT_CODE%.
pause
exit /b %EXIT_CODE%
