# 基于 Scrapling 的独立 IDP 图片爬虫实施规划

编写日期：2026-09-17。本文面向接手实现的新 Agent。

## 1. 目标与范围

在本目录构建一个完全独立于 browser-use 和大模型的 IDP 图片爬虫，以确定性的代码替代目前由 Agent 决定搜索、筛选、翻页和下载的流程。实现用户现有 IDP 任务的业务功能：交互配置关键词和目标数量、仅搜索有图片的条目、固定每页 50 条、按结果顺序提取藏品及图片、批量下载、去重、质量校验、立即最终命名、保存信息、断点续跑、失败重试、结果校验与 SQLite 查询。

路径说明（务必区分两个 Scrapling 目录）：

| 用途 | 路径 |
|---|---|
| 新爬虫项目根目录 | `D:\desktop\1\browser-use-main\Scrapling`，即本文所在目录 |
| 旧项目，仅作为迁移参考 | `D:\desktop\1\browser-use-main` |
| Scrapling 框架源码，仅用于研究接口 | `D:\desktop\1\Scrapling` |

**独立性的验收定义：**把新项目复制到任意其他目录，在全新虚拟环境安装其依赖后，可以运行所有离线测试并启动 IDP 爬虫；不能依赖旧项目的安装、目录、环境变量、全局注册器或运行中的浏览器。

必须遵守：

- 不导入 `browser_use`、旧项目 `tools_registry`、旧 `runner.py` / `worker.py`、旧 `adapters` 包。
- 不通过 `sys.path`、父目录 PYTHONPATH、绝对路径或 editable 安装偷偷依赖旧工程。
- 不依赖 LLM、OpenAI API Key、任务提示词或 Agent 工具注册器；新入口不读取 `task.md`。
- 使用 Scrapling 作为页面抓取/浏览器会话层。其底层 Playwright/Patchright 页面 API 可以正常使用，这不构成对 browser-use 的依赖。
- 图片流式下载可使用独立 aiohttp 池；“基于 Scrapling”不要求让浏览器打开每张图片。
- 不修改旧项目和框架仓库来实现新爬虫；可把必要代码复制到新项目再解耦、修复并测试。
- 默认不写入或清理旧 `Images/ImagesCache`；迁移历史数据必须使用显式导入功能。
- 第一版只做 IDP。多站点自动适配、GUI、自动生成适配器不在本次范围。

## 2. 已核实事实与未解决问题

### 2.1 当前业务基线

旧 `task_config.json` 在编写时为：站点 IDP，关键词 `temple`，目标 20000 张。它只是一次运行配置，不应成为新代码硬编码值。需要允许用户每次设置关键词、目标及续跑方式。

旧批量模式通常 `images_per_item=1`，意味着每个藏品固定选择一个主图，不是“每次重复调用都再挑一张还没下载的图”。也要支持显式配置每项多图。

### 2.2 已有日志和记录证明的问题

- 最新检查的页进度显示第 1 页执行 5 次，每次实际提取 24 个条目；页 2 仍 pending。Agent 把再次调用批量工具误认为已经翻页。
- 当时 63 条成功记录中，21 组具有相同藏品 URL；无重复的图片 URL / 文件 SHA-256，却存在同一图片的原图和中尺寸版。
- 实例：原图 `https://data.idp.bl.uk/image/iiif/3/6FA39984547448FB9DB69D9ACB5EE97D/full/max/0/default.jpg`，中尺寸图 `https://data.idp.bl.uk/mediaLib/5/i/n/ezizrci1fal2zj09fmnxl6/mid_6FA39984547448FB9DB69D9ACB5EE97D.jpg`。两者图片 ID 一致，但文件大小、字节哈希不同。
- 旧代码依靠 collection ID 推导 manifest URL，后续页曾大量 HTTP 404。该对应关系不能视为对所有条目成立；网页显示有图不等于推导 manifest 必然有效。
- 搜索控件可能位于 Shadow DOM；普通 `document.querySelectorAll` 不能覆盖所有控件。还可能点到文字标签而非真实 checkbox。

### 2.3 迁移代码的验证状态

旧工程有大量未提交变更。近期补了强制筛选、固定配置、图片 ID 去重和页防重逻辑，但尚未完成真实 IDP 端到端验证，不能当成稳定成品整包复制。

旧 `tests/test_idp_download_regressions.py` 最近一次离线运行是 5 项通过、1 项因 Windows GBK 控制台无法输出 emoji 而报错；之后用户中断。该文件提供测试场景参考，不代表全套回归已通过。后续 Agent 应重新检查实际文件状态，以现场证据为准。

### 2.4 Scrapling 已核实能力和限制

本地框架源码版本为 0.4.14。实现前核对实际安装版本并锁定依赖，不能仅凭网络最新文档开发。

- 支持 `AsyncStealthySession` / `AsyncDynamicSession`、HTTP `FetcherSession`，以及 `page_action` / `page_setup` 回调。
- Spider 支持并发、节流、请求指纹去重和 `crawldir` 断点。
- 本地 `CheckpointData` 只保存待处理请求和已见指纹，不保存完整业务数据库、图片文件、浏览器 Cookie 或文件提交事务。
- 本地 `_stealth.py` 会捕获并记录 `page_action`、`wait_selector` 的异常后继续返回。因此必须使用回调外的明确成功状态校验，失败不得继续下载。
- 浏览器 fetch 返回的是抓取结果，不能把它当成永久存活的 browser-use CDP 页面。浏览器动作和浏览器上下文请求必须在有效的回调/会话生命周期内完成。
- Cloudflare 处理能力不是成功保证。真实访问仍需验证；会话刷新、代理出口、UA 和 Cookie 使用要一致。

## 3. 完整功能规格

### 3.1 配置与启动

- 使用 Pydantic 配置模型、JSON 配置文件和 CLI。所有路径相对新项目/显式输出目录解析。
- 无完整 CLI 参数且有交互终端时，提示输入关键词、目标成功图片数量、是否续跑；非交互执行参数不足时清晰报错，不能无限等待输入。
- 基本参数：`keyword`、`target_count`、`images_per_item`、`page_size=50`、排序方式、输出路径、代理配置、headless、超时、重试预算、分页间隔、HTTP 并发。
- 第一版固定每页 50，拒绝不支持的覆盖。保留字段便于配置指纹和后续扩展。
- 目标数表示实际校验成功并正式提交的唯一图片数，不是尝试数、HTTP 成功数或任务入队数。
- 调整同一任务的目标数量允许续跑；更换关键词、排序、每页数量或图片选择策略时，新建任务或显式迁移，不混用旧分页索引。
- 运行锁使用可靠的跨进程锁或事务租约，禁止两个进程同时写同一个 run；处理崩溃残留锁时核对存活进程/租约，不仅看 lock 文件存在。
- 控制台和日志处理 Windows UTF-8/GBK 差异；关键流程不能因 emoji 打印失败而退出。

### 3.2 搜索设置必须由程序执行并验证

1. 建立 Scrapling 浏览器会话，进入 IDP 搜索入口。
2. 优先使用经真实页面验证的搜索参数。如果必须操作表单，用实际定位到的 checkbox `check()` / `set_checked(True)`、下拉框 `select_option()`，不要盲目 click 翻转。
3. 提交关键词和每页 50 条设置。
4. 等待本次搜索的结果更新。优先等待对应响应/加载状态与结果集合变化，而不只固定 sleep 或等待全站 network idle。
5. 核对实际 URL、关键词、勾选状态、每页数量控件、实际页码。记录搜索总数或下一页信息（若页面提供）。
6. 每次翻页、恢复会话后复核设置；任何不一致先修复并重验，超过预算则暂停并报告。

如果控件缺失但网站有效接口可直接确认等价筛选，需要记录真实接口证据和验证方式；不能把 URL 中写了参数当作网站已经执行。

**最后一页允许不足 50 条。** 禁止用“提取条目数必须恰好 50”作为所有页面的统一断言。非最后页只有 24 条则应排查设置、加载和提取范围。

### 3.3 条目和 IIIF 图片解析

- 提取实际搜索结果容器内的条目，过滤导航/推荐链接；保留页面顺序、item 索引、collection ID、详情 URL 和标题。
- 支持开放 Shadow DOM。优先浏览器 locator/回调提取；序列化 HTML 不一定包含 Shadow DOM 内容。
- 搜索页/详情页实际声明的 manifest 优先；collection ID 推导只作为候选，必须验证返回状态和结构。
- 独立 Python IIIF 解析器覆盖现有需要的 Presentation v2/v3：manifest → canvas → annotation → image body/service；处理 `id`/`@id`、服务数组与嵌套结构。
- 用 Image API 版本、服务元数据及可用尺寸选择原图；不能把任意服务一律拼成 `/full/max/`。
- 不要递归把 logo、thumbnail、related 等节点统统视为馆藏主图；保留 canvas 顺序，优先原图。
- 在没有有效 manifest 时，读取该条目详情页的实际 viewer/图片引用；限定所属藏品，不能把推荐藏品图片混入。
- 返回独立模型：`ResolvedImage(image_id, url, canvas_id, image_index, width, height, provenance)` 和 `ItemMetadata`。
- `images_per_item=1` 固定选主图；重试同一条目不得为了获得“新图片”降级到缩略图或依次下载其余 canvas。
- 记录图片候选来源、manifest URL、失败类型。404、403、429、超时、非 JSON、确实无图要分开统计。

### 3.4 下载、命名和信息记录

- 共享 HTTP 会话、连接池与有界队列；默认低并发（例如 2），配置可调整并有节流。禁止一次 gather 数万张图片。
- 浏览器负责动态搜索/会话建立；manifest 和图片优先 HTTP，确有必要再在有效浏览器回调内请求。HTTP 客户端与浏览器之间不会自动共享 Cookie，必须显式同步。
- Cookie 按 domain/path/secure 规则发送，不能把多个域的 Cookie 拼成同一字符串发给所有 URL。代理、UA、Referer 的设置要贯穿整个下载链；重定向目标也要检查允许域。
- 流式写入唯一 `.part` 文件并增量计算 SHA-256，设置超时与文件体积上限。解码确认是真实图片，拒绝 HTML 验证页、空文件、坏图、过小缩略图及不支持的附件。
- 像素/尺寸规则应可配置；不得未经记录就把合法单色作品认作坏图。默认不使用网页截图伪装原图。
- 成功后立即生成安全最终文件名，带顺序、图片标题及稳定指纹；Windows 非法字符、保留名称、长度、同名碰撞都要处理。
- 兼容旧记录核心字段：`status, sequence, file_name, file_path, file_size, sha256, content_hash, source_hash, source_item_id, title_hash, title, collection_title, page_url, image_url, evidence, metadata, summary, recorded_at`。
- 新增 `run_id, image_id, canvas_id, source_page, source_index, width, height, manifest_url, download_method`；定义字段版本。
- `source_hash` 绑定稳定图片来源，不直接依赖易变的尺寸 URL；字段语义改变必须标明版本。
- 保存标题、馆藏号、作者、时间、地点、分类、说明、来源 URL。站点未给出时写空/未显示，不编造。
- 无 LLM 模式中 summary 采用网站说明或确定性字段拼接；不承诺自动生成基于图像理解的中文描述。保留与旧版同名字段，不把“字段兼容”误称为“语义生成等价”。
- 关键词相关性默认依靠网站搜索结果，并保存查询证据；不能用大模型做二次判断。若需过滤，使用明确、可解释的字段规则。

### 3.5 去重与顺序

使用两阶段去重，不能只等爬完再去重：

1. 下载前：用 IDP 图片 ID 合并 IIIF 与 mediaLib 的不同尺寸版本；检查数据库已完成集合和当前队列已预留集合。保留未知 URL 的规范化回退，不臆造 ID。
2. 下载并校验后：用内容 SHA-256 兜底。相同内容只保存一份文件，但不同藏品来源可保留多条关联记录。

标题 + 元数据 + 大小一致只能作为人工/审计疑似重复证据，不能作为删除依据。同名藏品和同一藏品不同页面都可能是合法不同图片。

图片数、藏品数、来源关联数必须分开；目标数按唯一有效图片计数。既有记录指向缺失/损坏文件时，应进入修复队列，不能因为“见过 ID”就永久跳过。

并发请求可以乱序完成，但提交顺序按 `(page, item_index, image_index)` 确定；有界缓冲，前项重试达到上限后记录明确结果，避免后面全部永久堵塞。目标已满足时停止新增调度，并清理/登记在途任务，不超额提交。

### 3.6 分页、失败和结束条件

- 调度器唯一负责页码推进；一个已完成页不会因重复调用而再次下载。
- 页状态建议：`pending → loading → parsed → processing → done / done_with_errors / retry_wait / blocked`。条目与图片有独立任务状态。
- 页进入终态前，必须保存所有条目及图片的结果或明确失败状态。瞬时失败不能被静默当作“已成功处理”。
- 对 429 尊重 Retry-After；对网络错误/5xx 使用有预算的退避；403/验证页面触发有限会话恢复；404 检查候选来源/详情兜底，不无限重复同一 URL。
- 错误页不能推进“全部处理完”的结论。连续空页/异常无图应诊断；真正无结果需结合网站显示、分页及多次加载证据。
- 分开记录“达到目标”“结果耗尽但未达到目标”“用户暂停”“会话阻断”“失败预算耗尽”。只有前者算目标完成。
- 不允许从页 1 重复跳到页 1 却被记为 page 2；验证导航后真实页码及结果指纹。

### 3.7 断点、持久化与校验

推荐 SQLite 作为唯一业务事实来源，JSONL / Markdown / 报告由其导出。避免新项目继续维护多个可互相矛盾的“主进度文件”。

- 最少表：`runs`、`pages`、`items`、`image_tasks`、`images`、`item_images`、`failures`；约束任务配置指纹、页码、图片 ID、内容哈希和序号的唯一性。
- 配置指纹包含站点、关键词、筛选、每页条数、排序、图片选择策略及适配器版本；目标数不改变分页身份。
- 数据库使用事务、单写入协调器和必要索引。文件系统与 SQLite 不具有联合原子事务：需设计暂存/提交日志和恢复检查。
- 推荐提交顺序：任务预留 → 下载 `.part` → 校验/哈希 → 保存 prepared 状态 → 原子重命名 → 数据库标记 committed → 更新导出。每个断点都要有恢复规则。
- 启动检查：过期 downloading 租约、孤立 part、已重命名但未提交的文件、记录存在但文件缺失、损坏记录。可重新生成导出，不重置所有进度。
- Ctrl+C 停止新增任务，允许有限时间收尾并持久化；强杀后从数据库恢复，不能只依赖优雅退出钩子。
- 每张成功图片都可靠记账；不在每张成功后全量扫描目录/重写整个 Markdown。流式追加或批次导出，结束时生成完整快照。
- 最终校验核对唯一成功数、文件存在/大小/解码、记录对应关系；深度校验可重算哈希。报告明确缺失、损坏、去重、失败、剩余目标。

## 4. 推荐架构和目录

第一版建议 **Scrapling 长生命周期异步会话 + 自建确定性队列/SQLite 调度**。不要同时让 Spider checkpoint、JSON 页进度和 SQLite 三套系统争夺恢复控制权。Scrapling Spider 可后续替代调度层，但本期不需要为了“使用框架全部功能”而增加状态复杂度。

```text
Scrapling/
  plan.md
  README.md
  pyproject.toml
  uv.lock
  .gitignore
  config.example.json
  src/idp_crawler/
    __init__.py
    __main__.py
    cli.py                # 交互、CLI、退出码
    config.py             # Pydantic 配置、任务指纹
    models.py             # 条目、图片、结果模型
    crawler.py            # 主流程与停止条件
    scheduler.py          # 页/条目/图片任务及重试
    sessions.py           # Scrapling、Cookie、代理、会话恢复
    idp.py                # 搜索、表单、结果/详情提取
    iiif.py               # 纯解析，不依赖浏览器
    downloader.py         # HTTP 池、流式 part、超时
    identity.py           # 稳定图片 ID、URL 规范化
    validation.py         # 图片与整体结果校验
    naming.py             # 文件名及序号
    storage.py            # SQLite schema、事务、恢复
    exports.py            # JSONL、Markdown、最终报告
    legacy_import.py      # 显式导入旧数据
    logging_config.py
  tests/
    fixtures/             # 去除 Cookie/敏感信息的 IDP/IIIF 样本
    test_idp.py
    test_iiif.py
    test_identity.py
    test_resume.py
    test_download.py
    test_cli.py
    test_live_idp.py       # 显式开启，默认不联网
  data/                   # 不进版本库
    runs/<run_id>/
      run_config.json
      state.sqlite3
      images/
      staging/
      exports/image_record.jsonl
      exports/temple_photo_info.md
      logs/crawler.log
      reports/final_report.json
      reports/final_report.md
```

项目包名用 `idp_crawler`，不要创建名为 `scrapling` 的自有 Python 包以遮蔽框架。依赖独立安装，使用 uv；默认锁定已验证的 Scrapling 版本和运行时，不引用 `D:\desktop\1\Scrapling` 的本地绝对路径作为生产依赖。

## 5. 迁移清单：哪些可复制，哪些必须重写

下列源路径都相对旧项目根目录。复制前读完整函数、递归检查调用依赖，保留应保留的许可证/来源说明；新项目不得运行时 import 源文件。

| 旧文件 / 函数 | 可复用程度 | 新项目处理方式 |
|---|---|---|
| `core/task_parse.py` 的 `keyword_title_prefix`、`sanitize_run_folder_name` | 纯函数优先复制 | 放入 naming/config 并测试；无需迁移从自然语言 task.md 猜关键词/数量的逻辑 |
| `core/tools_registry.py` 的 `_sha256_file`、`_hash_text`、`_normalize_title`、`_markdown_cell` | 可提取纯函数 | 检查引用后复制到 identity/naming/exports，不复制整文件 |
| 同文件 `_titled_image_stem`、`_final_image_filename`、`_image_suffix_from_content_type` 等 | 少量适配 | 去全局状态，保留必要命名兼容性，补 Windows 边界测试 |
| 同文件 `_validate_saved_image_file` | 迁移规则、改写接口 | 从全局工具上下文抽离；区分拒绝原因，允许配置质量阈值 |
| 同文件 `DownloadRecordIndex` | 结构参考 | 可用于历史导入临时索引；正式大规模任务改 SQLite，不每页全量重建索引 |
| 同文件 `_record_saved_image_fast` | 不直接复制 | 涉及 ActionResult、全局目录、共享锁、记录缓存；拆成存储事务、命名、校验、导出 |
| `core/concurrent_download.py` 的 `ConcurrentImageDownloader` | 最接近可迁移模块 | 复制后改为新配置；修正代理、动态 UA、Cookie jar、重定向域校验、失败 part 清理、流式哈希和重试 |
| `adapters/idp.py` 的 URL 解析、图片 ID 归一化、候选合并 | 可提取规则 | `build_search_url`/`parse_search_url`/`image_identity`/`unique_image_urls` 作为初始实现；先用实测验证 |
| 同文件 `extract_items`、`resolve_item_image_urls` | 重写浏览器接口 | 改为 Scrapling/Playwright 回调及纯 Python 结果，移除 CDP/`tools_registry`，支持真实控件结构 |
| `adapters/iiif.py` 中 JS manifest 解析 | 只迁移知识和样本 | 改成独立 Python IIIF 解析，避免把缩略图和原图分别排队；不保留 CDP Runtime.evaluate 包装 |
| `sites/idp.py` 中 URL/ID helper 和参数模型 | 选择性提取 | 抽纯函数，参数模型重新定义；移除注册副作用和对 AGENT_DATA_DIR 的引用 |
| `core/batch_download.py` 三阶段流水线 | 结构参考、重新实现 | 顺序解析 → 有界并发下载 → 串行提交可保留；移除 ActionResult、全局工具/路径依赖，统一错误和状态模型 |
| 同文件 `select_new_image_urls` | 可提取并回归 | 保留固定每项图片集合、下载前去重与批内去重语义 |
| `core/idp_page_progress.py` | 状态机/历史格式参考 | 不作为新主数据库直接复制；历史进度解析后转为 SQLite；修复 done 页重跑、配置切换问题 |
| `scripts/import_records_to_sqlite.py` | 导入/字段映射参考 | 注意真实位置在 scripts 下；复用字段兼容知识，新项目直接写自身数据库 |
| `scripts/fetch_cf_cookie.py` | 会话初始化经验 | 已使用 Scrapling；迁移 Cookie 规整、过期检测、代理配置思路，整合新会话层；不再取证后转交 browser-use |
| `worker.py` 的目录归档、续跑交互、运行锁 | 行为参考 | 在 cli/storage 中重新实现，不复制 Worker/Agent 初始化、LLM 探活、CF 后台跨事件循环访问 |
| `runner.py` / `scripts/render_task.py` / `task*.md` | 功能需求参考 | 配置、目标、暂停恢复用代码实现；不迁移提示词驱动和无限重启机制 |
| `tests/test_idp_download_regressions.py` | 测试场景参考 | 新项目真实导入自身模块，不复制 AST 提取旧源码的测试方式或旧 PYTHONPATH 修补 |

**旧下载器不能原样称为生产可用：**其 UA 固定、环境变量带 `BROWSER_USE_` 前缀、代理传递不完整、使用原始 Cookie 字符串，并允许自动重定向。迁移时要逐项改为显式配置和正确域隔离。

**旧通用 fallback 不直接保留：**浏览器截图保存、自动点击人机验证等复杂分支不得整包搬入。先保证官方原图链路；任何额外恢复策略必须有清晰边界、测试和可观察结果。

## 6. 实施阶段与阶段验收

### P0：盘点与真实页面取证

工作：阅读本规划及实际源码；记录依赖版本；检查新目录是否已有实现，避免覆盖；确认 IDP 搜索、筛选、页数量、分页、manifest/viewer 的真实结构。

保存：脱敏 HTML/必要 DOM 摘要、公开请求参数、URL 变化、50 条选择结果、前两页 item ID 列表和至少一个多图条目 manifest。不要保存认证 Cookie、代理凭据或请求认证头到 fixtures。

验收：能说明并复现每页 50 的生效证据；识别至少一个原图/中尺寸共用 ID 的样本；记录 404 的真实响应性质。网络受阻时明确报告，不以模拟数据冒充实测。

### P1：独立骨架、配置、模型与持久化

工作：建立 src 包、独立 pyproject/uv.lock、CLI/config、日志、SQLite schema、运行锁和导出接口。

验收：无需父项目、无需任何 API Key 可安装、运行 help 和离线测试；新建/续跑/修改目标/配置冲突都有明确行为；不得因为编码输出异常崩溃。

### P2：确定性搜索和分页

工作：Scrapling 会话、统一搜索设置、Shadow DOM 控件处理、结果稳定等待、分页核验、条目提取。

验收：无人手动点击完成筛选与50条设置；能分别拿到第1、2页正确集合；重复请求已完成页不重复处理；最后一页少于50条仍合法。

### P3：IIIF、图片身份和下载

工作：v2/v3 解析、详情兜底、稳定 ID、原图优先、每项固定选图、HTTP 下载池、图片校验、文件命名。

验收：原图和 mid 版本归为一张；同一标题不同 image ID 不误删；多图条目顺序正确；HTML/坏图/缩略图不能混入成功结果；一次批内重复候选只请求一次。

### P4：队列、恢复、计数与迁移

工作：把分页/条目/图片纳入统一调度；有界重试、会话刷新、配置指纹；文件与记录提交恢复；旧数据显式导入。

验收：Ctrl+C 和进程强杀后恢复；下载到一半、改名后未提交、导出前崩溃都可修复；目标只统计唯一有效图；恢复不多下另一尺寸；旧24条分页不能直接沿用到50条。

### P5：真实运行与性能验证

工作：先小规模冒烟，再连续多页、再扩大目标；记录实际请求数、吞吐、内存、失败分布、去重节省和恢复耗时。

验收：先自动完成50张目标；另设足够目标/受控验证模式连续跨至少2页；之后在网站允许且会话稳定时进行更长验证。分别核验标题/馆藏号/原图匹配、记录与文件一致性。不可声称仅通过语法检查就完成爬虫。

如果不足目标或被阻断，交付真实失败报告和可恢复断点；不得无限重启或将重复图片算作成功达标。

### P6：交付与独立性复验

工作：整理 README、配置说明、运行命令、退出码、测试报告、已知限制和旧数据导入指南。

验收：复制新项目到另一个临时目录，用全新环境运行；父项目不存在于 PYTHONPATH 时仍工作。确认源码和锁文件无 browser-use/LLM 的直接依赖，无旧绝对路径；安装 Scrapling 的底层浏览器依赖按锁定版本文档执行并记录命令。

## 7. 回归测试清单

离线测试默认运行，不依赖公网或旧工程：

- 配置：关键词含中文/空格/特殊符号；目标合法性；交互与非交互；同任务提高目标；改变分页配置拒绝静默续跑。
- 控件：已勾选不取消、标签关联、开放 Shadow DOM、控件不存在、选择失败、回调异常被框架吞掉、URL正确但实际设置错误。
- 分页：24条默认值被改成50；尾页少于50；空页和挑战页区分；页码未变；结果未刷新；已完成页重复请求；顺序和索引恢复。
- IIIF：v2/v3、多canvas、多service、thumbnail/logo排除、IDP原图与mid变体、404详情兜底、缺失manifest、错误JSON。
- 去重：已下载URL、同ID不同尺寸、批内重复、同内容不同ID、同标题不同图、下载过但文件缺失、images_per_item=1反复调用不增图。
- 文件：零字节、HTML伪图片、断流part、超时、非法文件名、磁盘错误、目标碰撞、哈希和解码失败。
- 恢复：下载中/改名后/提交前/导出前崩溃；锁竞争；跨进程重启；目标到达时有在途请求；失败项保留且最终报告非虚假成功。
- 迁移：旧JSONL坏行、缺失文件、原图和mid同时存在、路径含中文、旧页配置未知；不修改原缓存。
- 性能：大量记录下不每图扫描全目录、不每图重写Markdown；在途数有界；事务唯一约束防并发重复。

真实测试显式启用：自动完成搜索设置、跨页下载、重复启动零重复提交、断点恢复。保存精简可核对日志和最终校验报告；不要把远端访问失败隐藏成测试通过。

## 8. 历史数据迁移策略

必须提供显式 `import-legacy`，默认只读旧目录，写入新 run。先输出 dry-run 审计，再由用户选择是否执行导入。

- 读取旧 image_record.jsonl，校验真实文件、SHA-256、图片 ID；保留来源关联和旧序号映射。
- 原图/mid 共用 ID 时优先有效高分辨率原图；不要按文件名先后或标题选择。必要时保留变体审计记录。
- 可以复制图片到新目录，避免新任务修改文件影响旧任务；不默认使用可写硬链接。
- 无完整配置指纹或24条旧页进度时，从筛选后第1页重新枚举，依靠图片数据库跳过已成功图片；不能把旧page22直接转为新page22。
- 旧进度文件只能作为线索，不覆盖新数据库事实；导入后运行完整校验，生成缺失/重复/损坏报告。

## 9. 预期命令接口（待实现，不是现成命令）

```powershell
# 在新项目根目录，依赖安装方式以最终 pyproject/README 为准
uv sync
uv run python -m idp_crawler --help

# 交互输入关键词、数量、续跑选择
uv run python -m idp_crawler run

# 非交互新任务
uv run python -m idp_crawler run --keyword "temple" --target 20000 --page-size 50 --output "data/runs/temple"

# 恢复与目标调整
uv run python -m idp_crawler resume --run-dir "data/runs/temple" --target 25000

# 校验、导出和历史审计
uv run python -m idp_crawler validate --run-dir "data/runs/temple" --deep
uv run python -m idp_crawler export --run-dir "data/runs/temple"
uv run python -m idp_crawler import-legacy --source "D:\desktop\1\browser-use-main\Images\ImagesCache" --output "data/runs/imported" --dry-run
```

明确退出码语义：目标达成、可恢复暂停、结果耗尽但不足目标、配置/持久化错误、会话阻断应可区分。参数名称可在实现时微调，但上述能力不得省略。

## 10. 新 Agent 的完成定义

交付的不只是脚本能启动，而是：

1. 所有源代码、依赖、测试、配置和说明均位于新项目目录内，独立安装和运行。
2. 不需要手动改每页数量、手动翻页，不需要大模型或 API Key。
3. 官方图片和对应藏品信息正确，稳定去重、命名、序号、计数和原子恢复可验证。
4. 已完成小规模真实 IDP 验证及跨页/重复运行/中断恢复验证，或清楚披露具体阻断及未完成项。
5. 旧数据未被破坏；可显式导入并审计。
6. README 记录实际执行命令、依赖版本、测试结果、性能数据和已知限制。
7. 不把更换框架当成解决404、Cookie失效、网站加载变化的证明；这些都要用真实结果核验。

## 11. 参考资料

以本地源码和锁定版本为准，网络文档可能比当前安装版本新：

- Scrapling 会话：https://scrapling.readthedocs.io/en/latest/spiders/sessions.html
- Scrapling 浏览器回调：https://scrapling.readthedocs.io/en/latest/fetching/stealthy.html
- Scrapling 断点/并发：https://scrapling.readthedocs.io/en/latest/spiders/advanced.html
- 本地框架 `scrapling/spiders/checkpoint.py`、`scheduler.py`：核对请求去重与断点范围。
- 本地框架 `scrapling/engines/_browsers/_stealth.py`、`_base.py`：核对回调错误与页面生命周期。
- IIIF 规范需在实现时查阅对应版本官方文档，结合保存的真实 IDP manifest 验证。

实施时先做 P0/P1，再逐阶段提交可检查结果。不要一开始复制整套旧工具注册器；不要把新爬虫封装成旧 Agent 的另一个工具作为“独立实现”。
