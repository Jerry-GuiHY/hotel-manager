# hotel-manager · 会议嘉宾与住宿管理系统

面向会务组的 Windows 单机工具。会务人员可以从 Excel 导入来宾名单，录入酒店和房间，按住宿意愿分房，现场签到并导出 Excel 或中文 PDF 报表。系统使用本机浏览器，完成环境安装后可离线运行。

**当前版本**　2.0.0-RC2（候选版） · SQLite 数据结构版本 8

## 从源码启动

准备 Windows 10/11 x64、PowerShell 7 和带 pip 的 Python 3.13 x64。下载并解压源码，在项目根目录打开 PowerShell 7，首次安装需要联网。

```powershell
.\scripts\prepare_runtime.ps1
.\启动系统.bat
```

如果系统默认 Python 版本不同，请在第一步使用 `-Python` 参数指定 Python 3.13 的 python.exe 完整路径。脚本会下载嵌入式 Python 3.13.7，按 [依赖清单](requirements.txt) 校验并安装 Windows x64 的依赖。已备齐嵌入式 ZIP 和全部 wheel 文件时，可将它们放入 `wheels/`，执行 `.\scripts\prepare_runtime.ps1 -Offline`。

浏览器会自动打开本地页面。以后双击 **启动系统.bat** 即可。退出时运行 **停止系统.bat**，遇到启动问题可用 **诊断模式.bat** 查看输出。

## 第一次安排住宿

1. 在「系统管理 → 会议管理」新建会议，设置会期和住宿日期。
2. 在「数据录入 → 人员信息录入」导入 Excel，核对字段映射、重复人员和住宿意愿。
3. 在「房型与房源录入」登记酒店、房型、房号和可用日期。
4. 在「总览 → 房源与分房」生成分房建议，核对合住和锁定要求后确认。
5. 在「现场总览」办理签到、跟进待办，在「报表导出」核对并导出结果。

![演示会议的房型和房源录入页](docs/界面截图/05-房型与房源录入.png)

## 数据与备份

首次运行会自动创建本地 `data/` 目录和空白数据库。需要修改端口或数据位置时，可复制 [config.example.json](config.example.json) 为 `config.json`，再编辑副本。默认端口为 8765。

仓库不包含业务数据库、附件、导入名单、导出报表或备份。请使用系统的备份功能单独保存业务数据，换机前核对备份。自定义数据目录建议放在仓库之外。公开问题反馈时，请遮盖来宾姓名、联系方式、房号等信息。

## 开发与测试

后端使用 FastAPI、SQLite 和 OR-Tools，前端使用原生 JavaScript 与 CSS。数据库迁移位于 `app/server/migrations/`。中文 PDF 使用随附的 [Noto Sans SC 字体及许可](app/server/assets/fonts/OFL.txt)。

准备好运行环境后，在根目录执行以下命令。

```powershell
.\runtime\python\python.exe -B -m unittest discover -s tests -q
```

停止服务后可运行 `.\scripts\build_portable.ps1 -Mode blank` 生成空白便携包。部分历史验证脚本需要另行准备样本或阶段报告。请在独立测试目录中运行会写入演示数据的脚本。

## 文档

- [用户操作手册](docs/用户操作手册.md)
- [RC2 功能目录对照表](docs/功能目录对照表.md)
- [RC2 回归测试报告](docs/回归测试报告.md)
- [开发需求说明 V1.6](docs/开发需求说明.md)（原始需求，当前功能以 RC2 手册为准）
