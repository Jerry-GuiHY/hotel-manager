# 打包便携运行包（完整包 / 空白包）
# 用法：pwsh -File scripts\build_portable.ps1 -Mode blank
#       pwsh -File scripts\build_portable.ps1 -Mode full
param(
    [ValidateSet("blank", "full")]
    [string]$Mode = "blank",
    [string]$OutRoot = "",
    [switch]$NoZip
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $OutRoot) { $OutRoot = Join-Path $root "dist" }

# 1. 前置检查：运行中的实例不允许打包（避免复制到不一致的数据库）
$instanceFile = Join-Path $root "data\instance\server.json"
if (Test-Path $instanceFile) {
    $info = Get-Content -LiteralPath $instanceFile -Raw | ConvertFrom-Json
    $alive = Get-Process -Id $info.pid -ErrorAction SilentlyContinue
    if ($alive) { throw "检测到服务仍在运行（pid=$($info.pid)），请先执行 停止系统.bat 再打包。" }
}

# 2. 依赖清单与校验值
$lockLines = @("# 依赖版本锁定清单", "# 生成时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')", "# 平台：win_amd64 / cp313", "")
Get-ChildItem -LiteralPath (Join-Path $root "wheels") -Filter "*.whl" | Sort-Object Name | ForEach-Object {
    $hash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLower()
    $lockLines += "$($_.Name)  sha256:$hash"
}
Set-Content -LiteralPath (Join-Path $root "wheels\requirements.lock.txt") -Value ($lockLines -join "`r`n") -Encoding utf8

# 3. 组装目录
$stamp = Get-Date -Format "yyyyMMdd"
$name = if ($Mode -eq "full") { "住宿安排系统_便携版_完整_$stamp" } else { "住宿安排系统_便携版_空白" }
$dest = Join-Path $OutRoot $name
if (Test-Path $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
$programDir = Join-Path $dest "程序"
$dataDir = Join-Path $dest "数据"
New-Item -ItemType Directory -Force -Path $programDir, $dataDir | Out-Null

Write-Host "组装程序目录 …"
Copy-Item -LiteralPath (Join-Path $root "app") -Destination (Join-Path $programDir "app") -Recurse
Get-ChildItem -LiteralPath (Join-Path $programDir "app") -Recurse -Directory -Filter "__pycache__" |
    Remove-Item -Recurse -Force
Copy-Item -LiteralPath (Join-Path $root "runtime") -Destination (Join-Path $programDir "runtime") -Recurse
foreach ($bat in @("启动系统.bat", "停止系统.bat", "诊断模式.bat")) {
    Copy-Item -LiteralPath (Join-Path $root $bat) -Destination (Join-Path $programDir $bat)
}
Copy-Item -LiteralPath (Join-Path $root "VERSION.json") -Destination (Join-Path $programDir "VERSION.json")

# 4. 配置：数据目录指向包内 数据\（相对程序根目录）
$config = [ordered]@{
    port = 8765
    data_dir = "..\数据"
    operator = @{ name = ""; role = "" }
    backup = @{ keep_auto = 30 }
    ui = @{ page_size = 50 }
}
$config | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $programDir "config.json") -Encoding utf8

# 5. 数据目录
if ($Mode -eq "full") {
    Write-Host "复制业务数据 …"
    Get-ChildItem -LiteralPath (Join-Path $root "data") -Force | Where-Object { $_.Name -ne "instance" } | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $dataDir -Recurse -Force
    }
    # 复制前确保 WAL 已合并，避免只拷部分日志
    $db = Join-Path $dataDir "app.db"
    if (Test-Path $db) {
        & (Join-Path $programDir "runtime\python\python.exe") -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute('PRAGMA wal_checkpoint(TRUNCATE)'); c.close()" $db
    }
} else {
    New-Item -ItemType Directory -Force -Path (Join-Path $dataDir "logs"), (Join-Path $dataDir "backups") | Out-Null
    # 空白包由首次启动自动建库；这里只放入说明文件，确保不含任何个人信息
    "此目录存放数据库、附件、导入原始文件与备份，请勿删除。" | Set-Content -LiteralPath (Join-Path $dataDir "数据说明.txt") -Encoding utf8
}

# 6. 使用说明
$readme = @"
会议嘉宾与住宿管理系统 · 便携版（$(if ($Mode -eq 'full') { '完整包' } else { '空白包' })）

一、启动
  双击「程序\启动系统.bat」，稍候浏览器自动打开（默认 http://127.0.0.1:8765）。
  不需要安装 Python / Node.js / SQLite，也不需要管理员权限。

二、停止
  双击「程序\停止系统.bat」，等待提示"已停止"后再关闭窗口。

三、数据位置
  数据存放在「数据\」目录（app.db、attachments、imports、backups）。
  可在「程序\config.json」中修改 data_dir（支持相对路径与绝对路径、任意盘符）。

四、迁移
  整个文件夹复制到新电脑任意位置即可继续使用；也可只复制「数据\」到新程序包旁。

五、排障
  双击「程序\诊断模式.bat」查看控制台输出；日志在「数据\logs\server.log」。

六、升级
  替换「程序\」目录，保留「数据\」目录；启动时自动检查结构版本，升级前自动备份到「数据\backups」。
"@
Set-Content -LiteralPath (Join-Path $dest "使用说明.txt") -Value $readme -Encoding utf8

# 7. 绝对路径扫描（只扫源码/配置/脚本，不扫第三方运行时）
Write-Host "扫描开发机绝对路径 …"
$patterns = @("D:\Desktop", "C:\Users\$env:USERNAME")
$scanFiles = Get-ChildItem -LiteralPath (Join-Path $programDir "app") -Recurse -File |
    Where-Object { $_.Extension -in ".py", ".html", ".js", ".css", ".sql", ".json", ".bat" }
$scanFiles += Get-Item (Join-Path $programDir "config.json"), (Join-Path $programDir "VERSION.json")
$hits = @()
foreach ($file in $scanFiles) {
    $text = Get-Content -LiteralPath $file.FullName -Raw -Encoding utf8 -ErrorAction SilentlyContinue
    foreach ($pattern in $patterns) {
        if ($text -and $text.Contains($pattern)) { $hits += "$($file.FullName) → $pattern" }
    }
}
if ($hits.Count -gt 0) {
    throw "发现开发机绝对路径，禁止打包：`n$($hits -join "`n")"
}

# 8. 压缩
if (-not $NoZip) {
    $zipPath = "$dest.zip"
    if (Test-Path $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    Write-Host "压缩为 $zipPath …"
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($dest, $zipPath, [System.IO.Compression.CompressionLevel]::Optimal, $false)
    Write-Host ("完成：{0}（{1:N1} MB）" -f $zipPath, ((Get-Item $zipPath).Length / 1MB))
} else {
    Write-Host "完成：$dest"
}
