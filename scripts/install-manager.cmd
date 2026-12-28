@echo off
cd /d "%~dp0.."
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-manager-task.ps1"
if errorlevel 1 (
  echo.
  echo Setup did not complete. Read the error above.
)
pause
