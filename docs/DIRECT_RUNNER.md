# 无 Agent 批量下载

[队列、磁盘保护和后台服务](OPERATIONS.md)

[Linux 部署和历史路径迁移](LINUX.md) · 下文旧缓存位置仅适用于未设置 `IMAGE_DATA_ROOT` 的环境。

首次安装见[运行手册](project/RUNNING.md)。切换关键词可能归档旧缓存。下方各行是独立示例，请按需选择。使用 `--site loc` 时默认目标仍为 10 张，直接运行专用脚本的默认目标为 10,000 张。

在项目根目录用虚拟环境运行。不需要模型 API Key。默认显示浏览器，目标是缓存中累计 10 张图片。

```powershell
.\.venv\Scripts\python.exe direct_runner.py --list-sites
.\.venv\Scripts\python.exe direct_runner.py --site huntington --keyword buddha --target 10
.\.venv\Scripts\python.exe direct_runner.py --site huntington --keyword buddha --all
.\.venv\Scripts\python.exe direct_runner.py --site idp --keyword monastery --target 100
.\.venv\Scripts\python.exe direct_runner.py --site kyohaku --keyword buddhist --target 100
.\.venv\Scripts\python.exe direct_runner.py --site cadai --keyword 佛 --target 10
.\.venv\Scripts\python.exe direct_runner.py --site loc --keyword monastery --target 100
```

| 站点 | 每页 | 默认目录 | 支持 --all |
|---|---:|---|---|
| huntington | 25 | Huntington/Images/DirectCache | 是 |
| idp | 50 | idp/Images/DirectCache | 否 |
| kyohaku | 50 | kyohaku.go/Images/DirectCache | 否 |
| cadai | 30 | CADAI/Images/DirectCache | 否 |
| loc | 50 | loc/loc_new/Images/ImagesCache | 是 |

相同关键词再次运行自动续跑。提高 --target 可以继续追加。切换关键词或使用 --new-run 时，已识别的旧缓存会整体归档到同级目录。请用 --cache-dir 指定独立的下载目录，不要与其他程序共用。LOC 委托 [loc_runner.py](LOC_DIRECT.md)，沿用原有缓存与专用参数规则。

默认每批最多 4 个藏品，单张下载超时 300 秒。--batch-size 控制每批藏品数，--concurrency 控制同时下载的图片数。IDP 适配器自身默认每批上限 4。各站点沿用自身的每藏品图片设置。--all 遍历到确认的末页，LOC 仍按每条选择首选图片。

默认结束时重命名并写入 image_catalog.sqlite3。--no-import 跳过整理和入库，--headless 隐藏浏览器。LOC 按页运行，支持 --headless，不接受 --no-import 和 --batch-size。

通用流程优先读取 `<站点>_direct_checkpoint.json`，按页和页内索引推进。若目标截断一个多图批次，扩大目标时会重新解析该批，按图片记录去重。无法确认页面或遇到重复页时会有限重试。每批最多尝试 `--retries` 次，默认 3 次。可查看 `<站点>_direct.log` 和 `<站点>_direct_summary.json`。退出码 0 表示达标或全部模式确认耗尽，2 表示未完成或整理失败。

## 更新项目总库

下载器只更新本目录的分库。所有下载停止后，从项目根目录运行 `python catalog_manager.py --build --merge --csv catalog_inventory.csv`。混站目录会被排除，请查看[盘点与合并规则](CATALOG_MANAGER.md)。如果使用了 `--no-import`，默认补建只处理超过 500 张的缺库目录。小样本可按[单目录说明](project/README_IMAGE_TOOL.md)处理。

## 接入新站点

增加站点时，先注册 SiteAdapter 和批量工具参数模型，再在 direct_runner.py 的 SITES 中填写适配器、页大小、目录和末页支持。只有能在 SearchPageResult.debug 中可靠返回 last_page 的适配器才启用 --all。
