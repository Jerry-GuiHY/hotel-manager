@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
cd /d "%ROOT%"
"%ROOT%\runtime\python\python.exe" -m app.server.run_server --root "%ROOT%" --foreground --open-browser
echo.
pause
