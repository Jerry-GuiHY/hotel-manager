@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not exist "%ROOT%\runtime\python\python.exe" (
    echo [错误] 运行环境缺失。
    pause
    exit /b 1
)
"%ROOT%\runtime\python\python.exe" "%ROOT%\app\server\stopper.py" --root "%ROOT%"
echo.
pause
