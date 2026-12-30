import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / 'core'))
sys.path.insert(0, str(Path(__file__).resolve().parent / 'scripts'))


from core.paths import DATA, TASK_DIR, TEMPLATES, RUNTIME, configure_logs, headless_default, cache_path
configure_logs()

from browser_use import ActionResult, Agent, Browser, ChatOpenAI, Tools
from browser_use.browser import ProxySettings
from browser_use.llm.exceptions import ModelAuthBlockedError
from browser_use.llm.messages import UserMessage
from pydantic import BaseModel, Field, ValidationError
from idp_page_progress import select_next_page
from task_parse import (
    extract_search_keyword,
    extract_target_image_count,
    keyword_title_prefix,
)
from cache_layout import (
    cache_has_content,
    count_downloaded_records,
    process_is_running,
)

# 从独立的工具注册模块导入
from tools_registry import (
    _run_scrapling_cloudflare_solver,
    _detect_human_verification,
    configure_runtime_paths,
    format_download_validation_report,
    tools,
    validate_download_artifacts,
)

# worker.py 用退出码 3 表示 LLM 端点被网关拦截(致命)
LLM_BLOCKED_EXIT_CODE = 3
# worker.py 用退出码 4 表示本轮因 Cloudflare 拦截中途退出,runner 应刷新 cookie 后重跑
CF_BLOCKED_EXIT_CODE = 4

# 项目根目录(基于脚本位置,不再硬编码)
BASE_DIR = Path(__file__).resolve().parent

# 全局标志:用于控制是否退出
should_quit = False

from core.agent_workspace import IMAGE_EXTENSIONS, CACHE_BASE_NAME, site_tools
LOG_ROTATE_THRESHOLD_BYTES = 50 * 1024 * 1024



class AdapterDecisionsInput(BaseModel):
    """Structured input for discovery decisions; prevents empty JSON calls."""
    site_id: str = Field(min_length=1)
    site_label: str = Field(min_length=1)
    keyword: str = Field(min_length=1)
    keyword_param: str = Field(min_length=1)
    page_param: str = ''
    limit_param: str = ''
    item_selector: str = Field(min_length=1)
    item_link_selector: str = Field(min_length=1)
    title_selector: str = Field(min_length=1)
    image_selector: str = Field(min_length=1)
    metadata_selectors: dict[str, str] | list[str] = Field(default_factory=dict)
    image_strategy: str = Field(min_length=1)
    allowed_host_suffixes: list[str] = Field(min_length=1)
    notes: str = Field(min_length=1)


class CfWatchdog:
    """
    后台线程:每 30s 检查当前浏览器页面是否被 Cloudflare 拦截.
    连续 2 次检测到 CF 挑战页时,设置 should_quit=True 并标记 cf_blocked=True,
    迫使 agent 退出本轮,交由 runner.py 刷新 cookie 后重跑.

    完全可选:仅当配置了 BROWSER_USE_SCRAPLING_PYTHON(自动取证) 或存在 storage_state 文件时启用.
    """

    def __init__(self, browser_session, should_quit_flag):
        self._browser = browser_session
        self._should_quit = should_quit_flag
        self._running = False
        self._cf_blocked = False
        self._thread: threading.Thread | None = None
        self._consecutive_hits = 0
        self._poll_seconds = 30
        self._threshold = 2  # 连续 N 次检测到 CF 才触发退出

    @classmethod
    def should_enable(cls) -> bool:
        """仅当有 CF 取证能力或 storage_state 文件时才启用看门狗."""
        has_scrapling = bool(os.environ.get('BROWSER_USE_SCRAPLING_PYTHON', '').strip())
        has_storage = bool(os.environ.get('BROWSER_USE_STORAGE_STATE', '').strip())
        return has_scrapling or has_storage

    def start(self) -> None:
        if not self.should_enable():
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name='cf-watchdog')
        self._thread.start()
        print('🐕 CF 看门狗已启动(每 {}s 检查一次,连续 {} 次拦截则退出本轮)'.format(
            self._poll_seconds, self._threshold), flush=True)

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)

    @property
    def cf_blocked(self) -> bool:
        return self._cf_blocked

    def _loop(self) -> None:
        import time as _time
        while self._running:
            _time.sleep(self._poll_seconds)
            if self._should_quit():
                break
            try:
                import asyncio as _asyncio
                loop = _asyncio.new_event_loop()
                try:
                    result = loop.run_until_complete(self._check_once())
                finally:
                    loop.close()

                if result:
                    self._consecutive_hits += 1
                    print(
                        f'🐕 [CF 看门狗] 检测到 Cloudflare 拦截页 '
                        f'(连续 {self._consecutive_hits}/{self._threshold})',
                        flush=True,
                    )
                    if self._consecutive_hits >= self._threshold:
                        self._cf_blocked = True
                        print(
                            '🐕 [CF 看门狗] 连续 {} 次检测到 CF 拦截,判定 cookie 过期 — '
                            '设置 should_quit=True,退出本轮让 runner 刷新 cookie'.format(
                                self._threshold),
                            flush=True,
                        )
                        # 通过全局标志退出 agent
                        global should_quit
                        should_quit = True
                        self._running = False
                else:
                    self._consecutive_hits = 0
            except Exception:
                # 看门狗异常不影响主流程,仅重置计数器
                self._consecutive_hits = 0

    async def _check_once(self) -> bool:
        """返回 True 表示当前页面是 CF 挑战页."""
        try:
            state = await _detect_human_verification(self._browser)
            return bool(state.get('is_challenge'))
        except Exception:
            return False


def _build_proxy_from_env() -> ProxySettings | None:
    """从环境变量构造代理配置(攻击 Cloudflare 的 L1 IP 信誉层).

    住宅/移动代理可在 IP 被 Cloudflare 标记后换一个干净 IP,使信誉计数器清零.
    仅当设置了 BROWSER_USE_PROXY_SERVER 时启用,否则返回 None(直连,保持现有行为).
    """
    server = os.environ.get('BROWSER_USE_PROXY_SERVER', '').strip()
    if not server:
        return None
    return ProxySettings(
        server=server,
        bypass=os.environ.get('BROWSER_USE_PROXY_BYPASS', '').strip() or None,
        username=os.environ.get('BROWSER_USE_PROXY_USERNAME', '').strip() or None,
        password=os.environ.get('BROWSER_USE_PROXY_PASSWORD', '').strip() or None,
    )


def build_browser(image_dir) -> Browser:
    """构造 Browser 实例,优先使用真实 Chrome profile 以绕过 Cloudflare 人机验证.

    Cloudflare Turnstile 的判定主要发生在后台指纹 + IP 信誉层,而非"点击复选框"本身.
    用真实 Chrome(带真实 cookie/历史/cf_clearance 的 user_data_dir)出场,指纹与信誉
    双过关后,目标网站通常会静默放行,甚至不弹验证页--这是不花钱,最可能见效的方案.

    通过环境变量配置(不设置则完全回退到原 Chromium + 本地 browser_profile 行为):
      - BROWSER_USE_CHROME_EXECUTABLE:真实 Chrome 可执行文件路径
          (Windows 默认: C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe)
      - BROWSER_USE_CHROME_USER_DATA_DIR:真实 Chrome 用户数据目录
          (Windows 默认: %LOCALAPPDATA%\\Google\\Chrome\\User Data)
      - BROWSER_USE_CHROME_PROFILE_DIRECTORY:profile 子目录名(默认 'Default')
      - BROWSER_USE_PROXY_SERVER 等:可选住宅代理(见 _build_proxy_from_env)

    注意:使用真实 Chrome 的 user_data_dir 前,必须先完全关闭 Chrome,否则会因
    profile 被占用而启动失败.建议为爬虫单独建一个已登录过目标站点的 profile 目录.
    """
    proxy = _build_proxy_from_env()

    # 主方案:注入 Scrapling 取得的 cf_clearance 等 cookie(storage_state),
    # 让浏览器揣着"已通过人机验证的通行证"进站,跳过 Cloudflare Turnstile.
    # 由 fetch_cf_cookie.py 产出;未设置或文件不存在则忽略(零破坏回退).
    storage_state = None
    cf_user_agent = None
    storage_state_path = os.environ.get('BROWSER_USE_STORAGE_STATE', '').strip()
    if storage_state_path:
        if Path(storage_state_path).exists():
            try:
                state_data = json.loads(Path(storage_state_path).read_text(encoding='utf-8'))
            except (json.JSONDecodeError, OSError):
                state_data = {}
            has_cf_clearance = any(
                isinstance(cookie, dict) and cookie.get('name') == 'cf_clearance'
                for cookie in state_data.get('cookies', [])
            )
            is_failed_capture = state_data.get('_meta', {}).get('status') in {403, 429} and not has_cf_clearance
            if is_failed_capture:
                print(f"⚠️ storage_state 是 HTTP {state_data.get('_meta', {}).get('status')} 且没有 cf_clearance，忽略：{storage_state_path}")
            else:
                storage_state = storage_state_path
                print(f"🍪 注入 cf_clearance 通行证(storage_state):{storage_state_path}")
                print("⚠️  cf_clearance 与签发它的出口 IP 绑定,请确保本次出口 IP 与取证时一致.")
            # cf_clearance 轻度绑 UA:复用取证时的 User-Agent,避免 Cloudflare 拒收通行证.
            if not is_failed_capture:
                _meta = state_data.get('_meta', {})
                cf_user_agent = (_meta or {}).get('user_agent') or None
            if cf_user_agent:
                print(f"🧬 对齐取证 User-Agent:{cf_user_agent}")
        else:
            print(f"⚠️  BROWSER_USE_STORAGE_STATE 指向的文件不存在：{storage_state_path}，本次不注入 cookie")

    executable_path = os.environ.get('BROWSER_USE_CHROME_EXECUTABLE', '').strip()
    user_data_dir = os.environ.get('BROWSER_USE_CHROME_USER_DATA_DIR', '').strip()

    use_real_chrome = bool(executable_path and user_data_dir)
    if use_real_chrome and not Path(executable_path).exists():
        print(f"⚠️  BROWSER_USE_CHROME_EXECUTABLE 指向的文件不存在：{executable_path}，回退到内置 Chromium")
        use_real_chrome = False

    if use_real_chrome:
        profile_directory = os.environ.get('BROWSER_USE_CHROME_PROFILE_DIRECTORY', 'Default').strip() or 'Default'
        print(
            "🛡️  使用真实 Chrome profile 以绕过人机验证:"
            f"\n     executable_path={executable_path}"
            f"\n     user_data_dir={user_data_dir}"
            f"\n     profile_directory={profile_directory}"
            + (f"\n     proxy={proxy.server}" if proxy else "")
        )
        print("⚠️  请确保已完全关闭该 Chrome,否则 profile 被占用会启动失败.")
        return Browser(
            executable_path=executable_path,
            user_data_dir=user_data_dir,
            profile_directory=profile_directory,
            channel='chrome',
            headless=headless_default(),
            enable_default_extensions=False,
            downloads_path=str(image_dir),
            proxy=proxy,
            storage_state=storage_state,
            user_agent=cf_user_agent,
        )

    # 回退:内置 Chromium + 项目内 browser_profile(与原行为一致)
    if proxy:
        print(f"🌐 使用代理（内置 Chromium）：{proxy.server}")
    # storage_state 已经负责会话状态；不要再与固定 profile 同时使用。
    browser_args = [] if storage_state else [f'--user-data-dir={RUNTIME / "browser_profile"}']
    return Browser(
        args=browser_args,
        headless=headless_default(),
        enable_default_extensions=False,
        downloads_path=str(image_dir),  # 下载文件保存到 image 目录
        proxy=proxy,
        storage_state=storage_state,
        user_agent=cf_user_agent,
    )


from core.agent_workspace import (
    archive_cache,
    select_active_cache_dir,
    write_run_lock,
    read_task_file,
    build_agent_run_limits,
    backup_runtime_state,
    prepare_runtime_state,
    count_existing_image_files,
)


def ask_resume_from_checkpoint(base_dir: Path) -> bool:
    """
    启动时询问是否保留上次记录并从断点续跑.
    未设置 BROWSER_USE_RESUME_RUN 时必须明确输入 y 或 n,避免误按回车走错流程.
    """
    env_value = os.environ.get('BROWSER_USE_RESUME_RUN', '').strip().lower()
    if env_value in {'1', 'true', 'yes', 'on'}:
        print("♻️  BROWSER_USE_RESUME_RUN=1:自动选择从上次断点继续")
        return True
    if env_value in {'0', 'false', 'no', 'off'}:
        print("🆕 BROWSER_USE_RESUME_RUN=0:自动选择开启新流程")
        return False

    cache_dir = base_dir / 'Images' / CACHE_BASE_NAME
    record_file = cache_dir / 'image_record.jsonl'
    image_dir = cache_dir
    if not record_file.exists():
        record_file = base_dir / 'browseruse_agent_data' / 'image_record.jsonl'
        image_dir = base_dir / 'image'
    existing_count = 0
    if record_file.exists():
        existing_count = count_downloaded_records(record_file)
        image_count = count_existing_image_files(image_dir)
        print(f"\n📌 检测到上次运行状态：{record_file}（downloaded={existing_count}，本地图片={image_count}）")
    else:
        image_count = count_existing_image_files(image_dir)
        if image_count:
            print(f"\n📌 未检测到上次图片记录，但 image 目录已有 {image_count} 个图片文件")
        else:
            print("\n📌 未检测到上次图片记录")

    while True:
        try:
            answer = input("是否接着上一次的断点运行?输入 y/yes 继续,输入 n/no 开启新流程 [y/n]: ")
        except (EOFError, KeyboardInterrupt):
            print("\n🛑 未收到明确选择,为避免误清理或误续跑,已停止启动")
            raise SystemExit(130)

        normalized_answer = answer.strip().lower()
        if normalized_answer in {'y', 'yes', '是', '继续', 'resume'}:
            return True
        if normalized_answer in {'n', 'no', '否', '新流程', 'new'}:
            return False
        print("⚠️ 请输入 y/yes 继续上次断点,或 n/no 开启新流程.")


def load_downloaded_image_records(record_file: Path) -> list[dict]:
    """
    读取通用图片记录,只保留 status=downloaded 的有效记录.
    """
    if not record_file.exists():
        return []

    records: list[dict] = []
    for line in record_file.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and record.get('status') == 'downloaded':
            records.append(record)

    def sort_key(record: dict) -> tuple[int, str]:
        try:
            sequence = int(record.get('sequence') or 0)
        except (TypeError, ValueError):
            sequence = 0
        return sequence, str(record.get('file_name') or '')

    return sorted(records, key=sort_key)


def load_site_progress(base_dir: Path, *, site_id: str = 'idp') -> dict:
    progress_file = base_dir / f'{site_id}_progress.json'
    if not progress_file.exists():
        progress_file = base_dir / 'browseruse_agent_data' / f'{site_id}_progress.json'
    if not progress_file.exists():
        return {}
    try:
        data = json.loads(progress_file.read_text(encoding='utf-8'))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def sync_site_progress_from_page_queue(
    run_dir: Path,
    *,
    site_id: str = 'idp',
    target_image_count: int,
    search_keyword: str,
) -> dict:
    """
    使用 {site_id}_page_progress.json 选择续跑页,并同步导出到 {site_id}_progress.json.
    image_record.jsonl 仍是图片级事实来源;{site_id}_page_progress.json 是页级事实来源.
    """
    legacy_progress = load_site_progress(run_dir, site_id=site_id)
    try:
        fallback_page = max(1, int(legacy_progress.get('next_page') or legacy_progress.get('current_page') or 1))
    except (TypeError, ValueError):
        fallback_page = 1
    max_page_text = os.environ.get('BROWSER_USE_MAX_REASONABLE_PAGE', '').strip()
    try:
        max_reasonable_page = max(1, int(max_page_text)) if max_page_text else max(fallback_page, (target_image_count // 25) + 20)
    except ValueError:
        max_reasonable_page = max(fallback_page, (target_image_count // 25) + 20)
    active = select_next_page(
        run_dir,
        site_id=site_id,
        keyword=search_keyword,
        target_count=target_image_count,
        fallback_page=fallback_page,
        max_reasonable_page=max_reasonable_page,
    )
    progress = {
        **legacy_progress,
        'keyword': search_keyword,
        'target_count': target_image_count,
        'current_page': active['page'],
        'next_page': active['page'],
        'next_index': active['next_index'],
        'source': f'synced_from_{site_id}_page_progress',
        'page_progress_file': f'{site_id}_page_progress.json',
        'updated_at': datetime.now().isoformat(),
    }
    (run_dir / f'{site_id}_progress.json').write_text(
        json.dumps(progress, ensure_ascii=False, indent=2), encoding='utf-8'
    )
    return active


def build_resume_task_context(base_dir: Path, target_image_count: int, search_keyword: str = 'china buddhist', *, site_id: str = 'idp') -> str:
    """
    根据 browseruse_agent_data/image_record.jsonl 生成断点续跑说明,附加到 task 给 agent.
    """
    record_file = base_dir / 'image_record.jsonl'
    if not record_file.exists():
        record_file = base_dir / 'browseruse_agent_data' / 'image_record.jsonl'
    records = load_downloaded_image_records(record_file)
    if not records:
        return (
            "\n\n## 断点续跑上下文\n\n"
            "用户选择了从断点继续,但 `browseruse_agent_data/image_record.jsonl` 中没有可用的 downloaded 记录."
            "请从第 1 张开始执行;仍然使用工具的安全序号,不能覆盖已有文件.\n"
        )

    def sequence_of(record: dict) -> int:
        try:
            return int(record.get('sequence') or 0)
        except (TypeError, ValueError):
            return 0

    max_sequence = max(sequence_of(record) for record in records)
    next_sequence = max_sequence + 1
    remaining_by_count = max(0, target_image_count - len(records))
    image_count = count_existing_image_files(base_dir)
    if image_count == 0:
        image_count = count_existing_image_files(base_dir / 'image')
    progress = load_site_progress(base_dir, site_id=site_id)
    progress_page = progress.get('next_page') or progress.get('current_page')
    progress_index = progress.get('next_index', 0)
    try:
        suggested_page = max(1, int(progress_page))
    except (TypeError, ValueError):
        suggested_page = max(1, (max_sequence // 50) + 1)
    try:
        suggested_start_index = max(0, int(progress_index))
    except (TypeError, ValueError):
        suggested_start_index = 0
    title_prefix = keyword_title_prefix(search_keyword)
    last_record = records[-1]

    template = (TEMPLATES / 'resume_context_template.md').read_text(encoding='utf-8')
    template = template.replace('idp', site_id).replace('IDP', site_id.upper())
    if site_id == 'huntington':
        template = template.replace('limit=50', 'limit=25')
    body = template.format(
        record_file=record_file,
        record_count=len(records),
        image_count=image_count,
        **{f'{site_id}_progress_path': base_dir / f'{site_id}_progress.json'},
        suggested_page=suggested_page,
        suggested_start_index=suggested_start_index,
        max_sequence=max_sequence,
        next_sequence=next_sequence,
        title_prefix=title_prefix,
        search_keyword=search_keyword,
        target_image_count=target_image_count,
        remaining_by_count=remaining_by_count,
        last_sequence=sequence_of(last_record),
        last_file_name=last_record.get('file_name', ''),
        last_title=last_record.get('collection_title') or last_record.get('title') or '',
        last_page_url=last_record.get('page_url', ''),
    )
    return "\n\n" + body


async def run_site_resume_preflight(
    *,
    browser: Browser,
    run_dir: Path,
    target_image_count: int,
    search_keyword: str,
) -> None:
    """
    断点续跑时由代码先完成第一组确定性动作,避免依赖 Agent 记住 prompt.
    通过 adapters.registry 动态解析当前站点的 adapter，再按 adapter 约定的
    工具名(navigate_{site_id}_search_page / download_current_{site_id}_search_page_images)
    从 tools.registry 查找并调用，不硬编码任何站点。
    """
    from adapters.registry import resolve_configured_adapter

    # 续跑预检在 Agent 启动浏览器之前运行,必须先确保浏览器会话已连接,
    # 否则 navigate/CDP 调用会因 Root CDP client 未初始化而断言失败.start() 幂等.
    # 浏览器启动可能因残留 Chromium/profile 锁或 CDP 连接异常无限等待，
    # 这里必须设上限，让外层 runner 能清理进程并重试，而不是表现为卡死。
    start_timeout = max(15, int(os.environ.get('BROWSER_USE_BROWSER_START_TIMEOUT', '90')))
    try:
        await asyncio.wait_for(browser.start(), timeout=start_timeout)
    except asyncio.TimeoutError as exc:
        raise RuntimeError(f'浏览器启动超时（{start_timeout}s），可能存在残留 Chromium 或 profile 锁') from exc
    config = json.loads((TASK_DIR / 'task_config.json').read_text(encoding='utf-8'))
    adapter = resolve_configured_adapter(config['site_id'], config['site_url'])
    if adapter.site_id != config['site_id']:
        raise ValueError('任务站点与适配器不匹配，拒绝跨站续跑')
    site_id = adapter.site_id
    active = sync_site_progress_from_page_queue(
        run_dir, site_id=site_id, target_image_count=target_image_count, search_keyword=search_keyword
    )
    page = int(active.get('page') or 1)
    start_index = int(active.get('next_index') or 0)
    print(f"\n♻️ 代码预执行断点首批动作: site={site_id}, page={page}, start_index={start_index}")

    # 动态获取导航工具 + 参数模型
    navigate_tool = tools.registry.registry.actions.get(adapter.navigate_tool_name())
    if navigate_tool is None:
        print(f"⚠️ 导航工具 {adapter.navigate_tool_name()} 未注册，交给 Agent 处理")
        return
    # 从 tools_registry 导入各站点参数模型
    from sites.idp import NavigateIdpSearchPageParams as _NavigateIdpSearchPageParams
    from sites.loc import NavigateLocSearchPageParams as _NavigateLocSearchPageParams
    from sites.kyohaku import NavigateKyohakuSearchPageParams as _NavigateKyohakuSearchPageParams
    from sites.huntington import NavigateHuntingtonSearchPageParams
    _NAV_PARAMS: dict[str, type] = {
        'huntington': NavigateHuntingtonSearchPageParams,
        'idp': _NavigateIdpSearchPageParams,
        'loc': _NavigateLocSearchPageParams,
        'kyohaku': _NavigateKyohakuSearchPageParams,
    }
    NavigateParams = _NAV_PARAMS.get(site_id)
    if NavigateParams is None:
        print(f"⚠️ 站点 {site_id} 的参数模型未注册，交给 Agent 处理")
        return
    navigate_result = await navigate_tool.function(
        params=NavigateParams(keyword=search_keyword, page=page, limit=50),
        browser_session=browser,
    )
    if navigate_result.error:
        print(f"⚠️ 断点预导航失败，交给 Agent 处理：{navigate_result.error}")
        return
    if navigate_result.extracted_content:
        print(navigate_result.extracted_content)

    # 续跑落到搜索页后常见 Cloudflare 挑战页:交给附着式 Scrapling solver 处理.
    try:
        challenge = await _detect_human_verification(browser)
        if challenge.get('is_challenge'):
            print("🛡️ 检测到 Cloudflare/人机验证页,调用附着式 Scrapling solver…")
            solved = await _run_scrapling_cloudflare_solver(browser, attempts=3)
            if solved:
                print("✅ Cloudflare 处理完成或页面已恢复,继续预执行批量下载.")
                navigate_result = await navigate_tool.function(
                    params=NavigateParams(keyword=search_keyword, page=page, limit=50),
                    browser_session=browser,
                )
                if navigate_result.error:
                    print(f"⚠️ 验证通过后重导航失败，交给 Agent 处理：{navigate_result.error}")
                    return
            else:
                print("⚠️ Scrapling 未能处理人机验证,交给 Agent / 人工处理.")
                return
    except Exception as verify_exc:
        print(f"⚠️ 人机验证自动处理出错，交给 Agent 处理：{verify_exc}")
        return

    # 动态获取批量下载工具 + 参数模型
    batch_tool = tools.registry.registry.actions.get(adapter.batch_tool_name())
    if batch_tool is None:
        print(f"⚠️ 批量工具 {adapter.batch_tool_name()} 未注册，交给 Agent 处理")
        return
    from sites.idp import DownloadCurrentIdpSearchPageImagesParams as _DownloadIdpParams
    from sites.loc import DownloadCurrentLocSearchPageImagesParams as _DownloadLocParams
    from sites.kyohaku import DownloadCurrentKyohakuSearchPageImagesParams as _DownloadKyohakuParams
    from sites.huntington import DownloadCurrentHuntingtonSearchPageImagesParams
    _BATCH_PARAMS: dict[str, type] = {
        'huntington': DownloadCurrentHuntingtonSearchPageImagesParams,
        'idp': _DownloadIdpParams,
        'loc': _DownloadLocParams,
        'kyohaku': _DownloadKyohakuParams,
    }
    BatchParams = _BATCH_PARAMS.get(site_id)
    if BatchParams is None:
        print(f"⚠️ 站点 {site_id} 的批量参数模型未注册，交给 Agent 处理")
        return
    batch_result = await batch_tool.function(
        params=BatchParams(
            target_count=target_image_count,
            max_items=50,
            start_index=start_index,
            images_per_item=0,
            file_prefix='temple',
            title_prefix=keyword_title_prefix(search_keyword),
            record_filename='image_record.jsonl',
            info_filename='temple_photo_info.md',
        ),
        browser_session=browser,
    )
    if batch_result.error:
        print(f"⚠️ 断点预批量下载失败，交给 Agent 处理：{batch_result.error}")
        return
    if batch_result.extracted_content:
        print(batch_result.extracted_content)


async def finalize_download_run(
    history,
    *,
    should_quit: bool,
    image_dir: Path,
    agent_data_dir: Path,
    target_image_count: int,
) -> None:
    """
    无论正常结束还是用户手动停止,都执行状态重建,验证和自动重命名.
    """
    if should_quit:
        print("\n🛑 程序已被用户手动停止,继续执行收尾验证和重命名")

    print("\n=== 下载结果验证 ===")
    all_image_files = []
    if image_dir.exists():
        found = []
        for ext in IMAGE_EXTENSIONS:
            found.extend(image_dir.glob(ext))
        all_image_files.extend(found)
        print(f"✓ 目录 {image_dir} 中找到 {len(found)} 个图片文件")
    else:
        print(f"ℹ️ 目录不存在：{image_dir}")

    structured_record_file = agent_data_dir / 'image_record.jsonl'
    downloaded_record_count = count_downloaded_records(structured_record_file)
    print(
        f"\n📊 结果汇总：目标 {target_image_count} 张，"
        f"结构化记录 {downloaded_record_count} 条，已下载图片 {len(all_image_files)} 个"
    )

    if all_image_files:
        sizes = [(path, path.stat().st_size) for path in all_image_files]
        empty_files = [path for path, size in sizes if size == 0]
        print(f"图片总大小：{sum(size for _, size in sizes):,} 字节；空文件：{len(empty_files)} 个")
        for path in empty_files[:10]:
            print(f"  ⚠️ 空文件：{path.name}")
        if len(empty_files) > 10:
            print(f"  另有 {len(empty_files) - 10} 个空文件")
    else:
        print("❌ 未找到任何下载的文件")

    errors = history.errors()
    if any(errors):
        error_count = sum(1 for e in errors if e is not None)
        print(f"\n⚠️ 执行过程中出现 {error_count} 个错误")

    print("\n=== 任务统计 ===")
    print(f"总步数：{history.number_of_steps()}")
    print(f"总耗时：{history.total_duration_seconds():.2f} 秒")
    print(f"访问 URL 数：{len(history.urls())}")

    def write_final_validation() -> dict:
        validation_result = validate_download_artifacts(target_count=target_image_count)
        report = format_download_validation_report(validation_result)
        report_file = agent_data_dir / 'final_download_report.md'
        report_file.write_text(report + '\n', encoding='utf-8')
        print("\n=== 最终下载校验(以本地记录为准) ===")
        print(report)
        if validation_result['complete']:
            print("✅ 最终校验通过:可以视为任务成功")
        else:
            print("❌ 最终校验未通过:不能声称已完成目标数量")

        return validation_result

    if not all_image_files:
        print("💡 未检测到下载图片,跳过自动重命名")
        write_final_validation()
        return

    if downloaded_record_count == 0:
        print("💡 未收集到下载记录,跳过自动重命名")
        write_final_validation()
        return

    write_final_validation()

# === 完全禁用截图功能的环境变量配置 ===
# 增加点击事件超时时间,避免下载等待时的超时警告
os.environ['TIMEOUT_ClickElementEvent'] = '60.0'  # 从默认 15s 增加到 60s
os.environ['TIMEOUT_ScreenshotEvent'] = '60.0'    # 截图事件超时也增加
os.environ.setdefault('BROWSER_USE_LIGHTWEIGHT_DOWNLOADS', '1')
os.environ.setdefault('BROWSER_USE_DISABLE_SCREENSHOTS', '1')
os.environ.setdefault('BROWSER_USE_LIGHTWEIGHT_DOM', '1')
print("✅ 已配置环境变量:启用轻量下载/DOM模式,禁用截图,增加事件超时时间")

# === 导入工具函数 ===
def run_python_script(
    script_path: str,
    description: str = "脚本",
    extra_args: list[str] | None = None,
    timeout_seconds: int = 600,
) -> bool:
    """
    运行 Python 脚本的辅助函数
    
    Args:
        script_path: 脚本的绝对路径
        description: 脚本描述
        extra_args: 额外的命令行参数
        
    Returns:
        是否成功执行
    """
    script = Path(script_path)
    
    if not script.exists():
        print(f"⚠️ 警告:{description}脚本不存在:{script}")
        return False
    
    try:
        cmd = [sys.executable, str(script)]
        if extra_args:
            cmd.extend(extra_args)
        # 使用当前 Python 解释器运行(避免环境问题)
        # 先以二进制模式捕获输出,避免编码错误
        result = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout_seconds,
            cwd=str(script.parent),  # 使用脚本所在目录作为工作目录
            env={**os.environ.copy(), 'PYTHONIOENCODING': 'utf-8'}  # 继承当前环境变量并强制 UTF-8 输出
        )
        
        # 手动解码输出:优先尝试 UTF-8,失败则用 GBK(Windows 中文环境)
        try:
            stdout = result.stdout.decode('utf-8')
        except UnicodeDecodeError:
            try:
                stdout = result.stdout.decode('gbk', errors='replace')
            except Exception:
                stdout = result.stdout.decode('utf-8', errors='replace')
        
        try:
            stderr = result.stderr.decode('utf-8')
        except UnicodeDecodeError:
            try:
                stderr = result.stderr.decode('gbk', errors='replace')
            except Exception:
                stderr = result.stderr.decode('utf-8', errors='replace')
        
        # 打印输出
        if stdout:
            print(f"\n📝 {description}输出:")
            print(stdout)
        
        if stderr:
            print(f"\n⚠️ {description}警告/错误:")
            print(stderr)
        
        if result.returncode == 0:
            print(f"\n✅ {description}完成!")
            return True
        else:
            print(f"\n❌ {description}失败,返回码:{result.returncode}")
            return False
            
    except subprocess.TimeoutExpired:
        print(f"\n❌ {description}超时(超过 {timeout_seconds} 秒)")
        return False
    except Exception as e:
        print(f"\n❌ 执行{description}时出错:{e}")
        return False


def _discovery_workspace() -> Path:
    value = os.environ.get('BROWSER_USE_ADAPTER_DISCOVERY_DIR', '').strip()
    if not value:
        raise RuntimeError('BROWSER_USE_ADAPTER_DISCOVERY_DIR is required')
    path = Path(value).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _discovery_result_path() -> Path:
    return _discovery_workspace() / 'discovery_result.json'


def _write_discovery_result(data: dict) -> Path:
    path = _discovery_result_path()
    previous: dict = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(loaded, dict):
                previous = loaded
        except json.JSONDecodeError:
            pass
    previous.update(data)
    previous['updated_at'] = datetime.now().isoformat()
    path.write_text(json.dumps(previous, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


async def run_adapter_discovery_agent() -> int:
    """Explore a new site and save source1/source2/item plus codegen decisions."""
    workspace = _discovery_workspace()
    task_path = Path(os.environ.get('BROWSER_USE_ADAPTER_DISCOVERY_TASK', '')).resolve()
    site_url = os.environ.get('BROWSER_USE_ADAPTER_DISCOVERY_URL', '').strip()
    if not site_url or not task_path.exists():
        raise RuntimeError('新网站适配探索缺少 URL 或 task1.md')

    discovery_tools = Tools()

    @discovery_tools.action(
        description='Detect a Cloudflare challenge and attempt the configured automatic bypass once.',
    )
    async def handle_cloudflare(browser_session=None):
        state = await _detect_human_verification(browser_session)
        if not state.get('is_challenge'):
            return ActionResult(extracted_content='当前页面未检测到 Cloudflare 挑战。', include_in_memory=True)
        solved = await _run_scrapling_cloudflare_solver(browser_session, attempts=3)
        if solved:
            return ActionResult(extracted_content='Cloudflare 挑战已自动通过。', include_in_memory=True)
        return ActionResult(
            error='Cloudflare 挑战未能自动通过；请检查代理/取证配置后重试。',
        )

    @discovery_tools.action(
        description='Save the current page HTML as source1, source2, or item evidence.',
    )
    async def save_current_page_source(stage: str, note: str = '', browser_session=None):
        if stage not in {'source1', 'source2', 'item'}:
            return ActionResult(error='stage must be source1, source2, or item')
        cdp = await browser_session.get_or_create_cdp_session()
        result = await cdp.cdp_client.send.Runtime.evaluate(
            params={
                'expression': 'document.documentElement.outerHTML',
                'returnByValue': True,
                'awaitPromise': True,
            },
            session_id=cdp.session_id,
        )
        source = str(result.get('result', {}).get('value') or '')
        if not source:
            return ActionResult(error=f'当前页面没有可保存的 HTML: {stage}')
        target = workspace / f'{stage}.html'
        target.write_text(source, encoding='utf-8')
        _write_discovery_result({f'{stage}_url': await _current_page_url(browser_session), f'{stage}_note': note})
        return ActionResult(
            extracted_content=f'已保存 {stage}: {target}',
            include_in_memory=True,
        )

    @discovery_tools.action(
        description='Report whether the site supports image searching and stop or continue discovery.',
    )
    async def report_adapter_discovery(
        can_search_images: bool,
        reason: str = '',
        keyword: str = '',
        browser_session=None,
    ):
        _write_discovery_result({
            'can_search_images': bool(can_search_images),
            'reason': reason,
            'keyword': keyword,
            'site_url': site_url,
        })
        return ActionResult(
            extracted_content=(
                '已记录：网站支持图片搜索，继续保存源码和决策。'
                if can_search_images
                else f'已记录：网站不能确认图片搜索能力，原因：{reason}。可以结束探索。'
            ),
            include_in_memory=True,
        )

    @discovery_tools.action(
        description='Write the structured decisions that the adapter code generator needs.',
    )
    async def write_adapter_decisions(decisions_json: AdapterDecisionsInput, browser_session=None):
        # browser-use currently materializes action arguments as plain dicts
        # even when the annotation is a Pydantic model. Validate explicitly so
        # both the runtime dict and a model instance are supported.
        try:
            decision_model = (
                decisions_json
                if isinstance(decisions_json, AdapterDecisionsInput)
                else AdapterDecisionsInput.model_validate(decisions_json)
            )
        except (ValidationError, TypeError) as exc:
            return ActionResult(error=f'决策对象字段不完整或类型错误：{exc}')
        decisions = decision_model.model_dump(exclude_none=True)
        decisions.setdefault('site_url', site_url)
        decisions.setdefault('can_search_images', True)
        decisions.setdefault('site_id', '')
        decisions.setdefault('site_label', '')
        decisions.setdefault('keyword', '')
        decisions.setdefault('keyword_param', '')
        decisions.setdefault('page_param', '')
        decisions.setdefault('limit_param', '')
        decisions.setdefault('item_selector', '')
        decisions.setdefault('item_link_selector', '')
        decisions.setdefault('title_selector', '')
        decisions.setdefault('image_selector', '')
        decisions.setdefault('metadata_selectors', [])
        decisions.setdefault('image_strategy', '')
        decisions.setdefault('allowed_host_suffixes', [])
        decisions.setdefault('notes', '')
        _write_discovery_result(decisions)
        return ActionResult(
            extracted_content='已写入结构化适配器决策。请确认三份源码均已保存后结束。',
            include_in_memory=True,
        )

    async def _current_page_url(browser_session) -> str:
        cdp = await browser_session.get_or_create_cdp_session()
        result = await cdp.cdp_client.send.Runtime.evaluate(
            params={'expression': 'location.href', 'returnByValue': True},
            session_id=cdp.session_id,
        )
        return str(result.get('result', {}).get('value') or '')

    task = task_path.read_text(encoding='utf-8')
    api_key = os.environ.get('OPENAI_API_KEY', '').strip()
    base_url = os.environ.get('OPENAI_BASE_URL', 'https://openapi.seu.edu.cn/v1')
    if not api_key:
        raise ValueError('未设置 OPENAI_API_KEY，无法启动适配器探索 Agent')

    image_dir = workspace / 'Images' / 'ImagesCache'
    image_dir.mkdir(parents=True, exist_ok=True)
    browser = build_browser(image_dir)
    llm = ChatOpenAI(
        model='qwen3.5-397b-a17b',
        api_key=api_key,
        base_url=base_url,
        temperature=0.0,
    )
    await preflight_llm_check(llm, base_url)
    agent = Agent(
        task=task,
        llm=llm,
        browser=browser,
        tools=discovery_tools,
        use_vision=False,
        flash_mode=False,
        max_failures=8,
        max_actions_per_step=3,
        step_timeout=int(os.environ.get('BROWSER_USE_STEP_TIMEOUT', '1800')),
        llm_timeout=int(os.environ.get('BROWSER_USE_LLM_TIMEOUT', '180')),
        file_system_path=str(BASE_DIR),
        available_file_paths=[str(workspace), str(task_path)],
    )
    try:
        await agent.run(max_steps=35)
    finally:
        # Browser() currently exposes BrowserSession.stop()/kill(), not close().
        # Prefer a graceful stop and fall back to kill if the session is already
        # partially torn down by the agent.
        try:
            await browser.stop()
        except Exception:
            try:
                await browser.kill()
            except Exception:
                pass

    result_path = _discovery_result_path()
    if not result_path.exists():
        _write_discovery_result({
            'site_url': site_url,
            'can_search_images': False,
            'reason': '探索 agent 未写入 discovery_result.json',
        })
        return 1
    # Some agent/model combinations may still write the structured decisions
    # through the generic filesystem action. Merge that file so a successful
    # exploration is not discarded merely because the dedicated action was
    # miscalled.
    decisions_candidates = [
        workspace / 'adapter_decisions.json',
        BASE_DIR / 'browseruse_agent_data' / 'adapter_decisions.json',
    ]
    for decisions_path in decisions_candidates:
        if not decisions_path.exists():
            continue
        try:
            decisions = json.loads(decisions_path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(decisions, dict):
            _write_discovery_result(decisions)
            break

    result = json.loads(result_path.read_text(encoding='utf-8'))
    required = [workspace / 'source1.html', workspace / 'source2.html', workspace / 'item.html']
    if result.get('can_search_images') and all(path.exists() for path in required):
        return 0
    return 2


async def preflight_llm_check(llm, base_url: str) -> None:
    """运行 Agent 前先做一次最小 LLM 探活.

    如果 LLM 端点被校园网/VPN 网关或 WAF 拦截(返回 HTML 门户页而非 JSON),
    会抛出 ModelAuthBlockedError,直接中止本次运行,避免空跑十几分钟并烧 token.
    其他类型的瞬时错误只告警,不阻断,交给正式运行时的重试逻辑处理.
    """
    try:
        await asyncio.wait_for(
            llm.ainvoke([UserMessage(content='ping')]),
            timeout=int(os.environ.get('BROWSER_USE_PREFLIGHT_TIMEOUT', '30')),
        )
        print('✅ LLM 端点预检通过')
    except ModelAuthBlockedError:
        # 致命:网关拦截,重试无意义,直接向上抛出由入口处理退出码.
        raise
    except Exception as e:
        print(f'⚠️ LLM 预检未通过（非拦截类错误，继续启动）：{type(e).__name__}: {e}')


async def run_agent_once(resume_run_override: bool | None = None):
    global should_quit
    should_quit = False

    # === 1. 从 task.md 文件读取任务描述 ===
    task_file = TASK_DIR / 'task.md'

    if not task_file.exists():
        print(f"❌ Task 文件不存在：{task_file}")
        raise FileNotFoundError(f"Task file not found: {task_file}")

    print(f"📄 从文件读取 task: {task_file}")
    task = read_task_file(task_file)
    task_config = json.loads((TASK_DIR / 'task_config.json').read_text(encoding='utf-8'))
    site_id = task_config['site_id']
    print(f"✅ 成功读取 task，长度：{len(task)} 字符")

    target_image_count = extract_target_image_count(task, default=1)
    search_keyword = extract_search_keyword(task)
    max_failures, max_actions_per_step, max_steps = build_agent_run_limits(target_image_count)
    resume_run = resume_run_override if resume_run_override is not None else ask_resume_from_checkpoint(BASE_DIR)
    supervised_run_dir = os.environ.get('BROWSER_USE_RUN_DIR', '').strip()
    explicit_run_dir = Path(supervised_run_dir) if supervised_run_dir else None
    if not supervised_run_dir and DATA:
        explicit_run_dir = cache_path(site_id, 'agent', BASE_DIR / 'Images' / CACHE_BASE_NAME)
        if not resume_run and cache_has_content(explicit_run_dir):
            raise RuntimeError('已有外部缓存，请通过 runner.py 选择归档或续跑')
    if supervised_run_dir:
        print(f"🔗 受 supervisor 监督运行，使用其指定的缓存目录：{explicit_run_dir}")
    run_dir = select_active_cache_dir(
        BASE_DIR, resume_run=resume_run, keyword=search_keyword, explicit_run_dir=explicit_run_dir
    )
    configure_runtime_paths(run_dir=run_dir, image_dir=run_dir, data_dir=run_dir)
    if resume_run:
        from urllib.parse import urlparse

        allowed_hosts = task_config.get('allowed_hosts', [])
        foreign_records = []
        for record in load_downloaded_image_records(run_dir / 'image_record.jsonl'):
            host = (urlparse(record.get('page_url', '')).hostname or '').lower()
            if allowed_hosts and not any(host == suffix or host.endswith('.' + suffix) for suffix in allowed_hosts):
                foreign_records.append(record.get('sequence'))
        if foreign_records:
            raise ValueError(
                f'缓存含 {len(foreign_records)} 条非任务站点记录（前几个序号：{foreign_records[:5]}）。'
                '为避免污染计数，拒绝续跑；请先隔离跨站记录及图片，原文件未修改。'
            )
    write_run_lock(run_dir, search_keyword, target_image_count, resume_run)
    print(f"📁 本次运行缓存目录：{run_dir}")
    print(
        f"🎯 本次任务目标：下载前 {target_image_count} 张图片 "
        f"(max_failures={max_failures}, max_actions_per_step={max_actions_per_step}, max_steps={max_steps})"
    )

    if resume_run:
        print("\n♻️  保留现有 ImagesCache,从断点继续")
    else:
        print("\n🆕 已归档旧 ImagesCache(如存在),并创建新的 ImagesCache")
    
    # 等待一下确保文件系统更新完成
    await asyncio.sleep(1)
    
    # === 3. 初始化本次运行状态并创建浏览器与 llm 实例 ===
    image_dir, agent_data_dir = prepare_runtime_state(run_dir, reset_state=False)
    if resume_run:
        active = sync_site_progress_from_page_queue(run_dir, site_id=site_id, target_image_count=target_image_count, search_keyword=search_keyword)
        print(f"✅ 已从页级进度选择续跑页：page={active['page']}, start_index={active['next_index']}")
        resume_context = build_resume_task_context(run_dir, target_image_count, search_keyword, site_id=site_id)
        task = task + resume_context
        print("✅ 已读取 image_record.jsonl,并把断点续跑上下文加入本次任务")

    api_key = os.environ.get('OPENAI_API_KEY', '').strip()
    base_url = os.environ.get('OPENAI_BASE_URL', 'https://openapi.seu.edu.cn/v1')

    if not api_key:
        raise ValueError('未设置 OPENAI_API_KEY,无法启动 Agent.请先在 .env 或环境变量中配置.')

    browser = build_browser(image_dir)

    # CF 看门狗:浏览器启动后开始后台监控
    if resume_run:
        try:
            await run_site_resume_preflight(
                browser=browser,
                run_dir=run_dir,
                target_image_count=target_image_count,
                search_keyword=search_keyword,
            )
        except Exception:
            try:
                await asyncio.wait_for(browser.kill(), timeout=10)
            except Exception:
                pass
            raise

    # 等预执行完成后再访问浏览器，避免看门狗与 Browser.start 并发。
    cf_watchdog = CfWatchdog(browser, lambda: should_quit)
    cf_watchdog.start()

    llm = ChatOpenAI(
        model='qwen3.5-397b-a17b',
        api_key=api_key,
        base_url=base_url,
        temperature=0.0
    )
    # llm = ChatBrowserUse()  # 官方 LLM,需付费订阅

    # 预检:确认 LLM 端点真正可达(避免校园网/VPN 未连接时被网关拦截,空跑十几分钟烧 token).
    await preflight_llm_check(llm, base_url)

    # quit 回调:agent 每步执行前会调用此函数,返回 True 则停止
    async def check_should_quit() -> bool:
        return should_quit

    async def handle_cloudflare_after_action(action_name, action_result, browser_session):
        """动作结束后发现挑战时，调用附着式 Scrapling solver。"""
        if action_name in {'handle_cloudflare', 'wait_for_human_verification'}:
            return
        try:
            state = await _detect_human_verification(browser_session)
            if not state.get('is_challenge'):
                return
            print(
                f'🛡️ 动作 {action_name} 后检测到 Cloudflare，调用附着式 Scrapling solver…',
                flush=True,
            )
            solved = await _run_scrapling_cloudflare_solver(browser_session, attempts=1)
            if solved:
                print('✅ Scrapling 已在当前浏览器页面完成 Cloudflare 处理，继续任务。', flush=True)
            else:
                print('⚠️ Scrapling 未能自动处理当前挑战，交给 Agent/人工处理。', flush=True)
        except Exception as exc:
            print(f'⚠️ 附着式 Scrapling 处理异常：{type(exc).__name__}: {exc}', flush=True)

    # === 4. 创建 Agent(完全禁用截图,使用 JS 提取) ===
    agent = Agent(
        task=task,  # 使用从.md 文件读取的 task
        llm=llm,
        browser=browser,
        tools=site_tools(tools, site_id),
        use_vision=False,
        flash_mode=False,
        max_failures=max_failures,
        max_actions_per_step=max_actions_per_step,
        step_timeout=int(os.environ.get('BROWSER_USE_STEP_TIMEOUT', '1800')),
        llm_timeout=int(os.environ.get('BROWSER_USE_LLM_TIMEOUT', '180')),
        register_should_stop_callback=check_should_quit,
        register_post_action_callback=handle_cloudflare_after_action,
        file_system_path=str(BASE_DIR),
        available_file_paths=[
            str(BASE_DIR / 'image'),
            str(run_dir),
            str(agent_data_dir),
            str(BASE_DIR / 'source.html'),
        ],
    )
    
    # === 5. 运行 agent ===
    print("\n🚀 开始执行任务...")

    try:
        history = await agent.run(max_steps=max_steps)
    except KeyboardInterrupt:
        print("\n\n⚠️  用户中断执行 (Ctrl+C)")
        return None
    finally:
        cf_watchdog.stop()
        # 清理本次运行的 run.lock,避免正常退出后残留导致后续误判 cache 被占用.
        # (被硬杀的情况由 supervisor 在轮次之间清理.)
        lock_path = run_dir / 'run.lock'
        try:
            if lock_path.exists():
                lock_path.unlink()
        except OSError:
            pass

    await finalize_download_run(
        history,
        should_quit=should_quit,
        image_dir=image_dir,
        agent_data_dir=agent_data_dir,
        target_image_count=target_image_count,
    )

    # 若 CF 看门狗触发了退出,用专用退出码告知 runner 刷新 cookie
    if cf_watchdog.cf_blocked:
        print(
            f"\n🛑 CF 看门狗判定 cookie 过期,退出码 {CF_BLOCKED_EXIT_CODE} — "
            "runner 应刷新 cf_clearance 后重跑",
            flush=True,
        )
        sys.exit(CF_BLOCKED_EXIT_CODE)

    return history


async def main():
    if os.environ.get('BROWSER_USE_ADAPTER_DISCOVERY', '').strip().lower() in {'1', 'true', 'yes'}:
        return await run_adapter_discovery_agent()
    return await run_agent_once()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except ModelAuthBlockedError as e:
        print(f"\n🛑 LLM 端点被拦截，已中止本次运行：{e.message}")
        print("👉 请确认已连接校园网/VPN,且 OPENAI_API_KEY / OPENAI_BASE_URL 正确后重试.")
        # 专用退出码 3:供 auto_run_until_target.py 识别为致命错误并立即停止重试.
        sys.exit(3)
