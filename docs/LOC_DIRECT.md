# LOC 专用入口（无需大模型）

[Linux 部署和历史路径迁移](LINUX.md) · 下文旧缓存位置仅适用于未设置 `IMAGE_DATA_ROOT` 的环境。

通过 [通用入口](DIRECT_RUNNER.md) 传入 `--site loc` 也会启动本脚本。两个命令使用同一套断点和默认缓存。直接运行 `loc_runner.py` 默认累计 10,000 张，借助 `direct_runner.py` 启动默认累计 10 张。建议显式指定目标，避免无意间开始长任务。

归档或更新分库后，停止下载再运行 `python catalog_manager.py --merge` 更新总库。若 LOC 目录曾与其他站点共用，先按[目录管理说明](CATALOG_MANAGER.md)检查来源。目录名称不能证明藏品来自 LOC。

在项目根目录运行：

```powershell
uv run --no-sync python loc_runner.py --keyword "monastery" --target 10000
```

不创建 Agent、不实例化模型客户端、不需要 OPENAI_API_KEY。复用浏览器/CDP、LOC
适配器、TIFF 优先选择、批量下载、JSONL/hash 去重和最终整理入库脚本。

默认使用 `loc/loc_new/Images/ImagesCache`。相同关键词自动续跑，页大小必须保持一致。
更换 `--keyword` 时，自动把旧缓存归档到同级的旧关键词目录，再新建 ImagesCache；
同名归档已存在时附加时间和编号，绝不覆盖。JSONL 和 SQLite 图片路径随归档更新。
旧缓存缺少可识别关键词的进度时不会猜测归档名；可手动指定独立的 `--cache-dir`。
归档前需停止占用该缓存的下载进程，并关闭打开该目录数据库的应用。
不要同时运行旧监工和新入口操作同一缓存。旧 JPG 不会自动升级为 TIFF。

下载关键词的全部搜索结果：

```powershell
uv run --no-sync python loc_runner.py --keyword "buddhist" --all
```

`--all` 与 `--target` 互斥；既不设置则仍默认目标 10000 张。
全部模式遍历搜索结果所有 item，每个 item 仍选择一个首选图片版本（TIFF 优先），
不是把同一张图的每种格式或多页藏品的所有内页重复下载。
只有确认末页才标记 results_exhausted；遇到下载失败仍保留断点，可用相同命令续跑。

## Cloudflare

读取项目 `.env` 中的 `BROWSER_USE_SCRAPLING_PYTHON`，指向已经安装
Scrapling/Patchright 的 Python 解释器。检测挑战后调用现有 `scripts/solve_cf_attached.py`，
附着到当前浏览器，并独立确认页面恢复。自动处理不是放行保证；失败后默认等待人工
180 秒，再保留当前页并有限重试。`--manual-wait 0` 可关闭人工等待。

支持已有 `BROWSER_USE_CHROME_EXECUTABLE`、`BROWSER_USE_CHROME_USER_DATA_DIR`、
`BROWSER_USE_CHROME_PROFILE_DIRECTORY` 和 `BROWSER_USE_PROXY_SERVER/USERNAME/PASSWORD`。
默认使用缓存目录内的独立持久浏览器 profile。指定已有 Chrome profile 时先关闭占用它的浏览器。
本入口不运行旧监工的 Cookie 预取流程，直接处理当前 LOC 页面。

## 进度和结束

- `loc_direct.log`：完整终端日志，UTF-8 编码、追加写入，包含标准输出、错误输出、
  Scrapling 和最终整理/SQLite 子进程输出，以及每次运行起止时间和退出码。
  默认位于缓存目录，无需使用 `Tee-Object`；指定 `--cache-dir` 时日志随缓存目录保存。

- `loc_direct_checkpoint.json`：关键词、页大小和下一次需要检查的页。
- `image_record.jsonl`：下载事实记录；每张保存后立即记录。
- `loc_direct_summary.json`：实际数量、结束原因及最终整理是否成功。
- `loc_failed_pages.json`：单页重试后仍失败的页面及逐项错误；继续后续页，避免一项坏图卡住整个搜索。
  全部结果遍历完后再次运行相同命令，会补试失败页；仍有失败时结果为
  `results_exhausted_with_errors`，退出码为 2，不会宣称全部成功。
- 达到目标时保留当前页，之后提高目标仍能继续处理该页。
- 确认最后一页后以 `results_exhausted` 结束，不凑数、不跳站。
- 页面结构异常、提取为空或验证失败时保留断点；默认每页重试 3 次。
- 结束后关闭浏览器，再执行前缀整理、文件名序号移除、SQLite 导入及信息表重建。
- 退出码 0 表示达到数量目标，或全部模式确认结果耗尽，且收尾成功；2 表示未完成或收尾失败。强杀进程不能保证收尾。

TIFF 较大，默认单文件下载超时 300 秒，可用 `--download-timeout 600` 调整。
全部参数：`uv run --no-sync python loc_runner.py --help`。

## loc_new 与主流程

保留 `loc/loc_new/` 的原有接口及独立适配器源码。主 Direct 入口和 loc_new 的 runner 默认使用 `adapters/loc.py`，选图优先 TIFF，其次按标注大小选择。直接导入 `loc.loc_new.adapters.loc` 的独立版本仍保留 v.jpg 优先逻辑。

```bash
python direct_runner.py --site loc --keyword monastery --target 10 --headless
python loc/loc_new/scripts/run_loc_scraper.py --keyword monastery --target 10 --render-only
```

第二条只预览 Agent 任务，输出到运行目录 tasks/loc_preview.md。去掉 --render-only 会显式选择 LOC 并按旧入口默认新开一轮。需要续跑时加 --resume。历史实验目录不参与运行。
