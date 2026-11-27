@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 goto :error
    echo [2/2] Installing dependencies...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto :error
)
".venv\Scripts\python.exe" pikpak_dedup.py ui %*
if errorlevel 1 goto :error
exit /b 0

:error
echo.
echo Failed. Make sure Python 3.9 or newer is installed and "python" is on PATH.
pause
exit /b 1
