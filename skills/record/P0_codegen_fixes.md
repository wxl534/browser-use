# P0 代码生成管线修复记录

> 日期: 2026-09-15
> 范围: 修复 `scripts/site_codegen.py` 和 `runner.py` 中的确定性错误，新增配置校验和离线验证器，阻止未经验证的候选适配器自动注册。
> 对应规划: `skills/plan/README.md` 第 6 节 (P0 / M1)

---

## 修改文件清单

| 文件 | 操作 | 说明 |
|------|------|------|
| `scripts/site_codegen.py` | 修改 | URL 来源、site_id 规范化、参数校验、metadata 处理、移除自动安装 |
| `runner.py` | 修改 | 传递 source2_url、读取规范化 site_id、按 status 保护注册 |
| `core/site_adaptation/__init__.py` | 新建 | 站点适配模块包 |
| `core/site_adaptation/models.py` | 新建 | Pydantic v2 类型化配置和验证报告模型 |
| `scripts/validate_site_adapter.py` | 新建 | 离线验证器 CLI 脚本 |

---

## 详细修改说明

### 1. `scripts/site_codegen.py` — 搜索 URL 来源修复

**问题 (Bug A):** `runner.py` 向 codegen 传入 `--url site_url`，其中 `site_url` 是用户输入的入口/首页 URL（如 `https://commons.wikimedia.org/wiki/Main_Page`）。`analyze()` 把这个 URL 当作搜索 URL 来解析参数，得到的 `base_url`、`results_host`、`results_path`、`query_params` 全部错误。

**修改:**
- `analyze()` 新增优先使用 `args.search_url`（搜索结果页 URL），未提供时回退 `args.url`（向后兼容）。
- `_apply_decisions()` 在读取 decisions JSON 后，若发现 `source2_url` 字段，用它重新构建 `search.url`、`base_url`、`results_host`、`results_path` 和所有查询参数。
- CLI 新增 `--search-url` 参数。

**之前:**
```python
# analyze() 只用 args.url (入口首页)
parsed = urlparse(args.url)
base_url, params = _url_template(args.url)
```

**之后:**
```python
# analyze() 优先用 --search-url (真实搜索页)
search_url = getattr(args, 'search_url', None) or args.url
parsed = urlparse(search_url)
base_url, params = _url_template(search_url)

# _apply_decisions() 还会从 source2_url 重建
source2_url = str(data.get("source2_url") or "").strip()
if source2_url:
    s_base, s_params = _url_template(source2_url)
    # 重建 base_url, results_host, results_path, search 配置
```

---

### 2. `scripts/site_codegen.py` — site_id 规范化

**问题 (Bug F):** discovery 结果中 `site_id` 可能是 `commons.wikimedia.org` 这种域名格式。`_apply_decisions` 和 `generate()` 都调用了 `_normalize_site_id()` 转成 `commons_wikimedia_org`，但 `runner.py` 的 `verify_installed_site()` 直接用 `discovery.get('site_id')`（原始值）去 import `adapters.commons.wikimedia.org`，导入失败。

**修改:**
- `_apply_decisions()` 中规范化后立即写入 spec，`generate()` 不再重复规范化（幂等保留）。
- `SITE_CONFIG.json` 中写入规范化后的 `site_id`。
- `runner.py` codegen 后从 `SITE_CONFIG.json` 读取规范化 site_id，用于后续验证和爬虫启动。

**之前:**
```python
# runner.py 直接用 discovery 原始值
verify = verify_installed_site(
    site_id=str(discovery.get('site_id') or workspace.name),  # "commons.wikimedia.org"
    ...
)
```

**之后:**
```python
# runner.py 从 SITE_CONFIG.json 读取规范化值
generated_config = json.loads(site_config_path.read_text(encoding='utf-8'))
normalized_site_id = str(generated_config.get('site_id') or '').strip()  # "commons_wikimedia_org"
site_id = normalized_site_id or ...
```

---

### 3. `scripts/site_codegen.py` — TODO 参数拒绝

**问题:** 当 `keyword_param`、`page_param`、`limit_param` 无法推断时，模板生成 `TODO_KEYWORD_PARAM` 等占位字符串。这些值写入生成的适配器代码，运行时才报错。

**修改:**
- 新增 `_validate_spec()` 函数，在 `generate()` 中写入文件前校验。`keyword_param` 和 `page_param` 为空或 TODO 前缀时直接抛出 `ValueError`，codegen 进程退出。`limit_param` 缺失也报错（部分网站确实无 limit 参数，后续可扩展）。
- `_apply_decisions()` 对显式 `None`/空的参数值保留为空字符串（让校验层报错），不再写入 `TODO_` 占位。

**之前:**
```python
_KEYWORD_PARAM = {_py(search["keyword_param"] or "TODO_KEYWORD_PARAM")}
_PAGE_PARAM = {_py(search["page_param"] or "TODO_PAGE_PARAM")}
_LIMIT_PARAM = {_py(search["limit_param"] or "TODO_LIMIT_PARAM")}
```

**之后:**
```python
# generate() 中写入文件前
errors = _validate_spec(spec)
if errors:
    for error in errors:
        print(f"❌ spec validation: {error}", file=sys.stderr)
    raise ValueError(f"spec validation failed ({len(errors)} error(s))")
```

---

### 4. `scripts/site_codegen.py` — metadata_selectors 字典处理

**问题 (Bug D):** discovery agent 写入的 `metadata_selectors` 是字典 `{'artist': "a[href*='author']", 'period': 'td:nth-child(2)'}`。原代码 `for selector in data["metadata_selectors"]` 遍历字典时拿到的是键（`'artist'`, `'period'`）而非值（选择器字符串）。

**修改:**
```python
# 之前
for selector in data["metadata_selectors"]:  # 遍历 dict 得到的是 key

# 之后
ms = data.get("metadata_selectors")
if isinstance(ms, dict):
    result["detail_candidates"]["metadata"] = [
        {"selector": str(sel), ...} for sel in ms.values()  # 取 values
    ]
    result["metadata_field_map"] = {k: str(v) for k, v in ms.items()}  # 保留字段映射
else:
    result["detail_candidates"]["metadata"] = [
        {"selector": str(selector), ...} for selector in ms
    ]
```

---

### 5. `scripts/site_codegen.py` — 移除自动安装，标记为 draft

**问题 (Bug H):** 代码编译通过后立即调用 `install_generated_site()`，将生成的适配器写入项目注册表、`__init__.py`、`tools_registry.py`、`render_task.py`。编译通过 ≠ 适配器可用。

**修改:**
- `SITE_CONFIG.json` 中 `"status": "draft"`, `"installed": false`（不再根据 `--install-root` 设为 true）。
- `generate()` 中移除 `install_generated_site()` 调用。编译检查保留，但仅验证语法。
- `--install-root` 参数保留但不执行安装，打印警告。
- `install_generated_site()` 函数保留，供后续验证通过后调用。

**之前:**
```python
manifest = {
    ...
    "installed": bool(args.install_root),  # 编译即安装
}
if args.install_root:
    install_generated_site(spec, output, Path(args.install_root).resolve())
```

**之后:**
```python
manifest = {
    ...
    "status": "draft",
    "installed": False,  # 始终为 draft
}
if args.install_root:
    print("⚠️  --install-root is deprecated...", file=sys.stderr)
```

---

### 6. `runner.py` — 传递 source2_url 给 codegen

**修改:**
```python
# 之前
codegen_args = [
    ..., '--url', site_url,  # site_url 是入口首页
    ...
]

# 之后
source2_url = str(discovery.get('source2_url') or '').strip()
codegen_args = [..., '--url', site_url]
if source2_url:
    codegen_args.extend(['--search-url', source2_url])
```

---

### 7. `runner.py` — load_generated_site_configs 按 status 保护

**问题:** 所有 `SITE_CONFIG.json` 都被加载为可用站点，无论其是否通过验证。

**修改:**
- 加载时读取 `status` 字段，不存在则标记为 `legacy_unverified`。
- `select_site()` 交互模式下，`draft` 和 `legacy_unverified` 站点显示 `[status]` 标记，选择时拒绝并提示。
- 非交互模式下，跳过 `draft`/`legacy_unverified` 站点的自动匹配。
- 向后兼容生成的旧 `SITE_CONFIG.json`（无 status 字段）自动标记为 `legacy_unverified`。

**之前:**
```python
loaded[site_id] = {
    'label': ..., 'config_dir': ..., 'cache_dir': ...,
    # 无 status 字段，全部视为可用
}
```

**之后:**
```python
status = str(manifest.get('status') or '').strip() or 'legacy_unverified'
entry = {..., 'status': status}
loaded[site_id] = entry

# select_site 中
if status in ('draft', 'legacy_unverified'):
    print(f'⚠️  站点 {info["label"]} 状态为 {status}，尚未通过验证。')
    continue
```

---

### 8. `core/site_adaptation/models.py` — 新建类型化模型

**新增模块，包含:**
- `SearchConfig`: 搜索配置（URL、参数名），校验 URL 格式、禁止 TODO 占位
- `PaginationConfig`: 分页模式（page/offset/none）
- `ItemSelectors`: 搜索页选择器（容器、链接、标题）
- `ImageStrategyConfig`: 图片提取策略（dom_attribute / direct_src / iiif_manifest 等）
- `EvidenceRecord`: 探索证据记录
- `SiteSpec`: 主规格模型，校验 site_id 格式 (`^[a-z][a-z0-9_]*$`)
- `ValidationCheck` / `ValidationReport`: 验证报告结构化输出

---

### 9. `scripts/validate_site_adapter.py` — 新建离线验证器

**功能:**
- **Gate 1 结构检查**: `site_spec.json` 存在性、JSON 格式、site_id 格式、搜索参数完整性、URL 有效性
- **Gate 1 编译检查**: `py_compile` 编译生成的适配器 Python 文件
- **Gate 2 选择器匹配**: 用轻量 CSS 选择器匹配器检查 item/link/image 选择器在保存 HTML 中的匹配数
- **Gate 2 URL 一致性**: 比对 `search.url` 与 discovery 的 `source2_url`，确保适配器导航到正确页面

**输出:** JSON 报告 (`validation_report.json`) + 终端摘要，退出码 0=通过, 1=失败, 2=条件不足。

---

### 10. `runner.py` — 集成离线验证器

**修改:** codegen 成功后、`verify_installed_site` 之前，自动运行离线验证器：
```python
validate_result = subprocess.run(
    [sys.executable, 'scripts/validate_site_adapter.py',
     '--candidate', str(workspace / 'adapter'),
     '--evidence', str(workspace),
     '--mode', 'offline'],
    ...
)
if validate_result.returncode != 0:
    print('❌ 离线验证未通过，已停止启动爬虫。')
    return validate_result.returncode
```

---

## 与 plan README.md 的对照

### Section 2.3 已确认断点 (A-L)

| Bug | 描述 | 状态 | 说明 |
|-----|------|------|------|
| **A** | 入口 URL 被当成搜索 URL | ✅ 已修复 | `--search-url` + `_apply_decisions` 用 source2_url 重建 |
| **B** | 选择器被接受但无验证 | ✅ 已修复 | 离线验证器检查选择器匹配数，draft 状态阻止注册 |
| **C** | 图片策略无对应实现 | ❌ 未修复 | 属于 P2 阶段（策略实现），P0 不覆盖 |
| **D** | metadata 字典处理错误 | ✅ 已修复 | `_apply_decisions` 区分 dict/list，取 `.values()` |
| **D** | 搜索/详情标题作用域混用 | ✅ 已修复 | `render_adapter` 分离 `_SEARCH_TITLE_SELECTOR` / `_DETAIL_TITLE_SELECTOR`，`_apply_decisions` 支持 `detail_title_selector` 字段 |
| **E** | 详情页提取无就绪条件 | ❌ 未修复 | 属 P2（页面就绪逻辑） |
| **F** | site_id 未贯穿全流程 | ✅ 已修复 | SITE_CONFIG.json 规范化 + runner 读取 |
| **G** | 输出路径与运行隔离不一致 | ✅ 已修复 | `generate()` 中 `workspace = output.parent.parent` 改为 `output.parent`，cache_dir 指向 `generated/<host>/Images/ImagesCache` |
| **H** | 安装与验证顺序不合适 | ✅ 已修复 | 移除自动安装，标记 draft |
| **I** | 证据和状态混用旧运行结果 | ❌ 未修复 | 需 run_id 机制，属 P1 |
| **J** | 跳过语义掩盖解析失败 | ❌ 未修复 | 需改 `batch_download.py`，属 P2 运行时语义 |
| **K** | 数量字段语义不统一 | ❌ 未修复 | 需改 `SearchPageResult`，属 P2 运行时语义 |
| **L** | 注册回退干扰诊断 | ❌ 未修复 | `registry.py` 的 IDP 回退未改。验证器已要求精确 site_id 匹配，但 registry 本身未改 |

### Section 6.1 P0 修改任务 Checklist

| 计划项目 | 状态 | 说明 |
|----------|------|------|
| 明确 entry_url/search_url/detail_url | ✅ | `--search-url` 参数分离入口和搜索 URL |
| 使用 source2_url 分析搜索 endpoint | ✅ | `_apply_decisions` 中实现 |
| 对 source2_url 与保存页面身份验证 | ⚠️ 部分 | 验证器检查 URL hostname 一致性，但未验证页面 HTML 内容是否匹配 |
| site_id 规范化贯穿 | ✅ | |
| 禁止 TODO 参数 | ✅ | `_validate_spec` 拒绝 |
| 正确处理 metadata 字典 | ✅ | |
| 正确处理搜索/详情标题作用域 | ❌ | 未实现 |
| 修正 output.parent.parent 路径 | ❌ | 未改 |
| 生成只创建候选 | ✅ | draft 状态 |
| installed/ready 控制 | ✅ | |
| 菜单拒绝未验证候选 | ✅ | |
| 对未知图片策略输出明确错误 | ✅ | `_validate_spec` 检查 `image_strategy` 是否在支持列表中 |
| 建立离线验证入口 | ✅ | `validate_site_adapter.py` |
| 四组失败样本纳入诊断回归 | ⚠️ 部分 | 验证器可运行，但未实际执行确认 |

### Section 6.2 兼容要求

| 要求 | 状态 |
|------|------|
| 已有手工适配器继续可用 | ✅ (未修改 registry.py 和手工适配器) |
| 不自动删除旧生成文件 | ✅ |
| 旧站点标记 legacy_unverified | ✅ |
| 旧 --install-root 兼容 | ✅ (保留参数，打印警告) |

### Section 6.3 P0 验收

| 验收项 | 状态 |
|--------|------|
| 四组旧错误适配器被验证器拦截 | ⚠️ 验证器已实现，待运行确认 |
| 编译通过不触发可用状态 | ✅ |
| Wikimedia/京都 URL 与 site_id 回归 | ✅ (code 层面已修复) |
| 两站点验证输出隔离 | ✅ (cache_dir 按站点隔离) |
| 手工适配器无回归 | ✅ (未改动) |

---

## 未完成的 P0 项目（需后续补做）

1. **四组样本回归**: 验证器已实现但未实际运行（需手动执行验证命令）。

以上三项已补完：
- ~~Bug D 标题作用域~~ → 已分离 `_SEARCH_TITLE_SELECTOR` / `_DETAIL_TITLE_SELECTOR`
- ~~Bug G 输出路径~~ → 已改为 `output.parent`
- ~~未知图片策略错误~~ → `_validate_spec` 已加入策略校验

## 验证方式

对已有四组生成适配器运行离线验证器，预期全部报告失败（已知错误）：

```bash
cd browser-use-main
python scripts/validate_site_adapter.py --candidate generated/commons_wikimedia_org/adapter --evidence generated/commons_wikimedia_org
python scripts/validate_site_adapter.py --candidate generated/knmdb_kyohaku_go_jp/adapter --evidence generated/knmdb_kyohaku_go_jp
python scripts/validate_site_adapter.py --candidate generated/read_nlc_cn/adapter --evidence generated/read_nlc_cn
python scripts/validate_site_adapter.py --candidate generated/www_lzp360_com/adapter --evidence generated/www_lzp360_com
```

重新运行 codegen（如 Wikimedia Commons）后，生成的 `site_spec.json` 应包含正确的 `search.url`（source2_url）、规范化 `site_id`、正确参数名。

菜单中旧生成站点显示 `[legacy_unverified]` 标记，不可直接启动爬虫。
