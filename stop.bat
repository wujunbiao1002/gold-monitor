@echo off
setlocal

cd /d "%~dp0"

set "PYTHON=%CD%\.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo Missing .venv. The service has never been started with run.bat.
    exit /b 1
)

"%PYTHON%" -m app.service_control stop %*
endlocal
