@echo off
cd /d "%~dp0.."
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-control-center.ps1"
if errorlevel 1 echo Setup did not complete. Review the message above.
pause
