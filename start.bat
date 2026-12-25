@echo off
rem Pure-ASCII start script (encoding-safe in any codepage)
rem Starts the server in background (no console window dependency),
rem opens the browser, and exits immediately.
cd /d "%~dp0"
title Yishu - Ebook Translator

rem Locate Python
set "PY=C:\py\python.exe"
set "PYW=C:\py\pythonw.exe"
if not exist "%PY%" (
    where python >nul 2>nul && set "PY=python"
)
if not exist "%PY%" (
    echo [ERROR] Python not found. Install Python 3.10+ or edit PY path in start.bat
    pause
    exit /b 1
)

rem Auto-install missing dependencies
"%PY%" -c "import fastapi, uvicorn, bs4, httpx, yaml, fitz" >nul 2>nul
if errorlevel 1 (
    echo First run: installing dependencies...
    "%PY%" -m pip install -r requirements.txt
)

rem Read port (get_port.py avoids batch quoting issues)
set "PORT=8765"
for /f "delims=" %%p in ('"%PY%" get_port.py') do set "PORT=%%p"

rem If service already running, just open the browser
"%PY%" -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:%PORT%',timeout=2)" >nul 2>nul
if not errorlevel 1 goto already_running

rem Start server in background (independent of this console window)
echo Starting service on port %PORT% ...
powershell -NoProfile -Command "Start-Process '%PYW%' -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','%PORT%' -WorkingDirectory '%~dp0' -RedirectStandardOutput '%~dp0server.log' -RedirectStandardError '%~dp0server.err.log' -WindowStyle Hidden"

rem Wait for service to be ready (max 60s)
set "READY="
for /l %%i in (1,1,60) do (
    "%PY%" -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:%PORT%',timeout=1)" >nul 2>nul
    if not errorlevel 1 (
        set "READY=1"
        goto ready
    )
    timeout /t 1 /nobreak >nul
)

:ready
if "%READY%"=="1" (
    echo Service started.
) else (
    echo [WARN] Service did not respond in time. Check server.log
)
start "" "http://127.0.0.1:%PORT%"
exit /b 0

:already_running
echo Service already running, opening interface...
start "" "http://127.0.0.1:%PORT%"
exit /b 0
