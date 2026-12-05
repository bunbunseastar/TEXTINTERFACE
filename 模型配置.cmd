@echo off
rem Double-click to start ATI and open the model settings page (keys, services, models).
rem Keep this file ASCII-only: cmd.exe can corrupt multi-byte text in batch files.
rem All logic and all user-facing messages are in tools\launcher.py.
title ATI model settings
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" goto bootstrap
".venv\Scripts\python.exe" tools\launcher.py start --model-config
exit /b %errorlevel%

:bootstrap
rem First run: no virtual environment yet, so use the system Python to create it.
py -3.12 -c "" >nul 2>nul
if not errorlevel 1 goto use_py
python -c "" >nul 2>nul
if not errorlevel 1 goto use_python
echo.
echo  Python 3.12 was not found on this computer.
echo  Please install Python 3.12, then double-click this file again.
echo.
pause
exit /b 1

:use_py
py -3.12 tools\launcher.py start --model-config
exit /b %errorlevel%

:use_python
python tools\launcher.py start --model-config
exit /b %errorlevel%
