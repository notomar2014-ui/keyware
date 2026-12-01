@echo off
REM Keyware health check — double-click friendly. Keeps the window open.
cd /d "%~dp0"
python "%~dp0health_check.py"
if errorlevel 1 (
  echo.
  echo health_check exited with an error.
) else (
  echo.
  echo Done. Report is in %%APPDATA%%\Keyware\health_report.txt
)
echo.
pause
