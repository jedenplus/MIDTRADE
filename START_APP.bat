@echo off
cd /d "%~dp0"
python app.py
if errorlevel 1 (
    echo.
    echo ERROR: Could not start app. Make sure Python is installed.
    pause
)
