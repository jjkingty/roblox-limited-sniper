@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo [SETUP NEEDED] Run start_sniper.bat once first to install dependencies and set up .env.
    pause
    exit /b 1
)

if not exist ".env" (
    echo [SETUP NEEDED] Run start_sniper.bat once first to create and configure .env.
    pause
    exit /b 1
)

if exist sniper.pid (
    set /p EXISTING_PID=<sniper.pid
    if not "!EXISTING_PID!"=="" (
        tasklist /FI "PID eq !EXISTING_PID!" 2>NUL | find /I "!EXISTING_PID!" >NUL
        if not errorlevel 1 (
            echo Roblox Sniper is already running in the background ^(PID !EXISTING_PID!^).
            timeout /t 2 >NUL
            exit /b 0
        )
    )
    del /q sniper.pid >NUL 2>&1
)

start "" "%~dp0.venv\Scripts\pythonw.exe" -u "%~dp0main.py"
echo Roblox Sniper started silently in the background ^(no window will stay open^).
echo Run view_logs.bat anytime to check status/deals, or stop_background.bat to stop it.
timeout /t 2 >NUL
