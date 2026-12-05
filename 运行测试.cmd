@echo off
rem Double-click to run the automated tests.
rem Keep this file ASCII-only: cmd.exe can corrupt multi-byte text in batch files.
rem All logic and all user-facing messages are in tools\launcher.py.
title ATI tests
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto run
echo.
echo  The runtime environment is not installed yet.
echo  Double-click the ATI start file first, then run this again.
echo.
pause
exit /b 1

:run
".venv\Scripts\python.exe" tools\launcher.py test
exit /b %errorlevel%
