@echo off
setlocal
cd /d "%~dp0"
py -3 -c "import sys; assert sys.version_info >= (3,11)" >nul 2>&1
if errorlevel 1 goto fallback
py -3 -m venv .venv
if errorlevel 1 goto failed
goto install
:fallback
python -c "import sys; assert sys.version_info >= (3,11)" >nul 2>&1
if errorlevel 1 goto missing
python -m venv .venv
if errorlevel 1 goto failed
:install
.venv\Scripts\python.exe -m pip install websockets==16.0
if errorlevel 1 goto failed
.venv\Scripts\python.exe -m unittest test_radar.py -v
if errorlevel 1 goto failed
echo Ready. Run TEST_ALERT.bat, START_RADAR.bat, or ENABLE_AUTOSTART.bat next.
pause
exit /b 0
:missing
echo Install Python 3.11 or newer from python.org with the launcher. Then run INSTALL again.
pause
exit /b 1
:failed
echo Setup failed. Check internet and folder permissions.
pause
exit /b 1
