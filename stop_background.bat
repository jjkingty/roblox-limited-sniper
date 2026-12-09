@echo off
setlocal
cd /d "%~dp0"

if not exist sniper.pid (
    echo Roblox Sniper is not running (no sniper.pid found).
    timeout /t 2 >NUL
    exit /b 0
)

set /p SNIPER_PID=<sniper.pid
taskkill /PID %SNIPER_PID% /F >NUL 2>&1
if errorlevel 1 (
    echo Process %SNIPER_PID% was already stopped. Cleaning up sniper.pid...
) else (
    echo Stopped Roblox Sniper (PID %SNIPER_PID%).
)
del /q sniper.pid >NUL 2>&1
timeout /t 2 >NUL
