@echo off
rem Stop the Yishu translator service (kill process listening on the port)
cd /d "%~dp0"
set "PY=C:\py\python.exe"
if not exist "%PY%" (
    where python >nul 2>nul && set "PY=python"
)
set "PORT=8765"
for /f "delims=" %%p in ('"%PY%" get_port.py') do set "PORT=%%p"

echo Stopping service on port %PORT% ...
set "KILLED="
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":%PORT%" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%p >nul 2>nul
    set "KILLED=1"
)
if "%KILLED%"=="1" (
    echo Service stopped.
) else (
    echo No service running on port %PORT%.
)
exit /b 0
