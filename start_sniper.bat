@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Roblox Classic Limited Sniper

:: 1. Auto-create .venv and install dependencies on first run (zero manual terminal steps needed)
if not exist ".venv\Scripts\python.exe" (
    echo ============================================================================
    echo   First-Time Setup: Creating Python environment and installing packages...
    echo ============================================================================
    set "PY_CMD="
    where python >NUL 2>&1 && set "PY_CMD=python"
    if not defined PY_CMD (
        where py >NUL 2>&1 && set "PY_CMD=py -3"
    )
    if not defined PY_CMD (
        echo.
        echo [ERROR] Python 3.11+ is not installed or not in PATH.
        echo Download Python from: https://www.python.org/downloads/
        echo IMPORTANT: Check "Add python.exe to PATH" during installation!
        echo.
        pause
        exit /b 1
    )
    !PY_CMD! -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment. Make sure Python 3.11+ is installed.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >NUL 2>&1
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies from requirements.txt.
        pause
        exit /b 1
    )
    echo Setup complete!
    echo.
)

:: 2. Auto-create .env from .env.example on first run
if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >NUL
        echo ============================================================================
        echo   Created .env for you!
        echo   1. Paste your .ROBLOSECURITY cookie after ROBLOSECURITY=
        echo   2. Save and close Notepad, then run start_sniper.bat again.
        echo   ^(DRY_RUN=true is enabled by default so no Robux is spent while testing.^)
        echo ============================================================================
        notepad ".env"
        pause
        exit /b 0
    ) else (
        echo [ERROR] Missing .env and .env.example!
        pause
        exit /b 1
    )
)

:: 3. Prevent accidental duplicate instances
if exist sniper.pid (
    set /p EXISTING_PID=<sniper.pid
    if not "!EXISTING_PID!"=="" (
        tasklist /FI "PID eq !EXISTING_PID!" 2>NUL | find /I "!EXISTING_PID!" >NUL
        if not errorlevel 1 (
            echo [WARN] Sniper is already running ^(PID !EXISTING_PID!^).
            echo Close the existing sniper window or run stop_background.bat first.
            pause
            exit /b 1
        )
    )
    del /q sniper.pid >NUL 2>&1
)

call ".venv\Scripts\activate.bat"
echo ============================================================================
echo   Roblox Classic Limited Sniper — Starting ^(Press Ctrl+C to stop^)
echo ============================================================================
python -u main.py
set EXIT_CODE=%ERRORLEVEL%
echo.
echo Sniper exited with code %EXIT_CODE%.
pause
exit /b %EXIT_CODE%
