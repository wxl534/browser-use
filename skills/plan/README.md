# 网站适配器自动化重构：Agent 实施规划

> 文档类型：实施规划，不是已完成实现说明，也不是自动加载的 SKILL.md。
>
> 项目：browser-use-main  
> 编写日期：2026-09-15  version 1.0
> 当前状态：已完成代码审查和四组保存页面的离线诊断；本规划中的重构尚未实施。  
> 阅读对象：负责后续实现、验证和维护的编码 agent。  
> 路径约定：正文中的代码路径以项目根目录为基准；本文件位于 skills/plan/README.md。

## 0. 执行 agent 先读这一节

### 0.1 本任务的目标

改进现有的网站适配器自动生成流程，使其能够：

1. 探索目标网站并保存可追溯的证据。
2. 将搜索、分页、条目、图片获取规则表示为有类型的配置或定制代码。
3. 在隔离目录生成候选适配器。
4. 执行离线、在线和恢复验证。
5. 根据结构化失败报告修正配置或代码。
6. 仅将通过相应验收的候选版本注册为可用适配器。
7. 继续复用现有批量下载、去重、记录和进度体系。

核心原则：**生成文件是中间步骤，验证通过才表示适配成功。**

### 0.2 开工前必须做的事

- 阅读项目根目录及修改目录中适用的 AGENTS.md。
- 检查 Git 状态、已有修改和目标文件的当前版本；本项目在审查时已有大量用户修改和未跟踪文件。
- 不覆盖、不清理、不回滚与本任务无关的用户工作。
- 按本文中的函数名和行为定位代码，行号可能因后续修改而变化。
- 重跑必要的基线诊断；本文记录的是审查时的结果，不代表网站当前在线状态。
- 优先完成一个阶段并验收，再推进下一阶段。
- 如果用户只要求整理或评审本规划，不执行实现、安装、在线下载或批量任务。
- 如果用户授权实施，按范围推进；新增外部依赖、会话条件或其他确实缺失的条件应明确报告。

### 0.3 工程约束

- 遵循项目要求，使用 uv 管理和运行 Python 环境，不改用 pip。
- 不因为本任务擅自替换模型名称或模型提供方。
- 新增配置、action 输入输出、验证报告等结构使用 Pydantic v2。
- 避免为了新接口一次性改写所有已有适配器；采用兼容层和渐进迁移。
- 公共下载能力继续保留在 core；网站差异留在 adapters、配置和策略实现。
- 新测试应验证真实行为和故障，避免仅重复实现的测试。
- 不创建没有交付用途的演示工程、零散示例下载器或第二套 runner。
- 在提交 PR 前按项目要求运行 pre-commit，并执行与改动相关的检查。
- 不将 cookie、令牌等会话值写入适配器源代码或提交到测试样本。
- 不将“编译通过”“导入通过”“发现 URL”表述成“下载流程通过”。

### 0.4 推荐阅读顺序

1. 本文第 1—3 节：背景、事实和架构。
2. 第 4—6 节：配置契约、证据和立即修复项。
3. 第 7—10 节：探索、生成、验证、修复。
4. 第 11—12 节：运行时语义、注册和兼容。
5. 第 13—16 节：文件安排、里程碑、测试和交付。

---

## 1. 背景与设计判断

### 1.1 项目的演进

现有项目先实现 IDP 网站的大规模图片下载，然后抽取 SiteAdapter 接口，再接入 LOC、京都、CADAI 等站点；随后将经验整理为 skills，并新增 scripts/site_codegen.py 自动生成站点适配器。

现有适配器架构值得保留：

- SiteAdapter 描述网站差异。
- core/batch_download.py 负责下载编排。
- core/concurrent_download.py 负责图片传输。
- 记录、内容哈希、去重和进度文件由公共代码维护。
- runner.py 和 worker.py 管理任务执行与恢复。

目前自动适配失败的主要原因是：探索结论未充分验证，模板无法表达部分网站行为，生成与运行之间存在衔接错误，功能验收未成为注册前置条件。

### 1.2 当前链路与目标链路

当前链路大致为：

```text
用户输入入口 URL
  → 探索 Agent 保存三份 HTML 和决策 JSON
  → 固定模板填入参数
  → 编译
  → 安装到项目
  → 新进程导入检查
  → 启动下载并观察是否成功
```

目标链路为：

```text
用户输入入口 URL 与目标要求
  → 探索并记录事实
  → 提出规则并执行探测
  → 生成有类型的站点配置
  → 选择共享策略或生成定制代码
  → 生成隔离的候选版本
  → 配置、离线、在线、恢复验证
      ├─ 失败：分类诊断 → 修复或补充探索 → 重验
      ├─ 缺少条件：blocked
      ├─ 超出能力：unsupported / unresolved
      └─ 通过：注册精确通过验证的版本 → 批量下载
```

### 1.3 适配与批量运行的分工

- 接入阶段：模型帮助理解网站、提出规则、处理特殊情况。
- 验证阶段：确定性程序执行规则，保存成功或失败证据。
- 批量运行阶段：已经验证的适配器执行提取和下载。
- 异常维护阶段：结构化诊断触发有限修复或重新探索。

不应依靠模型在每个条目上临时手工补操作来维持一个未验证适配器。

### 1.4 首版能力范围

首版优先支持：

- 页码分页。
- 已验证换算关系的偏移量分页。
- 单页结果。
- 普通 DOM 属性提取。
- 基于现有实现、经过样本验证的图片解析策略。
- 特殊网站的定制 SiteAdapter。

游标分页、无限滚动、复杂查看器可逐步扩展；不得只更换参数名称就宣称兼容当前页码恢复系统。

---

## 2. 已确认的问题与基线证据

### 2.1 离线诊断结果

审查使用 generated 下保存的 HTML，检查了当前安装的四个生成适配器。审查时：

- 四个安装适配器与对应生成文件一致。
- 四组生成 Python 文件均能通过编译。
- 表中数量是 CSS 原始匹配数，未经链接去重，不是下载成功数。
- 未通过重新运行在线爬虫来证明这些网站当前是否可访问。

| 站点 | 生成 site_id | 搜索结果链接匹配数 | 详情图片匹配数 | 已确认问题 |
|---|---|---:|---:|---|
| Wikimedia Commons | commons_wikimedia_org | 0 | 1 | 搜索入口错误、结果选择器错误、site_id 衔接错误 |
| 京都新生成适配器 | knmdb | 0 | 1 | 搜索路径、参数、结果选择器错误 |
| 国家图书馆 | nlc_rubbings | 0 | 0 | 结果和详情选择器错误，大图操作未实现 |
| 历史图片网 | lzp360 | 48 | 0 | 有结果链接，但详情图片规则不匹配 |

保存页面中的替代匹配证据：

- Wikimedia：a.sdms-image-result 匹配 118 个链接。
- 京都：div.result .item 匹配 50 个条目，对应 .imgArea a 匹配 50 个链接。
- 国图：a.pic[href*='searchDetail'] 匹配 12 个链接。
- lzp360：a[href*='/picture/'] 匹配 48 个链接。

这些选择器是诊断证据，不是可以不经在线验证直接安装的最终规则。

### 2.2 样本位置

| 站点 | 保存页面与探索结论目录 |
|---|---|
| Wikimedia | generated/commons_wikimedia_org/ |
| 京都 | generated/knmdb_kyohaku_go_jp/ |
| 国图 | generated/read_nlc_cn/ |
| 历史图片网 | generated/www_lzp360_com/ |

重点文件：

- source1.html
- source2.html
- item.html
- discovery_result.json
- adapter/site_spec.json
- adapter/SITE_CONFIG.json
- adapter/adapters/<site_id>.py

注意：已有目录可能包含重复运行、手工修订或旧报告。实施时应核对来源并固定样本版本。

### 2.3 已确认的代码断点

#### A. 入口 URL 被当成搜索 URL

位置：

- runner.py：run_new_site_codegen
- scripts/site_codegen.py：analyze、_url_template、_apply_decisions

runner 向 --url 传入初始 site_url，未采用探索得到的 source2_url。_apply_decisions 也没有根据 source2_url 重新建立搜索入口。

复现例子：

```text
Wikimedia 真实搜索：
/w/index.php?search=...&title=Special:MediaSearch&type=image

生成搜索：
/wiki/Main_Page?search=...&offset=2&limit=50

京都真实搜索：
/list.html?...&sf=...&limit=50...

生成搜索：
/?free_word=...&p=2&TODO_LIMIT_PARAM=50
```

两个生成适配器的 is_results_url 对各自保存的真实搜索地址返回 false。

#### B. 选择器被接受，但没有执行验证

位置：

- worker.py：write_adapter_decisions
- scripts/site_codegen.py：_apply_decisions、_selector_candidates

模型提供的值被赋予 agent-confirmed decision 和高分，但没有验证匹配数、条目身份和页面作用域。

类名统计和单页猜测只能用来提出候选，不能决定 ready 状态。

#### C. 图片策略没有对应到实现

位置：

- scripts/site_codegen.py：render_adapter
- generated/read_nlc_cn/discovery_result.json

探索结果包含 image_strategy，例如 click_view_large_button；生成模板仍统一导航详情页并提取图片元素的 currentSrc/src/data-src。

因此模型即便发现正确流程，代码也可能完全没有实现该流程。

#### D. 元数据与标题契约错误

位置：

- scripts/site_codegen.py：_apply_decisions、render_adapter

metadata_selectors 实际可能是字典，代码遍历时拿到 author、date 等键，误写成选择器；最终模板又没有按字段提取，而是截取整页正文。

同一个 title_selector 同时用于搜索卡片和详情页，两种作用域被混用。

#### E. 详情页提取没有明确就绪条件

位置：

- scripts/site_codegen.py：生成的 resolve_item_image_urls

导航后立即求值，缺少目标页面确认和元素就绪检查，存在导航、执行上下文和异步加载时序风险。

这一点是代码层面的风险判断，不表示四个站点的每次失败都由它造成。

#### F. site_id 规范化后没有贯穿整个流程

位置：

- scripts/site_codegen.py：_normalize_site_id、generate
- runner.py：run_new_site_codegen、verify_installed_site

Wikimedia 决策中的 commons.wikimedia.org 被生成器转成 commons_wikimedia_org，但后续导入检查仍可使用原始值，尝试导入 adapters.commons.wikimedia.org。

#### G. 输出路径与运行隔离不一致

位置：

- scripts/site_codegen.py：generate 中 workspace = output.parent.parent
- runner.py：load_generated_site_configs

按现有 generated/<host>/adapter 布局，配置可能写入共享的 generated/Images/ImagesCache，而非网站独立输出目录。

#### H. 安装与验证顺序不合适

位置：

- scripts/site_codegen.py：generate、install_generated_site
- runner.py：verify_installed_site

代码编译后即安装，导入检查在安装之后；没有把搜索、翻页、真实图片下载和恢复检查作为注册前置条件。

SITE_CONFIG 中的 installed 也不应仅根据是否传入 --install-root 提前设为真。

#### I. 证据和状态可能混用旧运行结果

位置：

- runner.py：_new_site_workspace、run_new_site_codegen
- worker.py：_write_discovery_result、探索结束检查

工作目录按域名复用，结果合并、文件存在检查不能证明三份页面和决策来自同一次成功探索。

#### J. 公共批处理的“跳过”语义可能掩盖解析失败

位置：

- core/batch_download.py：run_search_page_batch
- core/idp_page_progress.py：mark_page_batch_result

没有解析出图片会计入 skipped；全部跳过可使页面被标为完成。错误选择器不能被解释为条目确实没有图片。

#### K. 数量字段语义不统一

位置：

- adapters/base.py：SearchPageResult
- adapters/idp.py、adapters/kyohaku.py 等
- core/batch_download.py、core/idp_page_progress.py

total_found 在不同实现中可能表示本页条目数或整个搜索的总数，进度推进又依赖这个字段。

#### L. 注册回退会干扰诊断

位置：

- adapters/registry.py：resolve_adapter

未知地址默认回退 IDP 是历史兼容行为。新增候选适配器的验证不能使用这种回退证明匹配成功，应要求精确匹配指定适配器和 site_id。

---

## 3. 目标架构与任务状态

### 3.1 状态模型

建议新增 AdaptationStatus，至少支持：

| 状态 | 含义 | 后续行为 |
|---|---|---|
| discovering | 正在采集证据与推导规则 | 探测、保存证据 |
| draft | 候选配置或代码已生成 | 进入验证 |
| validating | 正在执行验证 | 保存逐项结果 |
| repairing | 正在修复可修正问题 | 生成新候选版本 |
| ready | 满足规定的功能与恢复验收 | 允许注册此版本 |
| blocked | 缺少登录或外部条件 | 保存缺失条件，待恢复 |
| unsupported | 当前策略无法实现所需能力 | 明确不支持的环节 |
| unresolved | 在修复预算内未通过 | 保存最终失败报告 |

can_search_images 只表达网站能力判断，不能代替任务状态和验收报告。

### 3.2 组件职责

| 组件 | 职责 |
|---|---|
| Discovery | 操作网站、采集证据、提出并验证规则 |
| Models | 定义配置、证据、能力、报告和状态契约 |
| Codegen | 根据合法配置和策略产生候选实现 |
| Strategy implementations | 执行 DOM、IIIF、API 或特殊操作 |
| Validator | 独立执行候选实现并判断结果 |
| Repair workflow | 根据失败类别修复或补充探索 |
| Installer | 安装精确通过验收的版本，失败时恢复 |
| Runtime pipeline | 继续复用公共下载、去重、记录和恢复 |

### 3.3 防止“假成功”的规定

- 模型不能自行写 passed=true 作为验收结果。
- 验收报告由验证程序写入，并绑定配置、代码和证据版本。
- 修复者不能通过修改测试期望、降低质量门槛或篡改证据使测试变绿。
- 在线验证时不得让模型临时完成候选适配器没有实现的关键操作。
- 验证失败、条件不足和能力不支持必须区分。
- 样本通过只能证明已测范围，不能宣称任意关键词、任意规模均已验证。

---

## 4. 数据契约：先确定字段含义

新增模型建议放在 core/site_adaptation/models.py。以下是设计要求，不是已经存在的类。

### 4.1 AdaptationRun

建议字段：

- run_id
- site_id
- entry_url
- task_requirements
- status
- workspace_dir
- candidate_version
- evidence_manifest
- latest_validation_report
- repair_attempts
- blocking_reason
- created_at / updated_at

site_id 应在任务边界规范化一次；所有子步骤使用规范化后的值。

### 4.2 观察事实与推导规则分离

EvidenceRecord 记录事实：

- evidence_id、run_id、stage
- requested_url、observed_url
- captured_at、file_path、sha256
- 页面或响应类型
- 条目样本 ID
- 探测使用的选择器与原始匹配数
- 必要的操作前后关联

SiteSpec 记录规则：

- 搜索请求构造方式
- 分页规则
- 条目身份与链接提取
- 详情就绪与元数据规则
- 图片解析策略
- 每条关键规则对应的 evidence_id

模型置信度可以保留用于排序，但不能代替通过/失败检查。

### 4.3 SiteSpec 的主要部分

| 部分 | 最低字段或含义 |
|---|---|
| schema_version | 配置版本及迁移边界 |
| site_id / site_label | 规范化标识和展示名称 |
| entry_url | 用户输入入口 |
| search | 已确认搜索 endpoint、关键词参数、固定参数、请求类型 |
| pagination | mode、参数、起始值、页大小规则 |
| items | 容器、相对链接选择器、标题、稳定 ID 提取 |
| detail | 页面就绪、详情标题、字段映射 |
| images | 已支持的策略类型及专属参数 |
| host_policy | 页面与资源允许域名 |
| runtime_requirements | 登录/会话引用及其他运行条件 |
| evidence_refs | 规则对应的证据 |
| validation_policy | 任务相关验收标准 |

### 4.4 示例配置形状

以下是虚构站点的结构示意，不是可直接用于现有网站的生产配置：

```json
{
  "schema_version": 1,
  "site_id": "example_archive",
  "entry_url": "https://example.org/",
  "search": {
    "endpoint": "https://example.org/search",
    "keyword_param": "q",
    "fixed_params": {"type": "image"}
  },
  "pagination": {
    "mode": "page",
    "param": "page",
    "first_value": 1,
    "limit_param": "limit"
  },
  "items": {
    "container_selector": ".result-card",
    "link_selector": "a.detail-link",
    "title_selector": ".card-title",
    "id_pattern": "/item/([0-9]+)"
  },
  "detail": {
    "ready_selector": ".item-detail",
    "title_selector": "h1",
    "metadata": {
      "author": {"selector": ".author", "read": "text"}
    }
  },
  "images": {
    "strategy": "dom_attribute",
    "selector": "a.original-image",
    "attribute": "href"
  }
}
```

### 4.5 强制校验规则

- 使用 Pydantic v2；不同策略采用有判别字段的模型，避免任意自由文本策略名。
- 关键字段缺失必须明确失败；可选能力用 None 或显式模式表示。
- None 表示不存在该参数，不能生成 TODO 参数名。
- 同时区分“不适用”与“还没有确认”；未确认的必要能力不能 ready。
- 未支持的 strategy 不能退化为通用 img 扫描。
- 元数据按“字段名 → 提取规则”表示，不遍历字典键当作选择器。
- 搜索卡片标题与详情标题使用不同字段。
- 明确 link_selector 相对于条目容器，或明确为页面级选择器；不得靠字符串是否包含 href 猜作用域。
- 图片属性必须显式说明：href、src、data-i 等。
- 使用正规的 URL 解析和编码；保留必要空参数、多值参数及固定条件，不直接字符串拼接所有 URL。
- 对有 fragment、表单或 SPA 状态的搜索，应明确策略支持边界。
- 会话敏感参数保持运行时绑定，不固化进生成代码和回归样本。
- task_requirements 决定所需图片质量；不能默认所有站点都必须是某个固定分辨率。

### 4.6 分页契约

首版：

- page：页码、起始值、参数名。
- offset：只有实际验证过偏移量换算后才启用。
- none：无分页。
- 未支持的 cursor、next_link、infinite_scroll：不能伪装成 page。

零起始偏移量的常见换算为：

```python
offset = (page - 1) * effective_page_size
```

必须验证服务端实际页大小、起始值及相邻页面内容；不能把用户请求的 limit 当成服务端一定采用的页大小。

后续游标支持需要扩展持久化 checkpoint，例如 continuation_token、next_url、页内条目 ID 等；旧的 page/start_index 通过兼容层保留。

### 4.7 提取结果与状态契约

逐步引入明确语义：

- page_item_count：本页已枚举的唯一条目数。
- search_total_count：整个搜索的总数，可未知。
- has_next：是否存在后续结果，可未知。
- page_state：正常结果、确认空结果、结束、登录页、错误页等。
- item_id：稳定的条目标识。
- image identity：同一作品的不同图片与同一图片的不同尺寸候选应可区分。
- resolution outcome：成功、确认无图、可重试失败、规则失效等。

现有 SearchPageResult、ItemImageResolution 可先通过适配层兼容。不要仅重命名字段而改变旧适配器行为。

---

## 5. 工作目录、证据和版本隔离

### 5.1 推荐布局

```text
generated/<site_id>/runs/<run_id>/
├── run.json
├── evidence/
│   ├── manifest.json
│   ├── home.html
│   ├── search_page_1.html
│   ├── search_page_2.html
│   ├── items/
│   └── responses/
├── candidate/
│   ├── site_spec.json
│   ├── adapters/
│   ├── sites/
│   └── tool_actions/
├── validation/
│   ├── report.json
│   ├── report.md
│   ├── samples/
│   └── runtime/
└── repairs/
```

布局可以结合现有 runner 精简，但以下目录必须明确隔离：

- 当前探索证据。
- 候选版本。
- 验证图片与进度。
- 正式下载结果。
- 安装备份。

### 5.2 证据要求

- 每次探索有独立 run_id。
- 检查 evidence_manifest 中的 run_id、stage 和哈希，不以文件存在作为充分条件。
- 保存 requested_url 和最终 observed_url，能识别重定向到登录页或其他页面。
- 第一页、第二页和详情页需要有可追溯关联。
- 保存原始 href 时，以记录的页面 URL 还原绝对地址。
- 浏览器另存为产生的本地资源路径不能直接当作线上图片 URL。
- DOM 无法包含的运行时数据，应采集必要响应或在在线验证中检查。
- 新会话应明确继承所需运行条件；日志和配置只记录会话引用，不嵌入敏感值。
- 旧 generated 目录不自动成为本次证据；迁移时登记来源并重新验证。
- 固定测试样本前检查体积、授权范围和敏感内容；不复制历史图片下载目录作为测试数据。

### 5.3 版本绑定

ValidationReport 应记录：

- run_id
- candidate_version
- spec_hash
- code_hashes
- evidence_manifest_hash
- validator_version
- task_requirements_hash 或等价配置摘要
- 测试环境摘要和时间
- 已完成、失败、未执行的检查

任何会影响行为的候选代码、配置或验收策略变更，都必须使旧通过报告失效。

---

## 6. 阶段 P0：修正确定性错误并阻止错误注册

### 6.1 修改任务

- [ ] 明确 entry_url、search_url、detail_url，不再共用一个 site_url 表达三种角色。
- [ ] 使用本次证据中已确认的 source2_url 分析搜索 endpoint 和固定参数。
- [ ] 对 source2_url 与保存页面身份进行验证；不机械相信字段名称。
- [ ] site_id 规范化一次，并贯穿生成、导入、注册、CLI 和进度文件。
- [ ] 参数不存在时用 None，禁止生成 TODO_KEYWORD_PARAM / TODO_PAGE_PARAM / TODO_LIMIT_PARAM。
- [ ] 正确处理 metadata 字典以及搜索/详情标题作用域。
- [ ] 明确工作目录参数，修正 output.parent.parent 引发的共享缓存路径。
- [ ] 生成阶段只创建候选，不在编译后立即写入正式注册。
- [ ] installed 只在安装完成后写入，ready 只由有效验收结果确定。
- [ ] 菜单加载与任务启动拒绝把未验证候选作为可用生成站点。
- [ ] 对未知图片策略输出明确错误。
- [ ] 建立最低限度的配置和离线验证入口。
- [ ] 将四组现有失败样本纳入诊断回归。

### 6.2 兼容要求

- 已有手工 IDP、LOC、京都、CADAI 适配器继续可用。
- 不自动删除旧生成文件或注册。
- 对没有验证信息的旧生成站点标记为 legacy_unverified 或等价状态，引导重验。
- 能重验并升级旧配置，但不能通过补写 ready 标记绕过验收。
- 旧 --install-root 参数可保留为兼容入口，但必须遵守相同验证门槛。
- 临时无法在线验证时只能交付 draft/offline_passed 等有限状态，不得 ready。

### 6.3 P0 验收

- 四组旧错误适配器能被验证器拦截并给出具体原因。
- Python 编译通过不再触发可用状态。
- Wikimedia、京都搜索 URL 与 site_id 的已知问题有针对性回归。
- 两个站点、两个运行批次的验证输出和进度互不混用。
- 原有手工适配器的相关导入和路由行为无回归。

---

## 7. 阶段 P1：增强探索工具，让判断可验证

### 7.1 探索步骤

1. 访问用户入口，确认页面可用性和当前会话条件。
2. 保存首页或初始页证据。
3. 执行真实搜索，记录地址、条件及必要请求信息。
4. 在搜索页提出并执行条目选择器探测。
5. 保存第一页条目 ID 样本。
6. 实际翻页，记录前后请求或 URL 变化及条目集合。
7. 打开多个真实条目详情页。
8. 确认标题、元数据和目标图片来源。
9. 如涉及查看器，记录必要操作、页面/标签页变化和就绪条件。
10. 生成 SiteSpec，并把关键规则关联到证据。
11. 必要证据不足时继续探索或报告缺失，不猜成已确认值。

关键词语言应适合网站，但应与用户任务保持一致。零结果只表示本次查询无结果，不能直接证明网站不支持图片搜索。

### 7.2 专用 action

复用项目现有 browser session 与 CDP 能力实现；下列名称是建议的新接口，不是现有可调用工具。

#### probe_selector

输入：

- stage
- selector
- scope 或 container_selector
- 需要读取的 text/attribute
- sample_limit

输出：

- 实际页面 URL
- 原始匹配数
- 有效链接数和唯一条目数
- 若干文本、href、ID 样本
- 语法错误或页面状态错误
- evidence_id

模型提交结构化参数，工具内部正确序列化后执行查询，避免直接拼接未经转义的 JS。

#### probe_pagination

输入：

- 已确认搜索条件
- 当前分页候选规则
- 首批与下一批的操作方式

输出：

- 前后 URL/请求摘要
- 前后条目 ID 集合或摘要
- 新条目数、重复数
- 页面标识及搜索条件是否一致
- 是否确实出现下一批结果
- 相关 evidence_id

两页不必完全无重叠；完全相同应触发进一步检查。若样本结果不足两页，应换足够多结果的查询或明确标记分页未覆盖。

#### probe_item_images

输入：

- 条目 ID、详情地址
- 图片策略候选
- 目标质量要求

输出：

- 实际所在页面
- 候选图片地址
- 每个地址来自的 DOM 属性、API 字段或 manifest 位置
- 详情与图片的关联证据
- 必要的查看器或标签页操作
- 是否存在未完成的前置步骤

#### validate_image_sample

在专门验证阶段执行少量样本下载，不启动大规模任务。

输出：

- 实际请求地址和最终地址
- 下载或解码错误
- 格式、尺寸、文件大小和内容哈希
- 条目对应关系
- 与任务质量要求的比较
- 样本文件位置

不能仅凭后缀或 HTTP 200 判为图片有效。

### 7.3 页面就绪

- 导航后确认到达预期页面或可接受重定向。
- 等待目标容器/数据条件，而非只依赖固定 sleep。
- 处理执行上下文因导航失效的情况。
- 图片策略应等待其依赖的属性或数据可用。
- 超时返回明确的 PAGE_NOT_READY，不伪装成无结果。
- 区分登录页、挑战页、站点错误页与真正空结果。

### 7.4 证据采集能力

需要时增加请求/响应观察，用于确认：

- 搜索请求参数。
- 分页或 continuation。
- manifest/API 地址。
- 原图或查看器资源来源。

只采集支撑规则的必要响应，不将会话凭证固化到适配器或测试样本。

### 7.5 P1 验收

- 模型提出零匹配选择器时，能得到失败反馈并重新选择。
- 分页判断有真实前后证据。
- 大图查看操作能够被记录，而不只写一句 notes。
- 无法确认必要规则时，状态不会进入 ready。
- 各条关键配置均可追溯到当前运行的证据。

---

## 8. 阶段 P2：生成器支持可执行策略

### 8.1 路径 A：配置驱动的普通 DOM 适配器

建议新增 adapters/configured_dom.py，执行已校验的 SiteSpec。

职责：

- 正确构造搜索地址。
- 识别搜索页。
- 等待搜索页面就绪。
- 按明确作用域提取条目、链接、ID、标题。
- 导航详情并等待就绪。
- 按字段映射读取元数据。
- 从指定属性提取图片地址。
- 将相对地址基于实际页面 URL 还原。
- 输出明确的提取结果和错误类型。

生成文件可以是绑定配置的轻量 SiteAdapter；公共行为修改集中在共享实现。

现有生成站点的 sites 和 tool_actions 包装可先保留，降低对 runner/tool registry 的改动范围。

### 8.2 路径 B：协议或平台策略

逐步支持：

- IIIF manifest 解析。
- 合适的平台 API，例如 MediaWiki 文件信息。
- 经真实样本验证的其他结构化响应。

IIIF 特别要求：

- 先审查 adapters/iiif.py 中带有 IDP 路径特征的判断。
- 使用多个真实 manifest 样本验证，按结构语义获取图片，而非只匹配 IDP URL。
- 明确已支持版本、服务形式与图片质量选择方式。
- 不能以类名为 IIIFAdapter 就宣称所有 IIIF 网站可用。

API 特别要求：

- 浏览器可继续用于探索、建立会话和必要交互。
- 提取与图片信息获取可由适配器内部调用接口。
- 当前页码流水线要求 API 结果映射到明确分页契约。
- 分页 token、请求限制和运行条件应通过证据验证后纳入策略。
- 使用外部 API 前查阅当前官方文档，不能从 DOM 猜测其请求契约。

### 8.3 路径 C：定制适配器

复杂网站允许生成或修正真正的 SiteAdapter 代码，例如：

```text
打开详情
  → 点击大图按钮
  → 识别新标签页或查看器
  → 等待资源
  → 解析图片及元数据
```

要求：

- 明确步骤、前置条件和失败点。
- 仍返回公共流水线所需结果。
- 在隔离候选目录中迭代。
- 候选自行完成整个流程，验证时不由模型临时补步骤。
- 出现多个相似实现后再抽取共享组件，不提前设计任意网页操作语言。

### 8.4 图片语义

- 任务可能要求封面、指定尺寸或最大可获得图片，配置要明确。
- 从缩略图推导大图地址需要真实下载证据。
- 同一图片的不同清晰度候选不应误算成多张不同图片。
- 候选排序不能替代实际下载成功检查。
- 原地址失败时，回退顺序和最终采用地址需可记录。
- 公共流水线继续以真实成功记录和内容校验判断目标完成度。

### 8.5 P2 验收

- image strategy 名称真正选择不同执行分支。
- metadata 和 title 规则实际生效。
- DOM、已有协议策略和定制实现能通过统一验证接口检查。
- 不支持的策略产生明确报告，不回退成未经验证的通用 img 扫描。
- 在京都同语言、同查询范围内完成第一个可重复的完整成功案例。

---

## 9. 验证器设计：四道独立门槛

建议入口：scripts/validate_site_adapter.py。核心逻辑放 core/site_adaptation/validation.py。

### 9.1 Gate 1：结构与导入

检查：

- 配置可以通过模型校验。
- 必要策略受支持、字段完整。
- 无未解决 TODO。
- site_id、文件、类和注册声明一致。
- Python 能编译。
- 候选适配器能独立加载。
- 对记录的搜索地址和构造地址，识别与解析一致。
- URL round-trip 检查之外，还必须与观察证据比较；错误构造和错误解析相互一致也不能通过。

只记录 structure_passed，不能 ready。

### 9.2 Gate 2：离线样本

DOM 网站：

- 验证选择器语法、匹配数和作用域。
- 检查条目链接和稳定 ID。
- 检查去重及 start_index/max_items 切片。
- 检查标题、元数据和图片提取。
- 使用记录的 URL 处理相对链接与 base 语义。
- 在受控浏览器测试页上运行候选实际提取逻辑，覆盖 Python 解析器无法代表的行为。

API/manifest 网站：

- 使用真实保存响应验证解析器。
- 没有 DOM 图片不自动意味着图片策略失败。
- 缺少必要运行时数据应记录为未覆盖，进入在线验证或补证据。

验证质量：

- 匹配数大于零只是必要条件之一。
- 校验抽取的 ID/链接属于已知结果样本。
- 排除导航、推荐和缩略图误匹配。
- 样本固定后可检查明确的预期 ID 集合，而非只检查“数量大于零”。

### 9.3 Gate 3：在线功能

在隔离目录、明确会话和小规模限制下直接执行候选：

1. 搜索一个已知有结果的查询。
2. 提取多个条目。
3. 实际进入下一批结果并验证新条目。
4. 对多个条目解析详情。
5. 下载少量真实图片。
6. 检查解码、尺寸、内容及条目归属。
7. 检查正常空结果与异常页面的区别。
8. 有条件时使用不同查询和未参与修复的条目验收。

建议默认样本为数个条目和两页结果，具体由站点和任务调整，不将固定数字视为充分的可靠性证明。

若条件不足，报告未验证项及原因；不能跳过后继续 ready。

### 9.4 Gate 4：公共批处理、恢复和集成

候选必须在正式注册前接入隔离的集成环境：

- 可以采用显式注入候选适配器/临时 registry。
- 如现有导入结构无法注入，可使用临时 staging 项目安装候选。
- 无论实现方式，不能先污染正式注册再做首次功能测试。

验证：

1. 导航 action 与 batch action 能在新进程加载。
2. 路由准确选中指定候选 site_id，不接受默认 IDP 回退。
3. 使用现有 run_search_page_batch 处理小批数据。
4. 停止并在新进程恢复。
5. 检查 image_record.jsonl、图片文件及页进度一致性。
6. 不重复保存相同图片或条目结果。
7. 未完成/可重试条目仍然可恢复。
8. 第二次运行使用独立且正确的站点输出目录。
9. 探索和下载进程间所需会话条件可重建。
10. 最终目标数量基于有效成功记录，不是原始文件数。

### 9.5 报告格式

新增 ValidationReport 和 ValidationCheck，至少包括：

- gate / stage
- check_id
- status：passed / failed / not_run / blocked
- error_code
- message
- field_path
- expected / actual
- evidence_refs
- retryability
- candidate hashes
- artifact paths

示例：

```json
{
  "status": "failed",
  "stage": "offline_search",
  "code": "SELECTOR_NO_MATCH",
  "field": "items.container_selector",
  "actual": {
    "selector": "div.list_result",
    "match_count": 0
  },
  "evidence": {
    "file": "evidence/search_page_1.html"
  }
}
```

同时输出 JSON 和简明 Markdown。JSON 供修复逻辑使用，Markdown 供用户检查。

---

## 10. 阶段 P3：根据失败报告自动修复

### 10.1 工作流伪代码

以下是目标流程示意，不是当前仓库可运行接口：

```python
candidate = build_candidate(spec)

for attempt in range(max_attempts):
    report = await validate(candidate, evidence)

    if report.passed:
        return install_verified_candidate(candidate, report)

    if report.requires_external_input:
        return mark_blocked(report)

    candidate = await repair_candidate(
        candidate=candidate,
        report=report,
        evidence=evidence,
    )

return mark_unresolved(report)
```

实际实现需要在配置修改后重新校验模型、生成新版本、使旧报告失效。

### 10.2 错误分类与处理

| 错误 | 示例 code | 处理 |
|---|---|---|
| 参数或路径错误 | SEARCH_URL_MISMATCH | 对照真实请求修正构造规则 |
| 选择器无匹配 | SELECTOR_NO_MATCH | 检查对应页面结构，重新探测 |
| 选择器匹配错误对象 | ITEM_IDENTITY_MISMATCH | 修正作用域与 ID 规则 |
| 翻页未生效 | PAGINATION_NO_PROGRESS | 补充分页证据 |
| 页面未就绪 | PAGE_NOT_READY | 修正等待条件或操作顺序 |
| 图片来源不正确 | IMAGE_SOURCE_MISMATCH | 修正提取策略 |
| 图片质量不满足 | IMAGE_QUALITY_FAILED | 查找真实大图来源或报告能力不足 |
| 元数据作用域错误 | METADATA_EXTRACTION_FAILED | 修正字段映射 |
| 登录状态缺失 | AUTH_REQUIRED | blocked，保留所需条件 |
| 网络暂时失败 | TRANSIENT_NETWORK_ERROR | 有限重试和退避 |
| 策略不支持 | UNSUPPORTED_STRATEGY | 定制实现或 unsupported |
| 模块/注册错误 | ADAPTER_IMPORT_FAILED | 修正命名、导入和包装 |
| 恢复或记录不一致 | RESUME_INVARIANT_FAILED | 修复公共或适配器状态契约 |

### 10.3 自动修复边界

- 机械错误由代码处理，例如 site_id 规范化。
- 模型主要处理需要网站理解的选择器、接口、查看器和元数据规则。
- 修复输入包含当前候选、具体失败报告、对应证据片段和任务要求。
- 先提供相关证据，避免把整仓库或巨量页面反复塞进上下文。
- 若现有证据不足，回到探索，不允许继续猜测。
- 每次修复记录修改内容、原因、版本和随后测试结果。
- 设置可配置的尝试次数、时间/请求预算；预算用尽报告 unresolved。
- 登录缺失等外部条件不能靠重复生成代码解决。
- 保留独立验收样本，不能只在参与修复的页面上通过。
- 不允许修复过程修改验证器判定标准来掩盖错误。

### 10.4 P3 验收

- 至少对选择器错误、URL 错误、等待错误验证一次完整修复闭环。
- 对登录缺失和不支持策略验证正确停止状态。
- 同一失败不会无限循环或不断重新注册。
- 修复后的候选必须重新经过受影响检查；最终发布前具有完整有效报告。
- 后续阶段失败时，前面检查结果可以辅助诊断，但不能抵消失败。

---

## 11. 运行时语义和兼容迁移

### 11.1 区分“已处理”与“解析失败”

建议明确 item outcome：

| 结果 | 是否可视为完成 |
|---|---|
| downloaded | 是 |
| already_recorded / duplicate | 是 |
| confirmed_no_image | 是，但记录证据与原因 |
| confirmed_excluded_by_task | 是，记录明确规则 |
| resolution_failed | 否 |
| page_not_ready | 否 |
| auth_required | 否 |
| retryable_download_failed | 否 |

空 image_urls 不能单独证明 confirmed_no_image。

迁移时先为新增策略使用严格结果契约，并为旧适配器定义清晰转换。不要在没有回归测试的情况下把所有旧空结果一律改成永久错误。

### 11.2 进度推进

涉及：

- core/batch_download.py
- core/idp_page_progress.py
- 适配器导航 action
- 记录与恢复配置

要求：

- 明确本页数量与搜索总量，不能混用 total_found。
- 一个条目尝试过不等于处理成功。
- 可重试失败进入持久化待重试状态，避免页内索引前移导致永久遗漏。
- 若推进下一页，未完成条目的 ID 和原因必须保留。
- 真正到达搜索结束但目标未满足，应报告结果耗尽，不无限请求空页。
- 连续页面条目签名相同应触发分页异常诊断。
- search 条件、site_id 和运行配置摘要与 checkpoint 绑定，避免跨查询恢复。
- 有重复项或部分失败时，恢复以稳定 ID/记录为依据补充页码索引。
- 总数量目标继续以经过校验的成功记录为准。

### 11.3 错误恢复不能一概当作会话问题

当前 extract_with_recovery 会对提取 RuntimeError 进行重载重试，并在最终错误中偏向上下文/挑战诊断。

新流程应区分：

- 明确的执行上下文失效：可重建/重试。
- 明确的选择器错误：规则诊断。
- 页面尚未就绪：等待策略。
- 登录或访问条件变化：blocked 或相应恢复。
- 确认零结果：正常结果状态。

不能对确定的选择器错误反复刷新页面并宣称是网络或验证挑战问题。

### 11.4 兼容已有适配器

- IDP、LOC、京都、CADAI 保留现有行为基线。
- 旧 progress 文件迁移要有版本与站点检查。
- 历史 idp_page_progress.json 回退不能误把其他站点的状态当成当前任务。
- 显式适配器加载用于候选验证，避免未知 URL 回退 IDP。
- 不将京都英文旧适配器与日文新样本的不同查询结果直接比较；先统一语言和查询范围。
- API/游标扩展以后再引入新的 checkpoint 能力，保留 v1 page/start_index 兼容方式。

---

## 12. 正式注册与安装

### 12.1 注册门槛

仅接受：

- 指定 candidate_version。
- 与当前配置、代码、证据一致的报告。
- 必要 gate 全部通过。
- 明确运行能力及任务质量范围。
- 已完成隔离环境的导入和工具集成验证。

编译、导入、模型自行声明成功都不能单独满足门槛。

### 12.2 安装步骤

1. 校验报告与候选版本匹配。
2. 计算完整变更清单，包括适配器文件和 registry/menu/task map 等。
3. 备份所有将被修改的已有文件，不只备份四个站点文件。
4. 写入候选内容与必要注册。
5. 新进程检查实际安装模块、工具名、路由与 manifest 一致。
6. 成功后写入 installed/ready 及验证报告引用。
7. 失败则恢复本次安装涉及的变更并保存失败报告。

### 12.3 幂等与回滚

- 同一版本重复安装不重复追加 import 或注册。
- 同一 site_id 的更新有版本信息和备份。
- 修改 registry 时验证目标位置存在，不依赖 replace 静默无效。
- 菜单不加载草稿或安装失败项。
- 新版本失败不破坏之前已验证版本。
- 安装前后冲突和用户修改必须检测并保留，不能无条件覆盖。

---

## 13. 建议文件组织

以下为建议，不要求一次性创建全部文件。优先复用现有代码，按阶段新增必要模块。

| 文件 | 职责 |
|---|---|
| runner.py | 总流程、状态、配置传递、验证通过后注册 |
| worker.py | 探索与 probe actions |
| scripts/site_codegen.py | 合法配置到候选实现 |
| core/site_adaptation/__init__.py | 新模块边界 |
| core/site_adaptation/models.py | 类型、证据、报告、状态 |
| core/site_adaptation/validation.py | 四类验证及报告 |
| core/site_adaptation/workflow.py | 生成、验证、修复编排 |
| core/site_adaptation/install.py | 若有必要，从脚本抽取安装、备份、回滚 |
| adapters/configured_dom.py | 普通 DOM 策略执行 |
| adapters/iiif.py | 经样本验证后扩展协议解析 |
| adapters/generic_config.py | 现有配置适配器兼容与演进 |
| scripts/validate_site_adapter.py | 独立验证 CLI |
| core/batch_download.py | 结果语义、精确错误分类、恢复 |
| core/idp_page_progress.py | 页和条目进度迁移 |
| adapters/registry.py | 精确候选匹配、验证状态与兼容注册 |
| tests/site_adaptation/ | 真实故障和流程回归 |
| skills/site-adapter-codegen/SKILL.md | 与已实现行为一致的操作指导 |

不另建独立下载项目；生成目录只存证据、候选、报告和任务产物。

---

## 14. 里程碑与完成标准

### M0：基线与计划确认

- [ ] 检查当前仓库状态与适用规则。
- [ ] 复现必要的四站离线诊断。
- [ ] 确定固定样本及其来源。
- [ ] 记录现有适配器相关基线。
- [ ] 说明哪些结论来自离线检查，哪些仍需在线验证。

交付：基线报告和明确的首版范围。

### M1：错误可见、注册受控

对应 P0。

- [ ] 修正 URL、site_id、可选参数和输出目录。
- [ ] 类型化配置与最低验证器。
- [ ] 阻止错误或未验证候选注册。
- [ ] 当前四组错误适配器被准确拒绝。
- [ ] 内置适配器无相关回归。

交付：可以单独运行的离线验证器及结构化报告。

M1 不要求四个站点立即全部成功；准确拒绝错误候选就是这一阶段的验收目标。

### M2：京都端到端成功

对应 P1、P2 和必要的运行时语义修正。

- [ ] 完成 probe_selector、分页和图片探测。
- [ ] 普通 DOM/已知京都图片策略可以执行。
- [ ] 在统一语言与查询范围中比较已知实现。
- [ ] 搜索、翻页、多个详情和图片样本通过。
- [ ] 通过公共批处理与新进程恢复验证。
- [ ] 验证报告绑定精确候选版本。
- [ ] 通过后安装，重复运行仍成功。

交付：第一个可重复的完整自动适配案例。

### M3：自动修复闭环

对应 P3。

- [ ] 结构化失败输入修复。
- [ ] 每次修复产生版本与报告。
- [ ] 可恢复错误自动处理。
- [ ] 条件不足和不支持能力明确停止。
- [ ] 独立样本验收，有限重试。

交付：可观察、可追溯、不会无限循环的自动修复流程。

### M4：扩展站点类型并稳定运行

- [ ] 评估并实现 Wikimedia 平台/API 路径。
- [ ] 完善 IIIF 真实样本支持范围。
- [ ] 实现国图查看大图所需的定制流程。
- [ ] 完善历史图片网的图片来源与会话验证。
- [ ] 提炼重复策略，补充回归。
- [ ] 逐级扩大批量验证规模，观察限流、重复、漏项和恢复。
- [ ] 对游标、无限滚动等新增能力设计 checkpoint 后再接入。

交付：多种网站类型的已验证适配器及明确的能力范围。

---

## 15. 测试、命令和报告要求

### 15.1 测试范围

应覆盖：

- URL 构造与真实证据匹配。
- site_id 在生成、导入、CLI、注册中一致。
- 可选参数不产生占位字段。
- 元数据字典和标题作用域。
- 候选选择器提取真实条目，不误选导航。
- 分页产生新条目并保留查询条件。
- 图片策略实际执行。
- 页面就绪及可重试错误。
- 登录页和空结果的区分。
- 真实图片解码、质量和条目对应。
- 无图、重复、失败三种进度语义。
- 不同站点/查询/运行目录隔离。
- 安装幂等、失败回滚、旧版本保留。
- 中断恢复、记录去重、结果耗尽。
- 原有适配器的相关行为。

### 15.2 不同测试层的定位

- 单元测试：配置、URL、规则解析、错误分类。
- 固定样本回归：已确认的四站故障及修复行为。
- 浏览器提取测试：候选实际 JS/DOM 行为。
- 在线小规模测试：当前真实网站操作和下载。
- 集成恢复测试：公共流水线、注册和跨进程恢复。

离线测试不能宣称验证了实时网站；在线样本成功也不能代替恢复检查。

### 15.3 CLI 设计建议

以下命令是待实现的接口示意，当前不能假设已经存在：

```powershell
uv run --no-sync python scripts/validate_site_adapter.py --candidate <candidate_dir> --evidence <evidence_dir> --mode offline
uv run --no-sync python scripts/validate_site_adapter.py --candidate <candidate_dir> --evidence <evidence_dir> --mode live
uv run --no-sync python scripts/validate_site_adapter.py --candidate <candidate_dir> --evidence <evidence_dir> --mode integration
uv run --no-sync pytest tests/site_adaptation -q
```

建议：

- 验证程序通过退出码表达通过、失败或条件不足，并写入报告。
- offline 默认不启动在线搜索或下载。
- live 和 integration 使用明确样本/请求范围与隔离输出目录。
- 参数设计最终与现有 CLI 风格一致，避免创建重复入口。
- 环境缺少依赖时按项目规则处理；不要为了审查自动更新整个环境。
- 实现后将这里的示意命令替换或补充为真实可执行命令。

### 15.4 检查执行顺序

1. 先运行与变更相关的最小检查。
2. 再运行受影响的适配器、注册、下载与恢复回归。
3. 出现新失败或修改扩大时补充相应范围。
4. 按项目要求执行 PR 前检查。
5. 所有未执行或失败的验证写明原因，不伪装为通过。

### 15.5 Agent 每个阶段的交付说明

至少报告：

- 完成了什么。
- 修改了哪些文件及原因。
- 哪些故障已复现并修正。
- 运行了哪些验证，实际结果是什么。
- 哪些在线行为尚未验证。
- 兼容性或迁移要求。
- 当前候选状态和下一阶段入口。

---

## 16. 最终完成定义与交接清单

仅当用户授权范围内的目标全部达成，才声明相应阶段或整个重构完成。

### 16.1 最低完整能力

- [ ] 初始入口、实际搜索和详情地址严格区分。
- [ ] 配置有类型，必要规则有证据。
- [ ] site_id 和目录贯穿一致。
- [ ] 探索能实际验证选择器、分页和图片来源。
- [ ] 生成器有真实策略分支。
- [ ] 不支持策略不会静默回退。
- [ ] 候选在隔离目录迭代。
- [ ] 验证覆盖结构、样本、在线功能与恢复。
- [ ] 验证器执行候选自身逻辑。
- [ ] 修复根据结构化失败进行，次数有限。
- [ ] 外部条件不足与代码失败可区分。
- [ ] 无图、重复、解析失败与暂时错误可区分。
- [ ] 本页数量与搜索总量语义统一。
- [ ] 可重试条目不会因推进进度永久丢失。
- [ ] 注册仅接受经过验证的精确版本。
- [ ] 安装可回滚且不重复注册。
- [ ] 原有手工适配器保持可用。
- [ ] 文档、skills、CLI 和实际行为一致。

### 16.2 后续 agent 的工作原则

1. 先让系统能判断对错，再扩大生成能力。
2. 优先修程序错误，不用模型更换掩盖模板缺陷。
3. 保存失败证据，用失败样本改进规则和测试。
4. 小规模完整成功后，再扩大网站类型和下载规模。
5. 公共组件的“通用”能力必须由不同真实样本支持。
6. 保留已建立的下载、去重、记录和恢复价值。
7. 不把一个网站或一个页面的成功推广成所有网站可用。
8. 缺少证据时补充探索，缺少能力时明确报告。

---

## 附录 A：项目内参考资料

- [适配器接口](../../adapters/base.py)
- [IDP 适配器](../../adapters/idp.py)
- [IIIF 解析](../../adapters/iiif.py)
- [配置 IIIF 适配器](../../adapters/generic_config.py)
- [京都适配器](../../adapters/kyohaku.py)
- [CADAI 适配器](../../adapters/cadai.py)
- [LOC 适配器](../../loc/adapters/loc.py)
- [生成脚本](../../scripts/site_codegen.py)
- [任务入口](../../runner.py)
- [探索与运行 worker](../../worker.py)
- [公共批处理](../../core/batch_download.py)
- [页进度](../../core/idp_page_progress.py)
- [站点注册](../../adapters/registry.py)
- [现有生成 skill](../site-adapter-codegen/SKILL.md)
- [站点适配参考](../../.claude/agents/adapt-site.md)
- [LOC skill](../loc-image-downloader/SKILL.md)
- [京都 skill](../kyohaku-image-downloader/SKILL.md)
- [CADAI skill](../cadai-image-downloader/SKILL.md)

## 附录 B：外部实现参考

以下为后续实现可查阅的官方资料；使用具体接口时重新核对当前文档与实际响应。

- [MediaWiki Imageinfo](https://www.mediawiki.org/wiki/API:Imageinfo)
- [IIIF Presentation API 3.0](https://iiif.io/api/presentation/3.0/)
- [Chrome DevTools Protocol](https://chromedevtools.github.io/devtools-protocol/)

## 附录 C：建议的第一条实施任务

> 阅读本规划和项目 AGENTS.md，检查当前工作区，复现四个生成适配器的离线基线。先实施 M1：修正实际搜索 URL、site_id、可选参数和输出目录；新增有类型的配置校验及离线验证入口；让未经验证或有明确错误的候选不能自动注册。保留已有适配器和用户修改。报告实际修改、验证结果与未覆盖项，再继续 M2。

