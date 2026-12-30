# 图片采集与数据库工作流

从[项目首页](README.md)选择入口。本页说明程序如何决定下一批下载什么，以及图片和元数据如何进入总库。

## 1. 从搜索到可检索的图片

```text
direct_runner.py ── 通用循环或 loc_runner.py ──┐
runner.py ── worker.py ── 站点批量工具 ────────┤
                                             ▼
                       SiteAdapter + core/batch_download.py
                                             │
                     图片文件 + image_record.jsonl + 进度文件
                                             │
                           scripts/prefix_images_and_import.py
                                             │
                         每个目录的 image_catalog.sqlite3
                                             │
                              catalog_manager.py --merge
                                             ▼
                                image_master.sqlite3
```

下载、整理和合并是三个独立步骤。下载中断后先检查 JSONL 和断点。图片已下载但没有进入查询结果时，再检查分库和总库的更新时间。

## 2. 入口如何决定下一步

### 无 Agent 通用入口

`direct_runner.py` 读取站点简称、关键词和目标，从 `SITES` 选择适配器。它直接调用批量编排器，使用已注册的工具参数模型，不启动 Agent，也不渲染任务模板。各站点每页条数和缓存目录见[无 Agent 下载说明](docs/DIRECT_RUNNER.md)。

以 Huntington 为例，一页固定 25 个藏品，默认一批最多处理 4 个。目标为 10 张时，若每条恰好新增一张，前三批会处理 4、4、2 条。若有重复或一件藏品有多张图片，下载数量与处理条数可以不同。页内索引按处理过的藏品数推进。

- `prepare()` 检查目录和来源，优先使用专用断点。缺少专用断点时可以从匹配的站点进度初始化。
- `batch()` 核对关键词、页码和每页条数。连续两页首条相同会触发有限重试，避免反复处理同一页。
- `sync_page()` 让共享页队列与专用断点一致。即使一批全部重复，仍可继续检查本页剩余条目。
- `advance()` 在本页处理完后推进页码。若目标截断多图批次，保留该批起点，提高目标时按已保存记录去重。
- `--all` 依赖可靠的末页证据。目前只开放给 Huntington 和 LOC。Huntington 使用逐批更新的临时数量预算，最终结果以专用摘要为准。

### LOC 专用入口

`direct_runner.py --site loc` 转交 `loc_runner.py`。LOC 按页处理，优先选择 TIFF，记录失败页并支持补试。提高目标时可能重新检查上次所在页。两个入口的默认目标不同，建议显式传入 `--target` 或 `--all`。详见 [LOC 说明](docs/LOC_DIRECT.md)。

### Agent 模式

`runner.py` 从菜单或完整 URL 确定站点。`configure_before_run()` 准备搜索配置和缓存，`scripts/render_task.py` 使用 `configs/templates/task_template.md` 渲染 `runtime/tasks/task.md`。监工通过 `auto_run_until_target()` 调度多个 `worker.py` 子进程。

`worker.py` 在续跑时构造断点上下文，按站点执行 `run_site_resume_preflight()`，再由 Agent 调用导航、下载和校验工具。达到目标、连续无新增、轮数限制、用户停止等条件都可能结束监工。设置 `RUN_ONCE = 1` 只运行一轮。结束时检查下载和整理是否都成功。

新增站点由探索流程保存网页样本和决策，生成草稿、校验、安装并检查导入。查看 `generated/<host>/adapter/SITE_CONFIG.json` 的状态。Agent 站点就绪后，还要单独接入通用下载入口。

## 3. 共享下载逻辑

| 模块 | 负责的工作 |
|---|---|
| `adapters/base.py` | 定义搜索 URL、页码解析、列表提取和图片解析接口 |
| `adapters/registry.py` | 解析配置站点和结果页 URL。已知站点应检查站点标识与域名是否一致 |
| `adapters/idp.py`、`adapters/iiif.py` | 从 IIIF manifest 解析图片，识别同图的不同尺寸 |
| `adapters/huntington.py` | 按 ObjectID 提取详情页公开 JPEG、馆藏字段和版权信息 |
| `sites/`、`tool_actions/` | 定义每站点参数模型、下载提示、导航和批量动作 |
| `core/batch_download.py` | 按剩余目标和站点上限切片，解析详情，过滤已知 URL，调度下载，提交记录 |
| `core/concurrent_download.py` | 控制下载并发、超时和请求间隔 |
| `core/tools_registry.py` | 设置运行路径、记录图片、计算去重索引和校验结果 |
| `core/idp_page_progress.py` | 维护多个站点的页队列和统计 |
| `core/direct_common.py` | 为两个无 Agent 入口提供归档、路径更新、原子保存和日志功能 |

站点的 `images_per_item` 控制单件藏品的图片选择。IDP 和 Huntington 默认 0，表示保留解析到的全部候选大图。LOC 默认取一张。并发数只影响同时传输的图片数。

## 4. 排查断点和数据缺口

| 文件 | 查看什么 |
|---|---|
| `run.lock` | 当前目录的占用进程。同一目录不要并行启动下载或维护 |
| `image_record.jsonl` | 成功保存的图片、来源网址、藏品标识、标题、元数据和哈希 |
| `<site>_direct_checkpoint.json` | 无 Agent 续跑位置，LOC 记录页，通用入口另记页内索引 |
| `<site>_progress.json`、`<site>_page_progress.json` | 共享下载器的最近批次、下次建议、错误和页状态 |
| `<site>_direct.log`、`<site>_direct_summary.json` | 无 Agent 运行日志、结束原因和整理状态 |
| `loc_failed_pages.json` | LOC 尚待补试的页面 |
| `temple_photo_info.md` | 由记录整理的可读信息表，文件名可能与搜索词不同 |

如果任务已达标但 `postprocess_ok` 为 false，先核对记录和实际图片，再按[单目录整理说明](docs/project/README_IMAGE_TOOL.md)预览文件名。若使用了 `--no-import`，需另行建库。删掉断点可能导致重新检查旧页面。

## 5. 从分库到总库

1. 下载器默认调用 `scripts/prefix_images_and_import.py` 整理文件名和 JSONL，再由 `scripts/import_records_to_sqlite.py` 写入分库。文件名中的短哈希用于区分来源，完整 SHA-256 用于内容去重。
2. 下载停止后，运行 `python catalog_manager.py --csv catalog_inventory.csv`。核对混站、来源未知、临时图和旧路径。来源不明的目录仍需人工检查。
3. 运行 `python catalog_manager.py --build --merge`。补建仅处理超过阈值的缺库目录。合并读取有图片的合格分库，按当前路径定位文件，跳过临时、缺失或大小不符的记录。混站目录整夹排除。
4. 从总库的 `images` 查询唯一图片，用 `image_sources` 追溯分库，使用 `duplicates` 核对跨库重复。图片本体仍在各目录，合并不会物理删除重复文件。

总库是可重新生成的快照。移动目录、补录或清理之后要重新合并。详见[数据库维护与 SQL 查询](docs/CATALOG_MANAGER.md)。
