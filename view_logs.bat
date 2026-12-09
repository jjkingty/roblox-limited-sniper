@echo off
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$pidFile = Join-Path '%~dp0' 'sniper.pid';" ^
  "$running = $false; $p = $null;" ^
  "if (Test-Path $pidFile) { $p = (Get-Content $pidFile -Raw).Trim(); if ($p -and (Get-Process -Id $p -ErrorAction SilentlyContinue)) { $running = $true } }" ^
  "if ($running) { Write-Host ('STATUS: RUNNING IN BACKGROUND (PID ' + $p + ')') -ForegroundColor Green } else { Write-Host 'STATUS: STOPPED' -ForegroundColor Red };" ^
  "Write-Host ''; Write-Host '=== DEALS LOG (last 15 lines) ===' -ForegroundColor Cyan;" ^
  "if (Test-Path 'deals.log') { Get-Content 'deals.log' -Tail 15 } else { Write-Host '(no deals.log yet)' };" ^
  "Write-Host ''; Write-Host '=== LIVE RUNTIME LOG (Ctrl+C or close window - sniper keeps running) ===' -ForegroundColor Yellow;" ^
  "if (Test-Path 'sniper.log') { Get-Content 'sniper.log' -Tail 20 -Wait } else { Write-Host '(no sniper.log yet)'; Pause }"
