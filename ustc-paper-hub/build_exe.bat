@echo off
setlocal
cd /d "%~dp0"
title Build USTC-Paper-Hub.exe

set PYTHON_CMD=
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PYTHON_CMD=py -3"
if not defined PYTHON_CMD (python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PYTHON_CMD=python")
if not defined PYTHON_CMD (for %%P in ("%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" "C:\Python312\python.exe" "C:\Python311\python.exe" "%USERPROFILE%\anaconda3\python.exe" "%USERPROFILE%\miniconda3\python.exe") do (if not defined PYTHON_CMD if exist %%P (%%P -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PYTHON_CMD=%%~P")))

if not defined PYTHON_CMD (
    echo [ERROR] No working Python 3.10+ found. Please run start_ustc_paper_hub.bat first to auto-install Python 3.11.
    pause
    exit /b 1
)

echo [INFO] Using Python: %PYTHON_CMD%
%PYTHON_CMD% launcher.py --build-exe
if errorlevel 1 (
    echo.
    echo [ERROR] Build failed. Please check the log above.
    pause
    exit /b 1
)
pause
