# 安装、迁移与首次运行

[Linux 部署和历史路径迁移](../LINUX.md) · 下文旧缓存位置仅适用于未设置 `IMAGE_DATA_ROOT` 的环境。

本手册面向本地图片数据库项目。所有命令都从包含 `direct_runner.py` 和 `catalog_manager.py` 的项目根目录执行。已有可用虚拟环境时直接跳到第二节。

## 1. 准备环境

Windows 推荐 Python 3.12 和 PowerShell。项目的下载、目录检查和归档代码会调用 Python 3.12 新增的 `Path.is_junction()`。下载时需要可用的 Chrome 或 Chromium，仅管理本地数据库无需浏览器或模型服务。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

本仓库包含修改过的 `browser_use/`。安装时使用项目根目录的 `pyproject.toml`。如果需要设置浏览器可执行文件，可配置 `BROWSER_USE_CHROME_EXECUTABLE`。不要在迁移时复制旧机器的虚拟环境或覆盖已有的 `.env`。

## 2. 确认入口和数据范围

```powershell
.\.venv\Scripts\python.exe direct_runner.py --list-sites
.\.venv\Scripts\python.exe catalog_manager.py --help
.\.venv\Scripts\python.exe catalog_manager.py --csv catalog_inventory.csv
```

第三条命令会写出或更新 CSV，图片和数据库保持不变。扫描范围默认是项目目录，包含历史备份、文档插图等文件。只想盘点外部数据时可加 `--root "D:\Pictures\Archive"`。使用 `--merge` 时总库也会写入这个根目录。

## 3. 小批验证

```powershell
.\.venv\Scripts\python.exe direct_runner.py --site huntington --keyword buddha --target 2 --cache-dir .\Huntington\Images\FirstRun
```

选用一个独立目录。先确认图片能够打开，检查 `image_record.jsonl` 的详情页、元数据和文件路径，再检查 `huntington_direct_summary.json` 的实际数量与 `postprocess_ok`。同一命令把目标提高到 3 即可验证续跑。两次运行都要保留相同的 `--cache-dir`。

只在需要 Agent 或探索新网站时配置 `OPENAI_API_KEY` 和 `OPENAI_BASE_URL`。核对 `worker.py` 中选择的模型是否可用，再运行 `.\.venv\Scripts\python.exe runner.py`。切换入口时保留各自的缓存和断点。LOC 两个无 Agent 入口共用专用流程，默认目录也与 Agent 的 LOC 目录重合，请勿并行使用。

## 4. 迁移已有图库

1. 先停止下载并关闭数据库查看器，备份完整图片目录、JSONL、分库、断点和来源清单。只复制总库会遗漏图片原件。SQLite 仍有 WAL 文件时请使用一致的数据库备份。
2. 在新位置先运行盘点。检查文件缺失和旧路径列，确认 CSV 中的未知来源，尤其注意同一文件夹出现多个站点的情况。
3. 运行 `.\.venv\Scripts\python.exe catalog_manager.py --build --merge`。总库按当前分库所在目录重新定位图片。该操作不会改写旧分库或 JSONL 里的历史绝对路径。
4. 按[查询示例](../CATALOG_MANAGER.md)检查主表、来源和重复组。抽查图片能否从 `file_path` 打开。若需重读文件验证内容，使用 `--merge --verify`。

## 5. 常见问题

| 现象 | 首先检查 |
|---|---|
| 终端提示编码错误 | 使用 UTF-8 环境变量或在 Python 命令中加 `-X utf8` |
| 没有新增图片 | 查看日志、摘要、累计目标、重复记录和站点页面。遇到人工验证请在浏览器中完成 |
| 无法续跑 | 确认站点、关键词、缓存路径、页大小和占用进程。不要直接清空断点 |
| 图片存在但总库里查不到 | 先检查分库，再检查混站排除、缺失文件和是否重新合并 |
| 需要修改文件名 | 先用[单目录整理工具](README_IMAGE_TOOL.md)预览映射 |

