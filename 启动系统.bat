@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not exist "%ROOT%\runtime\python\pythonw.exe" (
    echo [错误] 运行环境缺失，请重新解压完整的运行包。
    pause
    exit /b 1
)
start "" "%ROOT%\runtime\python\pythonw.exe" "%ROOT%\app\server\launcher.py" --root "%ROOT%"
exit /b 0
