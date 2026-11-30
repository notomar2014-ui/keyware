@echo off
REM Double-clickable Keyware health check. Keeps the window open so you can read it.
cd /d "%~dp0.."
python tools\health_check.py
echo.
echo ----------------------------------------
echo Report also written to %%APPDATA%%\Keyware\health_report.txt
pause
