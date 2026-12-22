# 便携性验证：复制到中文+空格路径、清空 Python 相关环境变量、启动、自检、停止
# 用法：pwsh -File scripts\verify_portable.ps1 -Package "dist\住宿安排系统_便携版_空白"
param(
    [Parameter(Mandatory = $true)][string]$Package,
    [int]$Port = 8899,
    [switch]$KeepCopy
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$pkgPath = if (Test-Path $Package) { (Resolve-Path $Package).Path } else { throw "找不到包目录：$Package" }
$programDir = Join-Path $pkgPath "程序"
$python = Join-Path $programDir "runtime\python\python.exe"
if (-not (Test-Path $python)) { throw "包结构不完整：缺少 $python" }

$results = [ordered]@{}
function Report($name, $ok, $detail) {
    $script:results[$name] = @{ ok = $ok; detail = $detail }
    $mark = if ($ok) { "PASS" } else { "FAIL" }
    Write-Host ("[{0}] {1} — {2}" -f $mark, $name, $detail)
}

# 1. 复制到含中文与空格的路径（模拟改名/换路径/换盘符）
$stamp = Get-Date -Format "HHmmss"
$sandbox = Join-Path $env:TEMP "便携验证_$stamp"
$dest = Join-Path $sandbox "会议 系统 (副本)"
New-Item -ItemType Directory -Force -Path $sandbox | Out-Null
Write-Host "复制到：$dest"
Copy-Item -LiteralPath $pkgPath -Destination $dest -Recurse

# 2. 隔离环境变量
$oldPath = $env:PATH
$oldPythonPath = $env:PYTHONPATH
$oldPythonHome = $env:PYTHONHOME
$env:PATH = "C:\Windows\System32;C:\Windows"
$env:PYTHONPATH = ""
$env:PYTHONHOME = ""
$proc = $null

try {
    $programCopy = Join-Path $dest "程序"
    $dataCopy = Join-Path $dest "数据"
    $pythonCopy = Join-Path $programCopy "runtime\python\python.exe"

    # 3. 启动
    $stdout = Join-Path $sandbox "stdout.txt"
    $stderr = Join-Path $sandbox "stderr.txt"
    $proc = Start-Process -FilePath $pythonCopy `
        -ArgumentList @("-m", "app.server.run_server", "--root", "`"$programCopy`"", "--port", "$Port", "--foreground") `
        -WorkingDirectory $programCopy -RedirectStandardOutput $stdout -RedirectStandardError $stderr `
        -PassThru -WindowStyle Hidden

    # 4. 等待就绪（端口可能顺延，从 server.json 读取实际端口）
    $instanceFile = Join-Path $dataCopy "instance\server.json"
    $health = $null
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $deadline) {
        if (Test-Path $instanceFile) {
            try { $info = Get-Content -LiteralPath $instanceFile -Raw | ConvertFrom-Json } catch { $info = $null }
            if ($info -and $info.port) {
                try {
                    $health = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/api/system/health" -f $info.port) -TimeoutSec 3
                    break
                } catch { }
            }
        }
        if ($proc.HasExited) { break }
        Start-Sleep -Milliseconds 500
    }

    if (-not $health) {
        $errText = if (Test-Path $stderr) { Get-Content -LiteralPath $stderr -Raw } else { "" }
        Report "解压后启动" $false "启动失败。stderr：$errText"
        throw "启动失败"
    }
    Report "解压后启动（无系统 Python）" ($health.status -eq "ok") "端口 $($health.port)，程序版本 $($health.app_version)，结构版本 $($health.schema_version)"

    # 5. 数据目录是否落在包内（相对解析正确）
    $expectedData = (Resolve-Path $dataCopy).Path
    $actualData = (Resolve-Path $health.data_dir).Path
    Report "数据目录相对解析" ($actualData -eq $expectedData) "期望 $expectedData；实际 $actualData"

    $dbFile = Join-Path $dataCopy "app.db"
    Report "数据库自动创建" (Test-Path $dbFile) $dbFile

    # 6. 自检（运行时隔离 / 分房 / 中文 PDF）
    $diag = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/api/system/diagnostics" -f $health.port) -TimeoutSec 60
    Report "系统自检（分房+中文PDF）" $diag.ok (($diag.items | ForEach-Object { "{0}:{1}" -f $_.name, $(if ($_.ok) { "OK" } else { "FAIL" }) }) -join "；")

    # 7. 绝对路径扫描（源码/配置/脚本）
    $patterns = @("D:\Desktop", "C:\Users\$env:USERNAME")
    $files = Get-ChildItem -LiteralPath (Join-Path $programCopy "app") -Recurse -File |
        Where-Object { $_.Extension -in ".py", ".html", ".js", ".css", ".sql", ".json", ".bat" }
    $files += Get-Item (Join-Path $programCopy "config.json"), (Join-Path $programCopy "VERSION.json")
    $hits = @()
    foreach ($file in $files) {
        $text = Get-Content -LiteralPath $file.FullName -Raw -Encoding utf8 -ErrorAction SilentlyContinue
        foreach ($pattern in $patterns) {
            if ($text -and $text.Contains($pattern)) { $hits += "$($file.Name) → $pattern" }
        }
    }
    Report "开发机绝对路径扫描" ($hits.Count -eq 0) $(if ($hits.Count -eq 0) { "0 命中" } else { $hits -join "；" })

    # 8. 安全停止
    & $pythonCopy (Join-Path $programCopy "app\server\stopper.py") --root $programCopy | Out-Null
    Start-Sleep -Seconds 1
    Report "一键安全停止" (-not (Get-Process -Id $proc.Id -ErrorAction SilentlyContinue)) "pid $($proc.Id) 已退出"
}
finally {
    if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    $env:PATH = $oldPath
    $env:PYTHONPATH = $oldPythonPath
    $env:PYTHONHOME = $oldPythonHome
    if (-not $KeepCopy -and (Test-Path $sandbox)) { Remove-Item -LiteralPath $sandbox -Recurse -Force -ErrorAction SilentlyContinue }
}

$failed = @($results.GetEnumerator() | Where-Object { -not $_.Value.ok })
Write-Host ""
if ($failed.Count -eq 0) {
    Write-Host "便携性验证全部通过。" -ForegroundColor Green
    exit 0
}
Write-Host ("便携性验证失败 {0} 项。" -f $failed.Count) -ForegroundColor Red
exit 1
