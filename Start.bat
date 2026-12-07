@echo off
rem GiveMeContent launcher. The console window is the app: closing it stops it.
setlocal
cd /d "%~dp0"
title GiveMeContent

if not exist "app\runtime\python.exe" (
    echo.
    echo   app\runtime\python.exe not found.
    echo   The app folder must sit next to this file.
    echo.
    pause
    exit /b 1
)

"app\runtime\python.exe" "app\main.py"

echo.
pause
exit /b 0
