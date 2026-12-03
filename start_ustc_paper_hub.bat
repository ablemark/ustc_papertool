@echo off
setlocal
cd /d "%~dp0"
title USTC Paper Hub

set PYTHON_CMD=
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PYTHON_CMD=py -3"
if not defined PYTHON_CMD (python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PYTHON_CMD=python")
if not defined PYTHON_CMD (for %%P in ("%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" "C:\Python312\python.exe" "C:\Python311\python.exe" "%USERPROFILE%\anaconda3\python.exe" "%USERPROFILE%\miniconda3\python.exe") do (if not defined PYTHON_CMD if exist %%P (%%P -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PYTHON_CMD=%%~P")))

if not defined PYTHON_CMD (
    echo [INFO] No working Python 3.10+ detected. Note: Windows Store python.exe stub is ignored.
    echo [INFO] Installing Python 3.11 via winget...
    winget install -e --id Python.Python.3.11 --accept-package-agreements --accept-source-agreements
    if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" (
        set "PYTHON_CMD=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    ) else (
        echo [ERROR] Auto-install did not finish. Please install Python 3.11 from https://www.python.org/downloads/ and check Add Python to PATH.
        pause
        exit /b 1
    )
)

echo [INFO] Using Python: %PYTHON_CMD%
%PYTHON_CMD% launcher.py
if errorlevel 1 (
    echo.
    echo [ERROR] Startup failed. Please check the log above.
    pause
    exit /b 1
)
