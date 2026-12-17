@echo off
rem Double-click to install MuseTalk lip-sync on this PC.
rem To set up your avatar at the same time, DRAG your avatar video file onto this file.
rem Everything is done by install.ps1 next to it; read README.md for details.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -Avatar "%~1"
echo.
pause
