@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
 echo Run INSTALL.bat first.
 pause
 exit /b 1
)
powershell.exe -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 18742 -State Listen -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }" >nul 2>&1
if not errorlevel 1 (
 echo BTC Expansion Radar is already running at http://127.0.0.1:18742/
 exit /b 0
)
if /I "%~1"=="--console" (
 .venv\Scripts\python.exe radar.py
 exit /b %errorlevel%
)
start "" /B ".venv\Scripts\pythonw.exe" radar.py
echo BTC Expansion Radar started silently in the background.
echo Dashboard: http://127.0.0.1:18742/
exit /b 0
