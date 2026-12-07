@echo off
rem Double-click to uninstall this add-on (Augustine - Text Interface).
rem Keep this file ASCII-only: cmd.exe can corrupt multi-byte text in batch files.
rem All logic and all user-facing messages are in addon-setup.ps1 (next to this file).
rem The one message below is base64 of UTF-8 text: "extract the whole zip first, then double-click again".
title Augustine add-on
if not exist "%~dp0addon-setup.ps1" goto missing
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0addon-setup.ps1" -Action uninstall
set "code=%errorlevel%"
echo.
pause
exit /b %code%

:missing
echo.
powershell -NoProfile -Command "Write-Host ('  ' + [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('5rKh5pyJ5om+5Yiw5a6J6KOF6KaB55So55qE5paH5Lu244CC6K+35YWI5oqK5pW05Liq5Y6L57yp5YyF6Kej5Y6L5Ye65p2l77yI5LiN6KaB5Zyo5Y6L57yp5YyF6YeM55u05o6l5Y+M5Ye777yJ77yM5YaN5Y+M5Ye75LiA5qyh44CC')))"
echo.
echo  Please extract the whole zip first, then double-click this file again.
echo.
pause
exit /b 1
