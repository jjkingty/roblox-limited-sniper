@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Roblox Limited Hub - Discord Bot and Zero-Cookie Alert Bridge

:: 1. Ensure .venv exists
if not exist ".venv\Scripts\python.exe" (
    echo ============================================================================
    echo   Creating Python environment...
    echo ============================================================================
    set "PY_CMD="
    where python >NUL 2>&1 && set "PY_CMD=python"
    if not defined PY_CMD (
        where py >NUL 2>&1 && set "PY_CMD=py -3"
    )
    if not defined PY_CMD (
        echo [ERROR] Python 3.11+ is not installed or not in PATH.
        pause
        exit /b 1
    )
    !PY_CMD! -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

:: 2. Ensure discord.py & hub requirements are installed
".venv\Scripts\python.exe" -c "import discord" >NUL 2>&1
if errorlevel 1 (
    echo Installing Discord Hub dependencies from discord_hub\requirements.txt...
    ".venv\Scripts\python.exe" -m pip install -r discord_hub\requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install Discord Hub dependencies.
        pause
        exit /b 1
    )
)

if not exist ".env" (
    echo [ERROR] .env not found! Copy .env.example to .env and set DISCORD_BOT_TOKEN, DISCORD_GUILD_ID, and OWNER_DISCORD_ID.
    pause
    exit /b 1
)

call ".venv\Scripts\activate.bat"
echo ============================================================================
echo   Starting Discord Community Hub + Zero-Cookie Deal Alert Bridge
echo   ^(100%% isolated from your local auto-buyer - Press Ctrl+C to stop^)
echo ============================================================================
python -u -m discord_hub.bot
set EXIT_CODE=%ERRORLEVEL%
echo.
echo Discord Hub exited with code %EXIT_CODE%.
pause
exit /b %EXIT_CODE%
