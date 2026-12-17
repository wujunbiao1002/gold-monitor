@echo off
setlocal

cd /d "%~dp0"

if not exist ".env" (
    echo Missing .env. Run: copy .env.example .env, then enable Feishu if needed.
    exit /b 1
)

set "PYTHON=%CD%\.venv\Scripts\python.exe"
set "DEPENDENCIES_MARKER=.venv\.dependencies-installed"
set "FOREGROUND="

:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--reinstall" del /q "%DEPENDENCIES_MARKER%" 2>nul
if /i "%~1"=="--foreground" set "FOREGROUND=1"
shift
goto parse_args
:args_done

if not exist "%PYTHON%" (
    python -m venv .venv
    if errorlevel 1 exit /b 1
)

if not exist "%DEPENDENCIES_MARKER%" (
    "%PYTHON%" -m pip install --upgrade pip
    if errorlevel 1 exit /b 1
    "%PYTHON%" -m pip install -r requirements.txt
    if errorlevel 1 exit /b 1
    type nul > "%DEPENDENCIES_MARKER%"
)

if defined FOREGROUND goto run_foreground

rem Already running: report and exit instead of starting a second instance.
"%PYTHON%" -m app.service_control status >nul 2>&1
if not errorlevel 1 (
    "%PYTHON%" -m app.service_control status
    echo To restart, run stop.bat first.
    exit /b 0
)

rem Start in background with a hidden console window; logs go to logs\gold-monitor.log.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath $env:PYTHON -ArgumentList '-m','app.main' -WorkingDirectory (Get-Location).Path -WindowStyle Hidden"
if errorlevel 1 exit /b 1

"%PYTHON%" -m app.service_control status --wait 15
if errorlevel 1 (
    echo Startup failed. Check logs\gold-monitor.log, or run: run.bat --foreground
    exit /b 1
)
echo Stop with: stop.bat
exit /b 0

:run_foreground
"%PYTHON%" -m app.main
exit /b
