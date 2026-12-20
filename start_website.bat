@echo off
title SmartAttend AI - Flask Server (Python 3.12 + OpenCV)
cd /d "%~dp0smart_attendance"
if not exist "venv\Scripts\python.exe" (
    echo Virtual environment not found at smart_attendance\venv.
    echo Please create it first using README.md instructions.
    pause
    exit /b 1
)
echo Starting SmartAttend AI on http://127.0.0.1:5000 ...
start "" http://127.0.0.1:5000
"venv\Scripts\python.exe" run.py
pause
