# 方案C：用 Scrapling 取证 + browser-use 揣证进站，绕过 Cloudflare

> 本文档描述完整的方案C实现。阅读后应能从零复现。

---

## 一、原理

```
┌─────────────────────────────────────────────────────────────────┐
│ 1. Scrapling (StealthyFetcher)                                  │
│    patchright + browserforge 指纹 → 自动通过 Cloudflare Turnstile│
│    产出 cf_clearance cookie → 写入 scripts/cf_storage.json       │
└────────────────────┬────────────────────────────────────────────┘
                     │ cf_storage.json (storage_state 格式)
                     ↓
┌─────────────────────────────────────────────────────────────────┐
│ 2. runner.py (supervisor)                                       │
│    读取 IDP_STORAGE_STATE → 传给 worker.py 子进程                │
└────────────────────┬────────────────────────────────────────────┘
                     │ IDP_STORAGE_STATE 环境变量
                     ↓
┌─────────────────────────────────────────────────────────────────┐
│ 3. worker.py (build_browser)                                    │
│    读取 IDP_STORAGE_STATE → 传入 Browser(storage_state=...)      │
│    同时提取 _meta.user_agent → 传入 Browser(user_agent=...)      │
└────────────────────┬────────────────────────────────────────────┘
                     │
                     ↓
┌─────────────────────────────────────────────────────────────────┐
│ 4. browser-use BrowserSession                                   │
│    StorageStateWatchdog 在 BrowserConnectedEvent 时              │
│    通过 CDP Storage.setCookies 注入 cf_clearance                 │
│    浏览器带着 cookie 访问目标站 → Cloudflare 放行                │
└─────────────────────────────────────────────────────────────────┘
```

**核心约束：`cf_clearance` 与签发它的出口 IP 绑定。** 取证和 browser-use 必须走同一出口 IP（都直连或都设同一代理）。

---

## 二、前置条件

1. **browser-use 项目** 位于 `D:\desktop\1\browser-use-main`
2. **Scrapling 库** 已克隆到 `D:\desktop\1\Scrapling`，且已用 `uv venv` + `uv sync` 安装依赖（含 `[fetchers]` extra）
3. Scrapling 解释器路径：`D:\desktop\1\Scrapling\.venv\Scripts\python.exe`
4. 目标网站有 Cloudflare 保护（如 `https://www.loc.gov/photos/`）

---

## 三、必须修补的文件

方案C 在 browser-use 上游有一个 bug：`_cdp_set_cookies()` 在浏览器刚连接时因 `agent_focus_target_id` 为 None 而静默跳过 cookie 注入。

### 修补 1：`browser_use/browser/session.py`

**文件**: `browser_use/browser/session.py`
**位置**: `_cdp_set_cookies` 方法（约 L2902）

**修改前**:
```python
async def _cdp_set_cookies(self, cookies: list[Cookie]) -> None:
    """Set cookies using CDP Storage.setCookies."""
    if not self.agent_focus_target_id or not cookies:
        return
```

**修改后**:
```python
async def _cdp_set_cookies(self, cookies: list[Cookie]) -> None:
    """Set cookies using CDP Storage.setCookies."""
    if not cookies:
        return
    # NOTE: Removed `agent_focus_target_id` guard — Storage.setCookies works
    # at the browser level and does not require a focused page target.
```

**原因**: `StorageStateWatchdog` 在 `BrowserConnectedEvent` 时调用 `_load_storage_state()` → `_cdp_set_cookies()`。此时 `agent_focus_target_id` 还是 None（page target 尚未 attach），cookie 被静默丢弃。`Storage.setCookies` 是浏览器级别 CDP API，不需要 page target。

### 修补 2：`runner.py`

**文件**: `runner.py`
**位置**: `_storage_state_path()` 函数（约 L592）

**修改前**:
```python
def _storage_state_path() -> Path:
    configured = os.environ.get('IDP_STORAGE_STATE', '').strip()
    return Path(configured) if configured else (BASE_DIR / 'cf_storage.json')
```

**修改后**:
```python
def _storage_state_path() -> Path:
    configured = os.environ.get('IDP_STORAGE_STATE', '').strip()
    if configured:
        return Path(configured)
    # 与 fetch_cf_cookie.py 的默认输出路径保持一致 (scripts/cf_storage.json)。
    # 如果 scripts/ 下不存在，回退到项目根目录 cf_storage.json（兼容旧版）。
    default = BASE_DIR / 'scripts' / 'cf_storage.json'
    if default.exists():
        return default
    return BASE_DIR / 'cf_storage.json'
```

**原因**: `fetch_cf_cookie.py` 的 `BASE_DIR` 是 `scripts/` 目录（因为它在 `scripts/` 下），默认输出到 `scripts/cf_storage.json`。而 runner.py 的 `BASE_DIR` 是项目根目录，原来默认读根目录下的 `cf_storage.json`。两个文件不是同一个，导致 runner 读到过期通行证。

### 修补 3：`runner.py`

**文件**: `runner.py`
**位置**: `auto_run_until_target()` 中设置 `IDP_STORAGE_STATE` 的位置（约 L694）

**修改前**:
```python
# 方案C:若启用了 Scrapling 取证(设了 IDP_SCRAPLING_PYTHON),让 main.py 子进程
# 读到 storage_state 路径,并在开跑前预取一次 cf_clearance 通行证.
if _scrapling_python() is not None:
    os.environ['IDP_STORAGE_STATE'] = str(_storage_state_path())
    ensure_cf_cookie(stop_event, reason='启动前预取')
```

**修改后**:
```python
# 方案C:让 main.py 子进程读到 storage_state 路径,注入 cf_clearance 通行证.
# 即使未配置 Scrapling 解释器(无自动刷新),只要 storage_state 文件存在(手动取证),
# 也透传给 worker.py 注入浏览器.
storage_path = _storage_state_path()
os.environ['IDP_STORAGE_STATE'] = str(storage_path)
if _scrapling_python() is not None:
    ensure_cf_cookie(stop_event, reason='启动前预取')
elif storage_path.exists():
    print(f"🍪 检测到手动取证的 cf_clearance 通行证 → {storage_path}，将注入浏览器", flush=True)
else:
    print(f"⚠️  storage_state 文件不存在({storage_path})，本次不注入 cf_clearance。请先运行 fetch_cf_cookie.py 取证。", flush=True)
```

**原因**: 原来只有设置了 `IDP_SCRAPLING_PYTHON` 才写入环境变量。用户手动取证后没设这个变量，导致 `IDP_STORAGE_STATE` 不会传递给 worker.py 子进程。

---

## 四、运行步骤

### 步骤 1：用 Scrapling 取证

用 **Scrapling 环境的 Python**（不是 browser-use 的 venv）运行取证脚本：

```bash
# 在 browser-use-main 目录下
D:\desktop\1\Scrapling\.venv\Scripts\python.exe scripts/fetch_cf_cookie.py
```

可选传参：
- 第一个参数为目标 URL（默认 `https://www.loc.gov/photos/?q=china+buddhist`）
- 环境变量 `IDP_CF_URL` 也可指定 URL

成功输出示例：
```
🛡️  方案C 取证开始:用 Scrapling StealthyFetcher 通过 Cloudflare
     url=https://www.loc.gov/photos/?q=china+buddhist
     ...
     HTTP status=200  cookies=15  用时=16.5s
     User-Agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 ...
     写入 storage_state → D:\desktop\1\browser-use-main\scripts\cf_storage.json
✅ 已取得 cf_clearance（过期约 2027-08-26 12:21:27）。
```

输出文件：`scripts/cf_storage.json`（storage_state 格式，含 cookies 和 `_meta.user_agent`）

### 步骤 2：运行 runner.py

用 **browser-use 环境的 Python** 运行：

```bash
cd D:\desktop\1\browser-use-main
.venv\Scripts\python.exe runner.py --resume
```

**可选参数**（用于自动刷新 cf_clearance）：

```bash
.venv\Scripts\python.exe runner.py --resume ^
  --scrapling-python "D:\desktop\1\Scrapling\.venv\Scripts\python.exe"
```

加了 `--scrapling-python` 后，runner 会在以下情况自动调用 `fetch_cf_cookie.py` 刷新通行证：
- 启动前预取
- 某轮无新增（疑似 cf_clearance 过期或被限流），强制刷新后重启

**不加** `--scrapling-python` 也可以，只要 `scripts/cf_storage.json` 存在且未过期，runner 会读取并注入。

### 步骤 3：验证

运行日志应显示：

```
🍪 检测到手动取证的 cf_clearance 通行证 → D:\...\scripts\cf_storage.json，将注入浏览器
...
（在 worker.py 子进程中）
🍪 注入 cf_clearance 通行证(storage_state):D:\...\scripts\cf_storage.json
⚠️  cf_clearance 与签发它的出口 IP 绑定,请确保本次出口 IP 与取证时一致.
🧬 对齐取证 User-Agent:Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 ...
```

Agent 导航到目标站后应**直接进入站点内容**，不会出现 Cloudflare 验证页。

---

## 五、数据流追踪（排查用）

| 步骤 | 文件 | 关键代码 | 验证标志 |
|------|------|---------|---------|
| 1. 取证 | `scripts/fetch_cf_cookie.py` | `StealthyFetcher.fetch(...)` | 日志 `✅ 已取得 cf_clearance` |
| 2. 输出 | `scripts/fetch_cf_cookie.py` | `out_path.write_text(json.dumps(storage_state))` | `scripts/cf_storage.json` 存在且含 `cf_clearance` cookie |
| 3. 路径解析 | `runner.py` `_storage_state_path()` | 优先 `scripts/cf_storage.json`，回退 `cf_storage.json` | 日志 `🍪 检测到手动取证...` |
| 4. 环境变量传递 | `runner.py` `auto_run_until_target()` | `os.environ['IDP_STORAGE_STATE'] = str(storage_path)` | 子进程 env 含 `IDP_STORAGE_STATE` |
| 5. 子进程 env | `runner.py` `run_main_subprocess()` | `env = {**os.environ.copy(), ...}` | 继承父进程 env |
| 6. worker 读取 | `worker.py` `build_browser()` | `storage_state_path = os.environ.get('IDP_STORAGE_STATE', '')` | 日志 `🍪 注入 cf_clearance 通行证(storage_state):...` |
| 7. Browser 构造 | `worker.py` `build_browser()` | `Browser(storage_state=storage_state, user_agent=cf_user_agent)` | 无报错 |
| 8. 运行时注入 | `browser_use/.../storage_state_watchdog.py` `_load_storage_state()` | 读取 JSON → `_cdp_set_cookies(cookies)` | debug log `Loaded storage state from:...` |
| 9. CDP 写入 | `browser_use/.../session.py` `_cdp_set_cookies()` | `Storage.setCookies(params={'cookies': cookies})` | **不再因 `agent_focus_target_id` 为 None 而跳过** |

---

## 六、常见问题

### Q: 取证成功但 browser-use 仍遇到 CF
**A**: 检查以下链路上的每一环：
1. `scripts/cf_storage.json` 中的 `cf_clearance_expires` 是否已过期？
2. runner 日志是否显示 `🍪 注入 cf_clearance 通行证`？路径是否正确？
3. `_cdp_set_cookies` 是否已修补（去掉 `agent_focus_target_id` 守卫）？
4. 出口 IP 是否一致（取证和 browser-use 走同一 IP）？

### Q: 取证脚本报错 `can't open file fetch_cf_cookie.py`
**A**: runner 的 `ensure_cf_cookie()` 调用 `fetch_cf_cookie.py` 时用的是 `BASE_DIR / 'fetch_cf_cookie.py'`（项目根目录），但脚本实际在 `scripts/` 下。如果你用 `--scrapling-python` 自动刷新，需要同时确认 `fetch_cf_cookie.py` 在 runner 能找到的位置。**手动取证不受影响**，直接用 `scripts/fetch_cf_cookie.py` 路径运行即可。

### Q: `cf_clearance` 过期了怎么办
**A**: 重跑步骤 1 取证，然后重跑步骤 2。如果设置了 `--scrapling-python`，runner 会自动检测过期并重取证。

### Q: 两个 Python 环境搞混了
**A**:
- **取证脚本**用 Scrapling 环境的 Python（`Scrapling/.venv/Scripts/python.exe`）
- **runner.py / worker.py**用 browser-use 环境的 Python（`browser-use-main/.venv/Scripts/python.exe`）
