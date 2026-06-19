@echo off
setlocal enabledelayedexpansion

REM Dragon Command Center startup script
REM This script activates the virtual environment and starts the server

cd /d "%~dp0"

REM Check if venv exists
if not exist ".venv\Scripts\activate.bat" (
    echo Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo Error: Failed to create virtual environment
        echo Please ensure Python 3.10+ is installed
        pause
        exit /b 1
    )
)

REM Activate virtual environment
call .venv\Scripts\activate.bat

REM Install/update dependencies
echo Installing dependencies...
python -m pip install -r requirements.txt -q
if errorlevel 1 (
    echo Warning: Some dependencies may not have installed correctly
)

REM Start server
echo.
echo ===============================================
echo   Dragon Command Center Starting...
echo ===============================================
echo.
echo Open http://localhost:8080 in your browser
echo Press Ctrl+C to stop the server
echo.

python -m uvicorn server:app --host 0.0.0.0 --port 8080

pause
