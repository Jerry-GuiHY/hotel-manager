# Windows x64 / PowerShell 7 / CPython 3.13 x64 with pip
[CmdletBinding()]
param(
    [string]$Python = "python",
    [switch]$Offline
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $root "runtime"
$dest = Join-Path $runtime "python"
$cache = Join-Path $root "wheels"
$zip = Join-Path $cache "python-3.13.7-embed-amd64.zip"
$req = Join-Path $root "requirements.txt"

if (Test-Path -LiteralPath $dest) {
    throw "运行时目录已存在。请先停止系统、移走旧的 runtime\python，或使用新目录。"
}
& $Python -c "import sys, platform, pip; sys.exit(0 if sys.version_info[:2] == (3,13) and sys.platform == 'win32' and platform.machine().lower() == 'amd64' and sys.maxsize > 2**32 else 1)"
if ($LASTEXITCODE -ne 0) { throw "需要 Windows x64 的 Python 3.13 和 pip，请用 -Python 指定解释器路径。" }
New-Item -ItemType Directory -Force -Path $cache,$runtime | Out-Null
if (-not (Test-Path -LiteralPath $zip)) {
    if ($Offline) { throw "缺少 $zip" }
    $download = "$zip.$([guid]::NewGuid()).part"
    Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.13.7/python-3.13.7-embed-amd64.zip" -OutFile $download -TimeoutSec 180
    Move-Item -LiteralPath $download -Destination $zip
}
$flags = @("--only-binary=:all:", "--require-hashes", "--no-deps", "-r", $req)
if (-not $Offline) {
    & $Python -m pip download --dest $cache --find-links $cache @flags
    if ($LASTEXITCODE -ne 0) { throw "下载锁定版本失败，请检查网络和 pip 源。" }
}
$work = Join-Path $runtime ("build-" + [guid]::NewGuid())
Expand-Archive -LiteralPath $zip -DestinationPath $work
@("python313.zip", ".", "Lib\site-packages", "..\..", "import site") | Set-Content -LiteralPath (Join-Path $work "python313._pth") -Encoding ascii
& $Python -m pip install --no-index --find-links $cache --target (Join-Path $work "Lib\site-packages") --no-warn-script-location @flags
if ($LASTEXITCODE -ne 0) { throw "安装失败，请检查 wheels 缓存。临时目录为 $work" }
& (Join-Path $work "python.exe") -B -c "import fastapi,uvicorn,pydantic,python_multipart,openpyxl,reportlab,cryptography,httpx; from ortools.sat.python import cp_model; from app.server.main import create_app"
if ($LASTEXITCODE -ne 0) { throw "依赖验证失败。临时目录为 $work" }
Rename-Item -LiteralPath $work -NewName "python"
Write-Host "运行环境已就绪。请双击启动系统.bat。"
