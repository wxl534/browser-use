# 图库图片采集与数据库管理

[队列、磁盘保护和后台服务](docs/OPERATIONS.md)

[Linux 部署和历史路径迁移](docs/LINUX.md) · 下文旧缓存位置仅适用于未设置 `IMAGE_DATA_ROOT` 的环境。

项目把图片、藏品信息和原始网址保存在一起。已支持的站点可以用代码控制搜索、翻页和批量下载。需要探索新站点时，可使用基于 [browser-use](https://github.com/browser-use/browser-use) 的 Agent 工作流。

## 选哪个入口

| 想做的事 | 入口 | 模型密钥 |
|---|---|---|
| 下载 Huntington、IDP、京都国立博物馆、CADAI 或 LOC | [direct_runner.py](docs/DIRECT_RUNNER.md) | 无需 |
| 单独配置 LOC 页大小、重试与补试 | [loc_runner.py](docs/LOC_DIRECT.md) | 无需 |
| 检查混站、补建分库、生成总库 | [catalog_manager.py](docs/CATALOG_MANAGER.md) | 无需 |
| 用交互菜单爬取、探索新网站或管理适配器 | [runner.py](#runner-启动菜单) | 运行 Agent 时需要 |

## 快速开始

从项目根目录运行。第一次使用请先看[安装与迁移](docs/project/RUNNING.md)。以下命令使用已有的 Windows 虚拟环境。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
.\.venv\Scripts\python.exe direct_runner.py --list-sites
.\.venv\Scripts\python.exe direct_runner.py --site huntington --keyword buddha --target 10
```

检查 `Huntington/Images/DirectCache` 中的图片、`image_record.jsonl` 和 `image_catalog.sqlite3`。同一关键词再次运行会续跑，把目标改为 100 表示累计到 100 张。切换关键词或指定 `--new-run` 会归档已识别的旧缓存。对已有数据做独立试验时请指定新的 `--cache-dir`。

### 下载结束后更新总库

```powershell
.\.venv\Scripts\python.exe catalog_manager.py --csv catalog_inventory.csv
.\.venv\Scripts\python.exe catalog_manager.py --build --merge --csv catalog_inventory.csv
```

第一条只盘点并导出 CSV。第二条为超过 500 张且缺库的合格目录建库，再从现有分库重建根目录的 `image_master.sqlite3`。已有小分库也能参与合并。总库按 SHA-256 去重，`image_sources` 保留各分库的来源和路径。总库不包含图片字节，备份时请同时保存图片及记录。

**发现混站会整夹排除。** 先查看 CSV 的来源、来源未知、缺失文件和旧路径列。只有显式选择隔离或删除并逐项确认才会移动或删除目录。详见[目录检查与清理](docs/CATALOG_MANAGER.md)。

## runner 启动菜单

直接运行 `runner.py` 时，启动菜单提供三个操作：

1. 对已有网站爬虫
2. 对新网站构建适配器并爬虫
3. 删除已有适配器

删除菜单只列出新增或生成中的适配器，内置的 `idp`、`loc`、`kyohaku`、`cadai`、`huntington` 会受到保护。输入编号后立即执行删除，不再二次确认；输入 `0` 返回上一级。适配器代码、配置、注册项、生成证据和对应 skill 会被清理，历史下载目录（例如 `Images`、`ImagesCache`）会保留。删除前会检查活动锁、路径越界、符号链接和注册代码引用，发现异常时停止操作。

## 项目结构

```
browser-use-main/
├── direct_runner.py        # 通用无 Agent 入口
├── loc_runner.py           # LOC 专用下载流程
├── catalog_manager.py      # 目录巡检、补建分库与总库合并
├── runner.py               # Agent 菜单和多轮调度
├── worker.py               # 单轮入口：读 task.md → 建浏览器 → 跑 Agent
├── configs/sites/          # 各站点默认任务配置
├── configs/templates/      # 任务和断点模板
├── runtime/                # 本机任务和日志，可另设位置
├── database/               # 盘点、建库、改名和路径迁移
├── core/                   # 核心编排器
│   ├── batch_download.py   #   站点无关的三阶段批量下载流水线
│   ├── concurrent_download.py  #   并发图片下载器（aiohttp）
│   ├── tools_registry.py   #   工具注册中心（所有 @tools.action 在此汇聚）
│   ├── idp_page_progress.py  #   页级进度队列管理
│   ├── cache_layout.py     #   缓存目录布局 + 锁管理
│   └── task_parse.py       #   task.md 解析（关键词/目标值提取）
├── adapters/               # 站点适配器层（每个站点一个 adapter）
│   ├── base.py             #   SiteAdapter 基类 + SearchPageResult / ItemImageResolution
│   ├── iiif.py             #   IIIFAdapter（为 IIIF 站点提供 manifest 解析）
│   ├── idp.py              #   国际敦煌项目
│   ├── huntington.py       #   Huntington Archive
│   ├── kyohaku.py          #   京都国立博物馆
│   ├── cadai.py            #   CADAL 特藏
│   ├── generic_config.py   #   ConfigIIIFAdapter（JSON profile 驱动，零代码接入）
│   ├── registry.py         #   适配器解析：根据 URL 自动选择 adapter
│   └── site_profiles/      #   JSON profile 目录（放 *.json 即自动注册）
├── loc/                    # 旧路径兼容层，LOC 实现在 adapters/loc.py
├── sites/                  # 站点插件（Pydantic 参数模型 + 下载 hint 注入）
│   ├── idp.py              #   IDP 参数模型 + URL 判定
│   └── loc.py              #   LOC 参数模型
├── tool_actions/           # 注册给 Agent 的工具（每个工具一个文件）
│   ├── download_current_idp_search_page_images.py  # IDP 批量下载
│   ├── download_current_loc_search_page_images.py  # LOC 批量下载
│   ├── navigate_idp_search_page.py                 # IDP 翻页
│   ├── navigate_loc_search_page.py                 # LOC 翻页
│   ├── finish_download_task.py                     # 收尾
│   ├── validate_download_completion.py             # 校验
│   └── wait_for_human_verification.py              # 过人机验证
├── scripts/                # 辅助脚本：render_task / fetch_cf_cookie / move_images / rename_images
│   ├── site_codegen.py     # 从三份 HTML + discovery_result.json 生成适配器 scaffold
│   └── ...
├── skills/                 # 可复用开发规范
│   ├── loc-image-downloader/
│   └── site-adapter-codegen/
├── generated/              # 新网站探索、源码、决策和隔离试跑产物
├── legacy/                 # 历史遗留工具（逐 item 兜底，默认不注册）
├── webapp/                 # 爬虫 Web 控制台（backend + frontend）
├── tests/                  # 测试
├── browser_use/            # browser-use 库源码（本地修改版）
└── .env.example            # 环境变量模板
```

## Adapter 架构

### 适配器与共享下载器的分工

| 接口 | 返回内容 |
|---|---|
| `build_search_url()`、`parse_search_url()`、`is_results_url()` | 搜索地址与关键词、页码、每页条数的对应关系 |
| `extract_items()` | 当前页的藏品切片、总条数、页面地址和调试信息 |
| `resolve_item_image_urls()` | 候选图片地址、标签、摘要和站点提供的元数据 |
| `default_host_suffixes()` | 允许下载的域名范围 |

`core/batch_download.py` 调用上述接口，控制单批条数、下载并发和内容去重，写入 JSONL 和站点进度。SQLite 导入发生在整理阶段。详见[共享下载逻辑](WORKFLOW.md)。

### 已实现的站点

| 站点 | Adapter | 图片解析方式 | 接入方式 |
|------|---------|-------------|---------|
| **idp.bl.uk** (国际敦煌项目) | `IDPAdapter` → `IIIFAdapter` | IIIF v3 manifest | Python 代码 |
| **loc.gov** (美国国会图书馆) | `LOCAdapter` → `SiteAdapter` | `analytics.item` JS 对象 / DOM / URL 推导 | Python 代码 |
| **huntingtonarchive.org** | `HuntingtonAdapter` | 芝加哥大学 DSAL 详情页 JPEG 与馆藏信息 | Python 代码 |
| **knmdb.kyohaku.go.jp** | `KyohakuAdapter` | 京都国立博物馆藏品详情 | Python 代码 |
| **tecang.cadal.edu.cn** | `CADAIAdapter` | CADAL 特藏详情 | Python 代码 |

### 接入新站点

#### 方式一：JSON Profile

对于能从藏品 ID 推导 manifest 的 IIIF 站点，可先尝试[适配器配置](adapters/site_profiles/README.md)。下面仅示意字段，需用实际页面验证。

```json
{
  "site_id": "gallica",
  "host_suffixes": ["gallica.bnf.fr"],
  "search_url_template": "https://gallica.bnf.fr/services/Search?keyword={keyword}&page={page}",
  "results_host": "gallica.bnf.fr",
  "results_path": "/services/search",
  "keyword_param": "keyword",
  "page_param": "page",
  "limit_param": "limit",
  "item_link_selector": "a[href*='/ark:/']",
  "item_id_regex": "/ark:/([0-9a-z/]+)",
  "manifest_template": "https://gallica.bnf.fr/iiif/ark:/{id}/manifest.json"
}
```

注册表会读取 `adapters/site_profiles/*.json`。要在无 Agent 入口选择该站点，还需注册批量工具和站点参数，并接入 `direct_runner.py`。

#### 方式二：Python Adapter（适用于非 IIIF 站点）

以 LOC 为例，7 步完成接入：

**Step 1：分析目标站点**

在浏览器打开目标站，保存搜索结果页和详情页的 HTML，识别：
- 搜索 URL 模式（如 `https://www.loc.gov/photos/?q={keyword}&sp={page}&c={limit}`）
- 搜索结果页中 item 链接的 CSS 选择器
- 详情页中图片 URL 和元数据的来源（JS 对象 / DOM / 下载链接）

**Step 2：创建适配器 `adapters/<id>.py`**

```python
from adapters.base import SiteAdapter, SearchPageResult, ItemImageResolution

class MyAdapter(SiteAdapter):
    site_id = 'myid'

    def build_search_url(self, keyword, page, limit) -> str: ...
    def is_results_url(self, url) -> bool: ...
    def parse_search_url(self, url) -> tuple[str, int, int]: ...
    async def extract_items(self, browser_session, *, max_items, start_index) -> SearchPageResult: ...
    async def resolve_item_image_urls(self, browser_session, item) -> ItemImageResolution: ...
```

**Step 3：注册到 `adapters/__init__.py`**

```python
try:
    from adapters.myid import MyAdapter
except ImportError:
    MyAdapter = None
```

**Step 4：注册到 `adapters/registry.py`**

在 `resolve_adapter()` 中加入：
```python
if MyAdapter is not None:
    my = MyAdapter()
    if current_url and my.is_results_url(current_url):
        return my
```

**Step 5：创建站点插件 `sites/<id>.py`**

定义 Pydantic 参数模型（翻页参数 + 批量下载参数）。

**Step 6：创建工具 `tool_actions/`**

- `navigate_<id>_search_page.py` — 翻页工具
- `download_current_<id>_search_page_images.py` — 批量下载工具（调用 `run_search_page_batch(adapter, params, browser_session)`）

**Step 7：在 `core/tools_registry.py` 底部注册**

```python
from tool_actions.navigate_my_search_page import navigate_my_search_page
from tool_actions.download_current_my_search_page_images import download_current_my_search_page_images
```

同时检查 `resolve_configured_adapter()` 的站点和域名校验。若要支持无 Agent 下载，请按[通用入口接入要求](docs/DIRECT_RUNNER.md)配置 `SITES`。

#### 方式三：自动生成适配器

运行 `runner.py`，选择“对新网站构建适配器并爬虫”。
该流程不会直接把未经验证的代码写进生产注册表，而是创建隔离工作目录：

```text
generated/<host>/
├── task1.md                  # discovery agent 的探索任务
├── source1.html              # 首页/初始页面源码
├── source2.html              # 搜索结果页源码
├── item.html                 # 一个结果详情页源码
├── discovery_result.json     # agent 判断出的结构化适配决策
└── adapter/
    ├── site_spec.json
    ├── REVIEW.md
    ├── adapters/<site>.py
    ├── sites/<site>.py
    └── tool_actions/
```

探索完成后，脚本会生成适配器草稿，执行离线校验，安装到项目并在新进程检查导入。只有标为 `ready` 的生成站点才能从已有站点菜单启动。离线校验可能只覆盖部分行为，请检查 `validation_report.json`、`REVIEW.md` 和实际下载结果。

也可以独立调用 codegen：

```powershell
.\.venv\Scripts\python.exe .\scripts\site_codegen.py generate `
  --url "https://example.org/search?q=temple&page=1&limit=25" `
  --home-html .\sources\home.html `
  --search-html .\sources\search.html `
  --detail-html .\sources\detail.html `
  --output .\generated\example `
  --decisions .\generated\example\discovery_result.json
```

自动化不能可靠猜出的内容（例如 SPA 的真实查询参数、item 卡片边界、缩略图到原图的变换规则）
会保留为候选项或 `TODO`，必须在 `REVIEW.md` 和 `site_spec.json` 中确认后再正式注册。

## 安装与 Agent 运行

[安装与迁移手册](docs/project/RUNNING.md)列出了依赖、虚拟环境和迁移检查。下列命令仅用于 Agent 模式。先配置 `OPENAI_API_KEY` 和兼容的模型接口，再运行菜单或直接指定站点。

```powershell
.\.venv\Scripts\python.exe runner.py
.\.venv\Scripts\python.exe runner.py --site https://huntingtonarchive.org/ --keyword buddha --target 10 --resume
```

这里的 `--site` 接收完整 URL，`direct_runner.py` 接收站点简称。Agent 模式由 `runner.py` 配置任务并启动 `worker.py`，Huntington 输出到 `Huntington/Images/ImagesCache`。不要直接修改自动生成的 `task.md`。已有缓存需从头开始时，使用 `--new-run` 归档旧数据。

## 回归测试

在已安装 pytest 及项目测试依赖的环境中运行。以下测试不调用在线模型。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests/test_direct_runner.py tests/test_huntington.py tests/test_catalog_manager.py tests/test_loc_runner.py
```

## 进一步阅读

- [下载、断点与数据库工作流](WORKFLOW.md)
- [单目录重命名与导入](docs/project/README_IMAGE_TOOL.md)
- [维护路线图](plan.md)

## 许可证

本项目基于 [browser-use](https://github.com/browser-use/browser-use)（MIT License）。
