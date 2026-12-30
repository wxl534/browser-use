"""
Run browser-use repeatedly until ImagesCache reaches the target in task.md.

This supervisor intentionally starts worker.py as a fresh subprocess each round.
That gives every retry a clean Python/browser process while preserving checkpoint
state in Images/ImagesCache.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent / 'core'))
sys.path.insert(0, str(Path(__file__).resolve().parent / 'scripts'))

from core.paths import COLLECTIONS, DATA, LOGS, TASK_DIR, cache_path, configure_logs
from configure_resume_target import DEFAULT_CACHE_DIR, TASK_FILE, configure_target, detect_task_target
from idp_page_progress import select_next_page
from cache_layout import cache_has_content, cache_is_locked, process_is_running
from task_parse import detect_search_keyword, keyword_changed, title_prefix_from_keyword
from site_adaptation.management import discover_removable_adapters, remove_adapter
from site_codegen import install_generated_site


BASE_DIR = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# 站点配置:每个站点拥有独立的 task_config.json、ImagesCache、Cloudflare 需求
# ---------------------------------------------------------------------------

from core.site_settings import agent_sites

SITE_CONFIGS = agent_sites()

NEW_SITE_KEY = '__new_site__'


def load_generated_site_configs() -> dict[str, dict]:
    """Load persisted codegen sites so they remain selectable after restart.

    Only sites with status='ready' are loaded as production-ready.
    Sites with status='draft' or no status (legacy) are loaded with
    a marker so they appear in the menu but cannot start crawls directly.
    """
    generated_root = BASE_DIR / 'generated'
    loaded: dict[str, dict] = {}
    if not generated_root.exists():
        return loaded
    manifest_paths = list(generated_root.glob('*/adapter/SITE_CONFIG.json'))
    # Backward compatibility for adapters generated before SITE_CONFIG.json
    # was introduced: derive a menu entry from the existing site_spec.json.
    for spec_path in generated_root.glob('*/adapter/site_spec.json'):
        manifest_path = spec_path.with_name('SITE_CONFIG.json')
        if manifest_path not in manifest_paths:
            manifest_paths.append(manifest_path)
            if not manifest_path.exists():
                try:
                    spec = json.loads(spec_path.read_text(encoding='utf-8'))
                    search = spec.get('search') or {}
                    manifest_path.write_text(json.dumps({
                        'site_id': spec.get('site_id'),
                        'site_label': spec.get('site_label'),
                        'site_url': search.get('url') or spec.get('base_url'),
                        'allowed_hosts': spec.get('allowed_host_suffixes') or [],
                        'needs_cf': True,
                        'generated_dir': 'adapter',
                        'cache_dir': 'Images/ImagesCache',
                        'keyword': (spec.get('agent_decisions') or {}).get('keyword', ''),
                        'status': 'legacy_unverified',
                        'installed': False,
                    }, ensure_ascii=False, indent=2), encoding='utf-8')
                except (OSError, json.JSONDecodeError):
                    continue
    for manifest_path in manifest_paths:
        try:
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(manifest, dict):
            continue
        site_id = str(manifest.get('site_id') or '').strip()
        site_url = str(manifest.get('site_url') or '').strip()
        if not site_id or not site_url:
            continue
        status = str(manifest.get('status') or '').strip() or 'legacy_unverified'
        generated_dir = manifest_path.parent
        cache_dir = cache_path(site_id, 'agent', generated_dir.parent / 'Images' / 'ImagesCache')
        entry = {
            'label': str(manifest.get('site_label') or site_id),
            'config_dir': BASE_DIR,
            'cache_dir': cache_dir,
            'needs_cf': bool(manifest.get('needs_cf', True)),
            'site_url': site_url,
            'site_id': site_id,
            'allowed_hosts': manifest.get('allowed_hosts') or [],
            'generated_dir': generated_dir,
            'generated_manifest': manifest_path,
            'status': status,
        }
        loaded[site_id] = entry
    return loaded


def get_site_configs() -> dict[str, dict]:
    configs = dict(SITE_CONFIGS)
    for site, settings in load_generated_site_configs().items():
        configs.setdefault(site, settings)
    return configs


def _new_site_workspace(site_url: str) -> Path:
    host = (urlparse(site_url).hostname or 'new_site').lower()
    safe = ''.join(char if char.isalnum() else '_' for char in host).strip('_') or 'new_site'
    return BASE_DIR / 'generated' / safe


def _write_new_site_task(workspace: Path, site_url: str) -> Path:
    task_file = workspace / 'task1.md'
    task_file.write_text(
        f'''# 新网站适配探索任务

目标网站：{site_url}

你是“网站适配器勘探 agent”，不是下载 agent。请只探索并保存证据，不要修改项目源码。

## 必须完成的步骤

1. 打开目标网站并处理正常 Cookie 弹窗。
2. 如果出现 Cloudflare/Turnstile/人机验证，调用 `handle_cloudflare` 执行一次自动反 CF；
   如果仍无法进入，
   调用 `report_adapter_discovery` 报告失败并停止。
3. 判断本站是否存在图片搜索能力：搜索框、图片/照片/馆藏/作品搜索入口或等价功能。
   如果没有，调用 `report_adapter_discovery`，`can_search_images=false`，说明原因并停止。
4. 在首页或初始页面稳定后，直接调用独立 action
   `save_current_page_source(stage="source1", note="...")`。
5. 自己选择一个与佛寺、寺庙、佛教艺术或 Buddhist temple 相关的搜索词，语言要符合本站实际语言。
6. 执行搜索。如果没有结果，调用 `report_adapter_discovery` 报告失败并停止。
7. 在搜索结果页直接调用独立 action
   `save_current_page_source(stage="source2", note="...")`。
8. 识别一个真实的结果 item，打开详情页并直接调用独立 action
   `save_current_page_source(stage="item", note="...")`。
9. 根据三份源码和实际页面行为，调用 `write_adapter_decisions` 写入 JSON 决策。
   必须包含：site_id、site_label、keyword、keyword_param、page_param、limit_param、
   item_selector、item_link_selector、title_selector、image_selector、metadata_selectors、
   image_strategy、allowed_host_suffixes、notes。
   `decisions_json` 必须是对象，例如：
   {{"site_id":"example_site","site_label":"Example","keyword":"temple",
    "keyword_param":"q","page_param":"","limit_param":"",
    "item_selector":".result","item_link_selector":".result a",
    "title_selector":".title","image_selector":"img[src]",
    "metadata_selectors":{{}},"image_strategy":"direct_src",
    "allowed_host_suffixes":["example.com"],"notes":"已从三份源码确认"}}
10. 只有成功保存 source1/source2/item 且写入决策后才结束。

## 重要限制

- 不要下载图片，不要调用生产批量下载工具。
- 不要使用 `evaluate`、`window.*`、`read_file` 或 `write_file` 代替上述独立 action；
  这些名称不是页面 JavaScript 函数，必须从 Agent 的 action 列表直接调用。
- 不要使用通用文件工具写 `adapter_decisions.json`；必须调用
  `write_adapter_decisions`，并将结构化 JSON 对象直接作为 `decisions_json`
  传入（不要传 JSON 字符串，也不要传空对象）。这样结果才能自动进入
  `discovery_result.json` 并触发 codegen。
- 不要猜测源码中不存在的选择器；无法确认时写空字符串并在 notes 说明。
- source2 必须是搜索结果页，item 必须是一个搜索结果详情页。
''',
        encoding='utf-8',
    )
    return task_file


def run_new_site_codegen(site_url: str) -> int:
    """Run the isolated discovery agent and generate a reviewable adapter scaffold."""
    workspace = _new_site_workspace(site_url)
    workspace.mkdir(parents=True, exist_ok=True)
    # Never let a failed discovery run reuse evidence from an earlier attempt.
    # Keep old evidence for debugging, but move it out of the active workspace
    # before starting the new worker.
    stale = [workspace / name for name in ('discovery_result.json', 'source1.html', 'source2.html', 'item.html')]
    existing = [path for path in stale if path.exists()]
    if existing:
        archive = workspace / 'attempts' / datetime.now().strftime('%Y%m%d_%H%M%S')
        archive.mkdir(parents=True, exist_ok=True)
        for path in existing:
            shutil.move(str(path), str(archive / path.name))
        print(f'📦 已归档上一次探索证据：{archive}', flush=True)
    task_file = _write_new_site_task(workspace, site_url)
    print(f'🧭 新网站适配工作目录：{workspace}', flush=True)
    print(f'📝 已创建探索任务：{task_file}', flush=True)
    env = {
        **os.environ.copy(),
        'BROWSER_USE_ADAPTER_DISCOVERY': '1',
        'BROWSER_USE_ADAPTER_DISCOVERY_URL': site_url,
        'BROWSER_USE_ADAPTER_DISCOVERY_DIR': str(workspace),
        'BROWSER_USE_ADAPTER_DISCOVERY_TASK': str(task_file),
        'PYTHONIOENCODING': 'utf-8',
    }
    # 新站点也复用方案 C：若配置了 Scrapling，则先以目标站点 URL 取证；
    # 若未配置，worker 仍会直接启动浏览器并由探索 agent 判断页面是否可访问。
    os.environ['BROWSER_USE_CF_URL'] = site_url
    os.environ['IDP_CF_URL'] = site_url
    env['BROWSER_USE_CF_URL'] = site_url
    env['IDP_CF_URL'] = site_url
    try:
        ensure_cf_cookie(threading.Event(), reason='新网站适配探索前')
    except Exception as exc:
        print(f'⚠️ 新网站探索前反 CF 取证未完成，将继续尝试直接访问：{exc}', flush=True)
    stop_event = threading.Event()
    start_quit_listener(stop_event)
    result = run_interruptible_subprocess(
        [sys.executable, str(BASE_DIR / 'worker.py')],
        cwd=BASE_DIR,
        env=env,
        stop_event=stop_event,
        label='新网站探索 agent',
    )
    # The discovery-only quit listener must not remain active while the
    # post-discovery target-count prompt is read from stdin.
    stop_event.set()
    if result == 130:
        return result
    if result != 0:
        print(f'❌ 新网站探索 agent 失败，退出码：{result}', flush=True)
        return result

    result_file = workspace / 'discovery_result.json'
    if not result_file.exists():
        print(f'❌ 未找到探索结果：{result_file}', flush=True)
        return 1
    try:
        discovery = json.loads(result_file.read_text(encoding='utf-8'))
    except json.JSONDecodeError as exc:
        print(f'❌ 探索结果不是有效 JSON：{exc}', flush=True)
        return 1
    if not discovery.get('can_search_images', False):
        print(f'❌ 该网站不能确认具备图片搜索能力：{discovery.get("reason", "未提供原因")}', flush=True)
        return 2
    required = [workspace / 'source1.html', workspace / 'source2.html', workspace / 'item.html']
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        print(f'❌ 探索证据不完整，缺少：{", ".join(missing)}', flush=True)
        return 1
    keyword = str(discovery.get('keyword') or '').strip()
    item_selector = str(
        discovery.get('item_selector')
        or discovery.get('item_card_selector')
        or ''
    ).strip()
    allowed_hosts = discovery.get('allowed_host_suffixes') or []
    if not keyword:
        print('❌ 探索 agent 没有提供可用搜索词，无法启动爬虫。', flush=True)
        return 1
    if not item_selector:
        print('❌ 探索 agent 没有确认 item 选择器，无法安全启动 generic 爬虫。', flush=True)
        return 1
    if isinstance(allowed_hosts, str):
        allowed_hosts = [item.strip() for item in allowed_hosts.split(',') if item.strip()]
    if not allowed_hosts:
        host = (urlparse(site_url).hostname or '').lower()
        allowed_hosts = [host.removeprefix('www.')] if host else []

    source2_url = str(discovery.get('source2_url') or '').strip()
    codegen_args = [
        sys.executable, str(BASE_DIR / 'scripts' / 'site_codegen.py'), 'generate',
        '--url', site_url,
    ]
    if source2_url:
        codegen_args.extend(['--search-url', source2_url])
    codegen_args.extend([
        '--home-html', str(required[0]),
        '--search-html', str(required[1]),
        '--detail-html', str(required[2]),
        '--output', str(workspace / 'adapter'),
        '--decisions', str(result_file),
    ])
    generated = subprocess.run(codegen_args, cwd=str(BASE_DIR), env=env)
    if generated.returncode != 0:
        return generated.returncode

    print(f'✅ 新网站适配器已生成（draft）：{workspace / "adapter"}', flush=True)

    # Read the normalized site_id from the generated SITE_CONFIG.json
    site_config_path = workspace / 'adapter' / 'SITE_CONFIG.json'
    if site_config_path.exists():
        try:
            generated_config = json.loads(site_config_path.read_text(encoding='utf-8'))
            normalized_site_id = str(generated_config.get('site_id') or '').strip()
        except (json.JSONDecodeError, OSError):
            normalized_site_id = ''
    else:
        normalized_site_id = ''
    site_id = normalized_site_id or str(discovery.get('site_id') or '').strip()
    # Fallback: normalize the raw discovery site_id
    if not site_id:
        site_id = workspace.name
    import re as _re
    site_id = _re.sub(r'[^a-z0-9_]+', '_', site_id.lower()).strip('_') or 'new_site'

    # --- Offline validation before proceeding ---
    validate_result = subprocess.run(
        [
            sys.executable, str(BASE_DIR / 'scripts' / 'validate_site_adapter.py'),
            '--candidate', str(workspace / 'adapter'),
            '--evidence', str(workspace),
            '--mode', 'offline',
        ],
        cwd=str(BASE_DIR),
        env=env,
    )
    if validate_result.returncode != 0:
        print('❌ 离线验证未通过，已停止启动爬虫。', flush=True)
        report_path = workspace / 'adapter' / 'validation_report.json'
        if report_path.exists():
            print(f'   验证报告：{report_path}', flush=True)
        return validate_result.returncode

    # Check if validation was partial (some checks need online verification)
    report_path = workspace / 'adapter' / 'validation_report.json'
    if report_path.exists():
        try:
            vr = json.loads(report_path.read_text(encoding='utf-8'))
            if vr.get('overall_status') == 'partial':
                print('⚠️  离线验证部分通过（部分检查需在线验证），将继续。', flush=True)
        except (json.JSONDecodeError, OSError):
            pass
    print('✅ 离线验证通过。', flush=True)
    # -------------------------------------------

    # Install only after the candidate has passed offline validation.  The
    # fresh-import check below intentionally targets the production root, so
    # the generated draft must be copied and registered before that check.
    try:
        generated_spec = json.loads((workspace / 'adapter' / 'site_spec.json').read_text(encoding='utf-8'))
        install_generated_site(generated_spec, workspace / 'adapter', BASE_DIR)
        manifest_path = workspace / 'adapter' / 'SITE_CONFIG.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest.update({'status': 'installed', 'installed': True})
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print('✅ 适配器已通过离线验证并安装到项目根目录。', flush=True)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f'❌ 适配器安装失败，已停止启动爬虫：{exc}', flush=True)
        return 1

    verify = verify_installed_site(
        site_id=site_id,
        site_url=site_url,
        env=env,
    )
    if verify != 0:
        print('❌ 新进程 import 验证失败，已停止启动爬虫。', flush=True)
        print('   请检查 generated/<host>/adapter/REVIEW.md 和 install_backup/。', flush=True)
        return verify
    # Fresh import is the installation gate.  Only now may the adapter be
    # selected by the normal crawl menu, which intentionally hides drafts and
    # installed-but-unverified candidates.
    try:
        manifest_path = workspace / 'adapter' / 'SITE_CONFIG.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest.update({'status': 'ready', 'installed': True})
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except (OSError, json.JSONDecodeError) as exc:
        print(f'❌ 无法更新适配器 ready 状态，已停止爬虫：{exc}', flush=True)
        return 1
    print('✅ 适配器 fresh import 通过，状态已标记为 ready。', flush=True)
    target_text = input('请输入本次新网站要下载的图片数量（默认 10，建议先小规模试跑）: ').strip()
    try:
        target = max(1, int(target_text or '10'))
    except ValueError:
        print('⚠️ 数量输入无效，使用默认值 10。', flush=True)
        target = 10

    crawler_env = {
        **env,
        'BROWSER_USE_GENERATED_WORKSPACE': str(workspace),
        'BROWSER_USE_ADAPTER_DISCOVERY_URL': site_url,
    }
    # Discovery and crawling are separate processes. Do not leak the discovery
    # switch/task into the fresh crawler process, otherwise worker.py would
    # start run_adapter_discovery_agent() again instead of reading task.md.
    for key in (
        'BROWSER_USE_ADAPTER_DISCOVERY',
        'BROWSER_USE_ADAPTER_DISCOVERY_TASK',
        'BROWSER_USE_ADAPTER_DISCOVERY_DIR',
    ):
        crawler_env.pop(key, None)
    crawler = subprocess.run(
        [
            sys.executable,
            str(BASE_DIR / 'runner.py'),
            '--site', site_url,
            '--keyword', keyword,
            '--target', str(target),
            '--mode', 'idp_batch',
            '--site-id', site_id,
            '--item-selector', item_selector,
            '--allowed-hosts', ','.join(allowed_hosts),
            '--new-run',
        ],
        cwd=str(BASE_DIR),
        env=crawler_env,
    )
    return crawler.returncode


def run_interruptible_subprocess(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    stop_event: threading.Event,
    label: str,
) -> int:
    """Run a child process while honoring the shared terminal ``quit`` command."""
    process = subprocess.Popen(
        command,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding='utf-8',
        errors='replace',
        bufsize=1,
    )
    assert process.stdout is not None
    try:
        for line in process.stdout:
            print(line, end='', flush=True)
            if stop_event.is_set() and process.poll() is None:
                print(f'🛑 收到 quit，正在停止{label}及其浏览器子进程…', flush=True)
                terminate_process_tree(process)
                break
        if stop_event.is_set() and process.poll() is None:
            terminate_process_tree(process)
        returncode = process.wait()
    except KeyboardInterrupt:
        terminate_process_tree(process)
        return 130
    finally:
        terminate_process_tree(process)
    if stop_event.is_set():
        return 130
    return int(returncode)


def verify_installed_site(*, site_id: str, site_url: str, env: dict[str, str]) -> int:
    """Verify installed modules in a fresh interpreter before starting crawler."""
    check = (
        'import importlib; '
        f'adapter_module=importlib.import_module("adapters.{site_id}"); '
        'registry=importlib.import_module("adapters.registry"); '
        f'assert any(getattr(value, "site_id", None) == "{site_id}" '
        f'for value in vars(adapter_module).values() if isinstance(value, type)), "adapter not loadable"; '
        'importlib.import_module("tools_registry"); '
        f'print("fresh import ok: {site_id} {site_url}")'
    )
    result = subprocess.run(
        [sys.executable, '-c', check],
        cwd=str(BASE_DIR),
        env={
            **env,
            'PYTHONIOENCODING': 'utf-8',
            'PYTHONPATH': os.pathsep.join(
                item for item in (
                    str(BASE_DIR),
                    str(BASE_DIR / 'core'),
                    os.environ.get('PYTHONPATH', ''),
                ) if item
            ),
        },
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    if result.stdout:
        print(result.stdout.strip(), flush=True)
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip(), flush=True)
        return result.returncode or 1
    return 0


def _site_class_name(site_id: str) -> str:
    return ''.join(part.title() for part in site_id.split('_'))


def _resolve_site_from_url(site_url: str) -> str | None:
    """从 --site URL 推导站点 key (idp/loc/kyohaku)."""
    import render_task

    host = (urlparse(site_url).hostname or '').lower().removeprefix('www.')
    for key, val in render_task._SITE_TOOL_MAP.items():
        check = key.removeprefix('www.')
        if host == check or host.endswith('.' + check):
            sid = val[0]
            if sid in SITE_CONFIGS:
                return sid
    return None


# worker.py 用退出码 3 表示 LLM 端点被网关/门户拦截(致命,不可重试).
LLM_BLOCKED_EXIT_CODE = 3
# worker.py 用退出码 4 表示本轮因 Cloudflare 拦截中途退出,runner 应刷新 cookie 后重跑.
CF_BLOCKED_EXIT_CODE = 4

# 单次运行开关:改为 1 则只跑一轮 worker.py 后立即停止(无论是否达标);
# 默认 0 表示持续重跑直到 task.md 目标达成.仅供运行前手动改源码使用.
RUN_ONCE = 0


def terminate_process_tree(process: subprocess.Popen, *, grace_seconds: float = 5.0) -> None:
    """终止子进程及其全部后代(如 main.py 启动的 Chromium).

    仅 process.terminate() 在 Windows 上只杀 main.py,会留下孤儿 Chrome 占住
    browser_profile 锁,导致下一轮起不来.这里优先用 psutil 递归清理,
    失败时回退到 Windows 的 `taskkill /T /F /PID` 或 POSIX 的进程组信号.
    """
    if process.poll() is not None:
        return
    pid = process.pid

    # 首选:psutil 递归终止(browser-use 运行时本就依赖 psutil,跨平台最稳).
    try:
        import psutil  # type: ignore

        try:
            parent = psutil.Process(pid)
        except psutil.NoSuchProcess:
            return
        procs = parent.children(recursive=True)
        procs.append(parent)
        for proc in procs:
            try:
                proc.terminate()
            except psutil.NoSuchProcess:
                pass
        _gone, alive = psutil.wait_procs(procs, timeout=grace_seconds)
        for proc in alive:
            try:
                proc.kill()
            except psutil.NoSuchProcess:
                pass
        return
    except Exception:
        pass

    # 回退:按平台杀进程树.
    try:
        if os.name == 'nt':
            subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(pid)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            import signal as _signal

            try:
                os.killpg(os.getpgid(pid), _signal.SIGTERM)
                time.sleep(grace_seconds)
                if process.poll() is None:
                    os.killpg(os.getpgid(pid), _signal.SIGKILL)
            except ProcessLookupError:
                pass
    except Exception:
        # 最后兜底:至少杀掉直接子进程.
        try:
            process.kill()
        except Exception:
            pass


def _interruptible_sleep(seconds: float, stop_event: threading.Event) -> None:
    """可被退出事件打断的睡眠,避免长冷却期间无法响应 q 退出."""
    end = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < end:
        if stop_event.is_set():
            return
        time.sleep(min(1.0, end - time.monotonic()))


def yes_or_no(prompt: str) -> bool:
    while True:
        answer = input(prompt).strip().lower()
        if answer in {'y', 'yes', '是'}:
            return True
        if answer in {'n', 'no', '否', ''}:
            return False
        print('请输入 y 或 n.')


def select_operation() -> str | None:
    """Choose the startup workflow; explicit --site continues to bypass this menu."""
    print('\n请选择操作：')
    print('  1. 对已有网站爬虫')
    print('  2. 对新网站构建适配器并爬虫')
    print('  3. 删除已有适配器')
    while True:
        try:
            choice = input('请输入编号（默认 1，q 退出）：').strip().lower()
        except (EOFError, KeyboardInterrupt):
            return None
        if choice in {'q', 'quit', 'exit'}:
            return None
        if choice in {'', '1'}:
            return 'crawl'
        if choice == '2':
            return 'adapt'
        if choice == '3':
            return 'delete'
        print('无效输入，请输入 1、2、3 或 q。')


def prompt_new_site_url() -> str | None:
    """Read a complete HTTP(S) URL, allowing return to the startup menu."""
    while True:
        try:
            value = input('请输入新网站网址（http:// 或 https://，0 返回）：').strip()
        except (EOFError, KeyboardInterrupt):
            return None
        if value.lower() in {'0', 'q', 'quit', 'exit'}:
            return None
        parsed = urlparse(value)
        if parsed.scheme in {'http', 'https'} and parsed.hostname:
            return value
        print('请输入带 http:// 或 https:// 的完整网址。')


def delete_adapter_menu() -> None:
    """Remove the numbered generated adapter and return; keep historical downloads."""
    while True:
        try:
            adapters = discover_removable_adapters(BASE_DIR)
        except (OSError, ValueError) as exc:
            print(f'❌ 无法读取适配器列表：{exc}')
            return
        if not adapters:
            print('当前没有可删除的新增适配器。')
            return
        print('\n请选择要删除的适配器：')
        print('  输入编号后立即删除该适配器的代码、配置、注册项和探索资料。')
        print('  历史图片、下载记录和进度保留；IDP、LOC、京都、CADAI 为内置站点。')
        for index, adapter in enumerate(adapters, 1):
            print(f'  {index}. {adapter.label} ({adapter.site_id}) [{adapter.status}]')
        try:
            choice = input('请输入编号（0 返回）：').strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if choice in {'0', 'q', 'quit', 'exit'}:
            return
        if not choice.isdigit() or not 1 <= int(choice) <= len(adapters):
            print(f'无效输入，请输入 1~{len(adapters)}，或 0 返回。')
            continue
        selected = adapters[int(choice) - 1]
        try:
            result = remove_adapter(BASE_DIR, selected.site_id)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f'❌ 删除失败：{exc}')
            return
        print(f'✅ 已删除适配器：{selected.label} ({selected.site_id})')
        print(f'   清理 {len(result.removed_paths)} 个文件/目录，更新 {len(result.updated_files)} 个注册文件。')
        for directory in result.retained_data:
            print(f'   历史下载数据保留在：{directory}')
        if result.cleanup_warning:
            print(f'⚠️ {result.cleanup_warning}')
        return


def select_site(site_url_arg: str | None = None) -> tuple[str, dict] | None:
    """Select an existing site; keep explicit --site support for automation."""
    available_sites = get_site_configs()
    if site_url_arg:
        parsed = urlparse(site_url_arg)
        if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
            raise ValueError('--site 必须是带 http:// 或 https:// 的完整网址。')
        key = _resolve_site_from_url(site_url_arg)
        if key and key in available_sites:
            info = available_sites[key]
            if info.get('status', 'ready') == 'ready':
                print(f'🌐 根据 --site 参数自动选择站点: {info["label"]} ({key})')
                return key, info
        unverified = []
        for generated_key, generated_info in available_sites.items():
            if generated_key in SITE_CONFIGS:
                continue
            if (urlparse(generated_info.get('site_url', '')).hostname or '').lower() != parsed.hostname.lower():
                continue
            if generated_info.get('status', 'legacy_unverified') != 'ready':
                unverified.append(generated_key)
                continue
            print(f'🌐 根据已生成适配器自动选择站点: {generated_info["label"]} ({generated_key})')
            return generated_key, generated_info
        if unverified:
            raise ValueError(f'适配器尚未通过验证，不能启动爬虫：{", ".join(unverified)}')
        workspace = _new_site_workspace(site_url_arg)
        return NEW_SITE_KEY, {
            'label': f'新网站 ({parsed.hostname})',
            'site_url': site_url_arg,
            'site_id': workspace.name,
            'config_dir': BASE_DIR,
            'cache_dir': workspace / 'Images' / 'ImagesCache',
            'needs_cf': True,
        }

    if not available_sites:
        print('当前没有已有站点，请返回后选择“对新网站构建适配器并爬虫”。')
        return None
    print('\n🌐 请选择已有站点：')
    keys = list(available_sites)
    for index, key in enumerate(keys, 1):
        info = available_sites[key]
        status = info.get('status', 'ready')
        tag = '' if status == 'ready' else f' [{status}，不可爬取]'
        print(f'  {index}. {info["label"]} ({key}){tag}')
    while True:
        try:
            choice = input(f'请输入编号（1~{len(keys)}，默认 1，0 返回）：').strip().lower()
        except (EOFError, KeyboardInterrupt):
            return None
        if choice in {'0', 'q', 'quit', 'exit'}:
            return None
        choice = choice or '1'
        if not choice.isdigit() or not 1 <= int(choice) <= len(keys):
            print(f'无效输入，请输入 1~{len(keys)}，或 0 返回。')
            continue
        key = keys[int(choice) - 1]
        info = available_sites[key]
        if info.get('status', 'ready') != 'ready':
            print(f'⚠️  站点 {info["label"]} 尚未通过验证，请选择其他站点或返回。')
            continue
        print(f'✅ 已选择: {info["label"]}')
        return key, info


def clear_stale_run_lock(cache_dir: Path) -> bool:
    """轮次之间 supervisor 独占 cache_dir,此时残留的 run.lock 一定是上一轮(可能被硬杀)遗留的.
    若其 PID 已不存在则删除,避免 PID 复用导致 main.py 误判 cache_is_locked 而下到 ImagesCache_xx,
    与 supervisor 读取的目录产生分叉,虚报 0 进度."""
    lock_file = cache_dir / 'run.lock'
    if not lock_file.exists():
        return False
    if cache_is_locked(cache_dir):
        return False
    try:
        lock_file.unlink()
        return True
    except OSError:
        return False


def should_resume_round(*, resume_first_round: bool, downloaded_count: int) -> bool:
    return resume_first_round or downloaded_count > 0


def archive_cache(cache_dir: Path, keyword: str) -> dict:
    if cache_is_locked(cache_dir):
        raise RuntimeError(f'ImagesCache is locked by a running process: {cache_dir}')
    if not cache_has_content(cache_dir):
        cache_dir.mkdir(parents=True, exist_ok=True)
        return {'archived': False, 'reason': 'empty_cache', 'cache_dir': str(cache_dir)}

    images_root = cache_dir.parent
    archive_name = title_prefix_from_keyword(keyword)
    target_dir = images_root / archive_name
    if target_dir.exists():
        target_dir = images_root / f'{archive_name}_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
    shutil.move(str(cache_dir), str(target_dir))
    cache_dir.mkdir(parents=True, exist_ok=True)
    return {
        'archived': True,
        'keyword': keyword,
        'archive_dir': str(target_dir),
        'cache_dir': str(cache_dir),
    }


def archive_cache_for_keyword_change(cache_dir: Path, old_keyword: str, new_keyword: str) -> dict:
    if not keyword_changed(old_keyword, new_keyword):
        cache_dir.mkdir(parents=True, exist_ok=True)
        return {'archived': False, 'reason': 'same_keyword', 'cache_dir': str(cache_dir)}
    summary = archive_cache(cache_dir, old_keyword)
    summary.update({
        'old_keyword': old_keyword,
        'new_keyword': new_keyword,
    })
    return summary


def _replace_whole_word(text: str, old: str, new: str) -> str:
    """只替换作为完整词出现的 old,避免把 old 当子串误伤其它单词.

    例如 old='si',new='miao' 时,绝不能把 'session' 改成 'sesmiaoon'.
    用词边界 \\b 包裹 old;若 old 含正则元字符或非词字符(如短语,含空格),
    则退回到带边界断言的转义匹配.
    """
    import re
    if not old or old == new:
        return text
    pattern = r'(?<![0-9A-Za-z])' + re.escape(old) + r'(?![0-9A-Za-z])'
    return re.sub(pattern, lambda _m: new, text)


def update_task_search_keyword(task_file: Path, new_keyword: str) -> dict:
    import re
    if not task_file.exists():
        raise FileNotFoundError(f'task.md not found: {task_file}')
    text = task_file.read_text(encoding='utf-8')
    old_keyword = detect_search_keyword(text)
    old_prefix = title_prefix_from_keyword(old_keyword)
    new_keyword = re.sub(r'\s+', ' ', new_keyword).strip()
    if not new_keyword:
        raise ValueError('搜索词不能为空')
    new_prefix = title_prefix_from_keyword(new_keyword)

    replacements = {
        old_keyword: new_keyword,
        old_prefix: new_prefix,
    }
    for old, new in replacements.items():
        text = _replace_whole_word(text, old, new)

    task_file.write_text(text, encoding='utf-8')
    return {
        'task_file': str(task_file),
        'old_keyword': old_keyword,
        'new_keyword': new_keyword,
        'old_title_prefix': old_prefix,
        'new_title_prefix': new_prefix,
    }


def update_cache_keyword(cache_dir: Path, keyword: str) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    for filename in ('progress.json', 'run_config.json'):
        path = cache_dir / filename
        try:
            data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        data['keyword'] = keyword
        data['title_prefix'] = title_prefix_from_keyword(keyword)
        data['updated_at'] = datetime.now(timezone.utc).isoformat()
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def normalize_progress_page(
    cache_dir: Path,
    *,
    max_reasonable_page: int,
    fallback_page: int,
) -> dict:
    """
    Prevent LLM recovery loops from leaving the checkpoint on extreme pages like 999/5000.
    The downloader should advance pages deterministically; deep jumps are treated as bad state.
    """
    progress_path = cache_dir / 'progress.json'
    if not progress_path.exists():
        return {'changed': False, 'reason': 'missing_progress'}
    try:
        progress = json.loads(progress_path.read_text(encoding='utf-8'))
    except json.JSONDecodeError:
        return {'changed': False, 'reason': 'invalid_json'}
    if not isinstance(progress, dict):
        return {'changed': False, 'reason': 'invalid_progress'}

    try:
        next_page = int(progress.get('next_page') or progress.get('current_page') or 1)
    except (TypeError, ValueError):
        next_page = 1
    try:
        current_page = int(progress.get('current_page') or next_page)
    except (TypeError, ValueError):
        current_page = next_page

    if next_page <= max_reasonable_page and current_page <= max_reasonable_page:
        return {'changed': False, 'next_page': next_page, 'current_page': current_page}

    old = {'current_page': current_page, 'next_page': next_page, 'next_index': progress.get('next_index')}
    progress.update({
        'current_page': fallback_page,
        'next_page': fallback_page,
        'next_index': 0,
        'source': f'normalized_extreme_page_over_{max_reasonable_page}',
        'previous_bad_page': old,
        'updated_at': datetime.now(timezone.utc).isoformat(),
    })
    progress_path.write_text(json.dumps(progress, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'changed': True, 'old': old, 'new_page': fallback_page, 'max_reasonable_page': max_reasonable_page}


def sync_progress_from_page_queue(
    cache_dir: Path,
    *,
    site_id: str = 'idp',
    target_count: int,
    max_reasonable_page: int,
    fallback_page: int,
) -> dict:
    keyword = detect_search_keyword(TASK_FILE.read_text(encoding='utf-8')) if TASK_FILE.exists() else 'china buddhist'
    active = select_next_page(
        cache_dir,
        site_id=site_id,
        keyword=keyword,
        target_count=target_count,
        fallback_page=fallback_page,
        max_reasonable_page=max_reasonable_page,
    )
    progress_path = cache_dir / f'{site_id}_progress.json'
    try:
        progress = json.loads(progress_path.read_text(encoding='utf-8')) if progress_path.exists() else {}
    except json.JSONDecodeError:
        progress = {}
    if not isinstance(progress, dict):
        progress = {}
    progress.update({
        'keyword': keyword,
        'target_count': target_count,
        'current_page': active['page'],
        'next_page': active['page'],
        'next_index': active['next_index'],
        'source': f'synced_from_{site_id}_page_progress',
        'updated_at': datetime.now(timezone.utc).isoformat(),
    })
    progress_path.write_text(json.dumps(progress, ensure_ascii=False, indent=2), encoding='utf-8')
    return active


def apply_keyword_change(cache_dir: Path, new_keyword: str) -> dict | None:
    """非交互地把搜索词切换为 new_keyword:归档旧缓存,改写 task.md,更新缓存内关键词.
    若关键词未变化则返回 None(不做任何破坏性操作)."""
    new_keyword = (new_keyword or '').strip()
    if not new_keyword:
        raise ValueError('搜索词不能为空')
    old_keyword = detect_search_keyword(TASK_FILE.read_text(encoding='utf-8')) if TASK_FILE.exists() else 'china buddhist'
    if not keyword_changed(old_keyword, new_keyword):
        return None
    archive_summary = archive_cache_for_keyword_change(cache_dir, old_keyword, new_keyword)
    summary = update_task_search_keyword(TASK_FILE, new_keyword)
    update_cache_keyword(cache_dir, summary['new_keyword'])
    result = {'search_update': summary, 'cache_archive': archive_summary}
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return result


def configure_before_run(
    cache_dir: Path,
    resume_choice: bool | None = None,
    *,
    keyword_override: str | None = None,
    target_override: int | None = None,
    site_override: str | None = None,
    allowed_hosts_override: str | None = None,
    site_label_override: str | None = None,
    mode_override: str | None = None,
    item_selector_override: str | None = None,
    force_generic_override: bool | None = None,
    site_id_override: str | None = None,
    site_defaults: dict | None = None,
    interactive_site: bool = False,
) -> bool:
    import re

    import render_task

    # 非交互模式:由 GUI/脚本通过任一任务参数传入,或在没有 TTY 时不再阻塞 input().
    non_interactive = (not interactive_site) and (
        any(value is not None for value in (
            keyword_override, target_override, site_override, allowed_hosts_override,
            mode_override, item_selector_override, force_generic_override,
        ))
        or not sys.stdin.isatty()
    )

    cfg = render_task.load_config()
    if site_defaults:
        # 续跑沿用本目录的搜索词，避免与菜单默认值比较后误归档。
        previous = cache_dir / 'run_config.json'
        if previous.exists():
            saved = json.loads(previous.read_text(encoding='utf-8'))
            site_defaults = {**site_defaults, **{k: saved[k] for k in ('keyword', 'target_count') if saved.get(k)}}
    # 菜单选择站点时，先用该站点自己的默认值作为本轮配置基线；
    # 关键词和目标数量随后仍由下面的交互询问决定。
    if site_defaults:
        for key in (
            'keyword', 'target_count', 'site_url', 'site_label', 'site_id',
            'allowed_hosts', 'mode', 'item_selector', 'force_generic',
        ):
            if key in site_defaults:
                cfg[key] = site_defaults[key]
    # 与现有 task.md 保持连续:未显式覆盖时,沿用 task.md 当前的关键词/目标,
    # 避免渲染把运行中途改过的值重置回 task_config.json 旧值.
    if TASK_FILE.exists() and not site_defaults:
        task_text = TASK_FILE.read_text(encoding='utf-8')
        current_keyword = detect_search_keyword(task_text)
        current_target = detect_task_target(task_text)
        if keyword_override is None and current_keyword:
            cfg['keyword'] = current_keyword
        if target_override is None and current_target:
            cfg['target_count'] = current_target

    # 搜索词:变更则归档旧缓存 + 更新缓存内关键词(task.md 最终由渲染器统一写).
    new_keyword = keyword_override
    if new_keyword is None and not non_interactive and yes_or_no('是否要修改搜索词?[y/N]: '):
        new_keyword = input('请输入新的搜索词: ').strip()
    if new_keyword:
        new_keyword = re.sub(r'\s+', ' ', new_keyword).strip()
        old_keyword = cfg['keyword']
        if keyword_changed(old_keyword, new_keyword):
            archive_cache_for_keyword_change(cache_dir, old_keyword, new_keyword)
            update_cache_keyword(cache_dir, new_keyword)
        cfg['keyword'] = new_keyword

    # 目标值:更新缓存断点状态(progress.json / run_config);task.md 由渲染器统一写.
    new_target = target_override
    if new_target is None and not non_interactive and yes_or_no('是否要修改目标下载数量?[y/N]: '):
        new_target = int(input('请输入新的目标总下载数量: ').strip())
    if new_target is not None:
        summary = configure_target(cache_dir, int(new_target), update_task=False)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
        cfg['target_count'] = int(new_target)

    # 其它任务参数(站点 / 白名单 / 模式 / item 选择器 / force_generic).
    if site_override is not None:
        cfg['site_url'] = site_override
    if site_label_override is not None:
        cfg['site_label'] = site_label_override
    if site_id_override is not None:
        cfg['site_id'] = site_id_override
    if allowed_hosts_override is not None:
        cfg['allowed_hosts'] = [h.strip() for h in allowed_hosts_override.split(',') if h.strip()]
    if mode_override is not None:
        cfg['mode'] = mode_override
    if item_selector_override is not None:
        cfg['item_selector'] = item_selector_override
    if force_generic_override is not None:
        cfg['force_generic'] = bool(force_generic_override)

    # 单一真相源写回 + 权威渲染 task.md(task.md 不再手改).
    cfg = render_task.normalize_config(cfg)
    render_task.save_config(cfg)
    render_task.render_to_task(cfg)
    print(f'📝 已从 task_template.md 渲染 task.md（keyword={cfg["keyword"]!r}, '
          f'target={cfg["target_count"]}, mode={cfg["mode"]}, force_generic={cfg["force_generic"]}）', flush=True)

    if resume_choice is not None:
        print('♻️ 已通过参数选择断点续跑' if resume_choice else '🆕 已通过参数选择从头开始')
        return resume_choice
    if non_interactive:
        # 没有显式 --resume/--new-run 时,非交互默认从头开始,避免阻塞在 input().
        return False
    return yes_or_no('是否从上次断点续跑?[y/N]: ')


def start_quit_listener(stop_event: threading.Event) -> threading.Thread:
    """
    Listen for "quit" in the supervisor process. The child main.py input monitor is disabled
    while supervised so this is the single owner of terminal input.
    """
    def listen() -> None:
        print("\n💡 自动运行中输入 'quit' 并回车可停止当前轮并退出自动重启.\n", flush=True)
        while not stop_event.is_set():
            try:
                line = sys.stdin.readline()
            except Exception:
                return
            if not line:
                return
            if line.strip().lower() == 'quit':
                print("\n⚠️ 收到 quit,正在停止当前 main.py 子进程并退出自动运行...\n", flush=True)
                stop_event.set()
                return

    thread = threading.Thread(target=listen, daemon=True)
    thread.start()
    return thread


def read_target_from_task(task_file: Path = TASK_FILE) -> int:
    if not task_file.exists():
        raise FileNotFoundError(f'task.md not found: {task_file}')
    target = detect_task_target(task_file.read_text(encoding='utf-8'))
    if target is None:
        raise ValueError(f'Cannot find target count in {task_file}')
    return target


def read_downloaded_count(cache_dir: Path = DEFAULT_CACHE_DIR) -> int:
    record_file = cache_dir / 'image_record.jsonl'
    if not record_file.exists():
        return 0
    count = 0
    for line in record_file.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and record.get('status') == 'downloaded':
            count += 1
    return count


def import_sqlite(cache_dir: Path) -> None:
    script = BASE_DIR / 'scripts' / 'import_records_to_sqlite.py'
    if not script.is_file():
        raise FileNotFoundError(script)
    subprocess.run(
        [
            sys.executable,
            str(script),
            '--record-file',
            str(cache_dir / 'image_record.jsonl'),
            '--image-dir',
            str(cache_dir),
            '--db-file',
            str(cache_dir / 'image_catalog.sqlite3'),
            '--source-site', 'auto',
            '--json',
        ],
        cwd=str(BASE_DIR),
        env={**os.environ.copy(), 'PYTHONIOENCODING': 'utf-8'},
        check=True,
    )


def run_main_subprocess(
    cache_dir: Path,
    round_number: int,
    stop_event: threading.Event,
    *,
    resume_run: bool,
    round_timeout: int = 0,
) -> int:
    log_file = cache_dir / 'auto_runner.log' if resume_run else LOGS / f'auto_runner_round_{os.getpid()}_{round_number}.log'
    env = {
        **os.environ.copy(),
        'BROWSER_USE_RESUME_RUN': '1' if resume_run else '0',
        'BROWSER_USE_RUN_DIR': str(cache_dir.resolve()),
        'BROWSER_USE_IMAGE_DIR': str(cache_dir.resolve()),
        'BROWSER_USE_AGENT_DATA_DIR': str(cache_dir.resolve()),
        'BROWSER_USE_LLM_TIMEOUT': os.environ.get('BROWSER_USE_LLM_TIMEOUT', '180'),
        'BROWSER_USE_STEP_TIMEOUT': os.environ.get('BROWSER_USE_STEP_TIMEOUT', '1800'),
        'BROWSER_USE_DISABLE_INPUT_MONITOR': '1',
        'PYTHONIOENCODING': 'utf-8',
    }
    # POSIX 下新建会话,使整个子进程树共享进程组,便于 os.killpg 兜底清理.
    popen_kwargs: dict = {}
    if os.name != 'nt':
        popen_kwargs['start_new_session'] = True

    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open('a', encoding='utf-8') as log:
        start_line = f'\n=== auto round {round_number} started {datetime.now(timezone.utc).isoformat()} ==='
        print(start_line, flush=True)
        log.write(start_line + '\n')
        log.flush()
        process = subprocess.Popen(
            [sys.executable, str(BASE_DIR / 'worker.py')],
            cwd=str(BASE_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            **popen_kwargs,
        )

        # 进程退出后用于停掉两个看门狗线程,避免它们空转.
        finished_event = threading.Event()
        timed_out = threading.Event()

        def stop_child_on_quit() -> None:
            # 等待用户 quit 或进程自然结束,二者先到先停.
            while not finished_event.is_set():
                if stop_event.wait(timeout=0.5):
                    if process.poll() is None:
                        terminate_process_tree(process)
                    return

        def kill_on_timeout() -> None:
            if round_timeout <= 0:
                return
            if finished_event.wait(timeout=round_timeout):
                return  # 进程已正常结束
            if process.poll() is None:
                timed_out.set()
                msg = f'\n⏱️ 第 {round_number} 轮超过 {round_timeout}s 仍未结束，判定卡死，清理进程树...'
                print(msg, flush=True)
                log.write(msg + '\n')
                log.flush()
                terminate_process_tree(process)

        threading.Thread(target=stop_child_on_quit, daemon=True).start()
        threading.Thread(target=kill_on_timeout, daemon=True).start()

        assert process.stdout is not None
        for line in process.stdout:
            print(line, end='', flush=True)
            log.write(line)
            log.flush()
            if stop_event.is_set() and process.poll() is None:
                terminate_process_tree(process)
        returncode = process.wait()
        finished_event.set()  # 通知看门狗线程退出
        # 进程退出后,确保没有残留的孤儿子进程(Chromium)继续占用 profile 锁.
        terminate_process_tree(process)
        status = 'timeout' if timed_out.is_set() else str(returncode)
        end_line = f'\n=== auto round {round_number} exited {status} {datetime.now(timezone.utc).isoformat()} ==='
        print(end_line, flush=True)
        log.write(end_line + '\n')
    if not resume_run and log_file.exists():
        cache_dir.mkdir(parents=True, exist_ok=True)
        with (cache_dir / 'auto_runner.log').open('a', encoding='utf-8') as cache_log:
            cache_log.write(log_file.read_text(encoding='utf-8'))
        log_file.unlink()
    return int(returncode)


# === 方案C:自动刷新 Cloudflare 通行证(cf_clearance)===
# 由 fetch_cf_cookie.py(在隔离的 Scrapling 解释器里)取证,产出 storage_state JSON,
# 通过 BROWSER_USE_STORAGE_STATE 透传给 worker.py 子进程注入.整套功能完全可选:未配置
# BROWSER_USE_SCRAPLING_PYTHON 时静默关闭,不影响原有行为.
CF_REFRESH_MARGIN_SECONDS = 180  # cf_clearance 距过期不足该秒数即视为需要刷新


def _storage_state_path() -> Path:
    """storage_state 输出/读取路径(默认脚本目录下 cf_storage.json,相对脚本位置)."""
    configured = os.environ.get('BROWSER_USE_STORAGE_STATE', '').strip()
    if configured:
        return Path(configured)
    # fetch_cf_cookie.py 的当前默认输出在项目根目录；旧版 scripts/ 文件仅作回退。
    default = BASE_DIR / 'cf_storage.json'
    if default.exists():
        return default
    return BASE_DIR / 'scripts' / 'cf_storage.json'


def _scrapling_python() -> str | None:
    """返回可用于运行 fetch_cf_cookie.py 的 Scrapling 解释器路径;未配置/不存在则 None."""
    configured = os.environ.get('BROWSER_USE_SCRAPLING_PYTHON', '').strip()
    if not configured:
        return None
    if not Path(configured).exists():
        print(f"⚠️ BROWSER_USE_SCRAPLING_PYTHON 指向的解释器不存在：{configured}，自动刷新 cookie 已关闭", flush=True)
        return None
    return configured


def _cf_cookie_fresh(path: Path, margin: int = CF_REFRESH_MARGIN_SECONDS) -> bool:
    """判断现有 storage_state 是否仍持有未临近过期的 cf_clearance."""
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, OSError):
        return False
    meta = data.get('_meta', {}) if isinstance(data, dict) else {}
    if not meta.get('cf_clearance_present'):
        return False
    expires = meta.get('cf_clearance_expires')
    if not isinstance(expires, (int, float)) or expires <= 0:
        # 无过期信息时保守地认为新鲜(避免每轮都刷),靠 force 刷新兜底.
        return True
    return time.time() < (expires - margin)


def ensure_cf_cookie(stop_event: threading.Event, *, force: bool = False, reason: str = '') -> None:
    """确保 storage_state 持有有效 cf_clearance;过期/缺失或 force 时调用取证脚本刷新.

    取证脚本继承当前进程的环境变量(含 BROWSER_USE_PROXY_* / BROWSER_USE_CF_URL / BROWSER_USE_STORAGE_STATE),
    因此取证与 browser-use 共用同一代理 / 出口 IP -- 这是 cf_clearance 生效的前提.
    """
    python = _scrapling_python()
    if python is None:
        return  # 功能未启用,静默跳过
    if stop_event.is_set():
        return
    path = _storage_state_path()
    if not force and _cf_cookie_fresh(path):
        return

    label = reason or ('强制刷新' if force else '刷新')
    print(f"🍪 [{label}] 调用 Scrapling 取证刷新 cf_clearance …", flush=True)
    env = {**os.environ.copy(), 'PYTHONIOENCODING': 'utf-8', 'BROWSER_USE_STORAGE_STATE': str(path)}
    try:
        proc = subprocess.run(
            [python, str(BASE_DIR / 'scripts' / 'fetch_cf_cookie.py')],
            cwd=str(BASE_DIR),
            env=env,
            timeout=int(os.environ.get('BROWSER_USE_CF_FETCH_TIMEOUT', '300')),
        )
    except subprocess.TimeoutExpired:
        print("⚠️ cf_clearance 取证超时,本轮沿用现有 cookie(若有).", flush=True)
        return
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ cf_clearance 取证调用失败：{type(exc).__name__}: {exc}", flush=True)
        return
    if proc.returncode == 0:
        print(f"✅ cf_clearance 已刷新 → {path}", flush=True)
    elif proc.returncode == 2:
        print("⚠️ 取证完成但未获 cf_clearance(可能本就放行,或 IP 信誉被挡需换住宅代理).", flush=True)
    else:
        print(f"⚠️ 取证脚本返回码 {proc.returncode}，本轮沿用现有 cookie（若有）。", flush=True)


def auto_run_until_target(
    *,
    cache_dir: Path,
    site_id: str = 'idp',
    resume_first_round: bool,
    max_rounds: int,
    max_no_progress_rounds: int,
    sleep_seconds: int,
    cooldown_seconds: int,
    cooldown_max_seconds: int,
    max_reasonable_page: int,
    fallback_page: int,
    round_timeout: int = 0,
) -> dict:
    target = read_target_from_task()
    cache_dir.mkdir(parents=True, exist_ok=True)
    if resume_first_round:
        configure_target(cache_dir, target, update_task=False)
    else:
        keyword = detect_search_keyword(TASK_FILE.read_text(encoding='utf-8')) if TASK_FILE.exists() else 'china buddhist'
        archive_summary = archive_cache(cache_dir, keyword)
        if archive_summary.get('archived'):
            print(f"🆕 已归档旧缓存并从头开始: {json.dumps(archive_summary, ensure_ascii=False)}", flush=True)

    stop_event = threading.Event()
    start_quit_listener(stop_event)
    no_progress_rounds = 0
    history: list[dict] = []

    # 方案C:让 main.py 子进程读到 storage_state 路径,注入 cf_clearance 通行证.
    # 即使未配置 Scrapling 解释器(无自动刷新),只要 storage_state 文件存在(手动取证),
    # 也透传给 worker.py 注入浏览器.
    storage_path = _storage_state_path()
    needs_cf = SITE_CONFIGS.get(site_id, {}).get('needs_cf', True)
    if needs_cf:
        os.environ['BROWSER_USE_STORAGE_STATE'] = str(storage_path)
        if _scrapling_python() is not None:
            ensure_cf_cookie(stop_event, reason='启动前预取')
        elif storage_path.exists():
            print(f"🍪 检测到手动取证的 cf_clearance 通行证 → {storage_path}，将注入浏览器", flush=True)
        else:
            print(f"⚠️  storage_state 文件不存在({storage_path})，本次不注入 cf_clearance。请先运行 fetch_cf_cookie.py 取证。", flush=True)
    else:
        os.environ.pop('BROWSER_USE_STORAGE_STATE', None)

    for round_number in range(1, max_rounds + 1):
        if stop_event.is_set():
            break
        if clear_stale_run_lock(cache_dir):
            print("🧹 已清理上一轮遗留的 run.lock(PID 已退出)", flush=True)
        target = read_target_from_task()
        before = read_downloaded_count(cache_dir)
        if before >= target:
            break

        resume_this_round = should_resume_round(resume_first_round=resume_first_round, downloaded_count=before)
        if resume_this_round:
            configure_target(cache_dir, target, update_task=False)
            normalize_result = normalize_progress_page(
                cache_dir,
                max_reasonable_page=max_reasonable_page,
                fallback_page=fallback_page,
            )
            if normalize_result.get('changed'):
                print(f"⚠️ 已修正异常续跑页: {json.dumps(normalize_result, ensure_ascii=False)}", flush=True)
            active_page = sync_progress_from_page_queue(
                cache_dir,
                site_id=site_id,
                target_count=target,
                max_reasonable_page=max_reasonable_page,
                fallback_page=fallback_page,
            )
            print(f"📌 页面队列选择续跑点: page={active_page['page']}, index={active_page['next_index']}", flush=True)
        else:
            print("🆕 本轮选择从头开始,不读取或同步续跑点", flush=True)

        # 方案C:跑前确保通行证新鲜(过期/缺失才会真正去刷,否则秒返回).
        ensure_cf_cookie(stop_event, reason=f'第{round_number}轮跑前检查')

        returncode = run_main_subprocess(
            cache_dir, round_number, stop_event, resume_run=resume_this_round, round_timeout=round_timeout
        )
        if returncode == LLM_BLOCKED_EXIT_CODE:
            print(
                '🛑 子进程报告 LLM 端点被拦截(退出码 3),停止自动重试.'
                '请连接校园网/VPN 或检查 OPENAI_API_KEY / OPENAI_BASE_URL 后重新运行.',
                flush=True,
            )
            history.append({
                'round': round_number,
                'target': target,
                'before': before,
                'after': read_downloaded_count(cache_dir),
                'delta': 0,
                'returncode': returncode,
                'resume_run': resume_this_round,
                'fatal': 'llm_endpoint_blocked',
                'finished_at': datetime.now(timezone.utc).isoformat(),
            })
            break

        # CF 看门狗退出码:cookie 过期,强制刷新后继续下一轮
        if returncode == CF_BLOCKED_EXIT_CODE:
            print(
                f'🍪 第 {round_number} 轮因 Cloudflare 拦截退出(退出码 4)，强制刷新 cf_clearance 后重跑…',
                flush=True,
            )
            ensure_cf_cookie(stop_event, force=True, reason='CF 看门狗检测到 cookie 过期')
            # 不计入无进展轮次(这是正常的 cookie 刷新流程)
            no_progress_rounds = 0
            continue

        configure_target(cache_dir, target, update_task=False)
        after = read_downloaded_count(cache_dir)
        delta = after - before
        history.append({
            'round': round_number,
            'target': target,
            'before': before,
            'after': after,
            'delta': delta,
            'returncode': returncode,
            'resume_run': resume_this_round,
            'finished_at': datetime.now(timezone.utc).isoformat(),
        })

        if after >= target:
            break
        progress_file = cache_dir / f'{site_id}_progress.json'
        if site_id == 'huntington' and progress_file.exists():
            if json.loads(progress_file.read_text(encoding='utf-8')).get('results_exhausted'):
                print(f'Huntington 检索结果已耗尽，已记录 {after}/{target} 张。', flush=True)
                break
        if RUN_ONCE:
            print("🔂 RUN_ONCE=1:已完成单次运行,按设置停止(不再继续重跑)", flush=True)
            break
        if stop_event.is_set():
            break
        if delta <= 0:
            no_progress_rounds += 1
        else:
            no_progress_rounds = 0
        if no_progress_rounds >= max_no_progress_rounds:
            print(f'🛑 连续 {no_progress_rounds} 轮无新增，任务未完成；最后进程退出码={returncode}，当前 {after}/{target}。保留断点供恢复。', flush=True)
            break
        # 自适应冷却:本轮无新增通常意味着被 Cloudflare 限流,递增退避等待限流窗口恢复;
        # 有新增时只做正常的轻量间隔.
        if no_progress_rounds > 0 and cooldown_seconds > 0:
            cooldown = min(cooldown_seconds * (2 ** (no_progress_rounds - 1)), cooldown_max_seconds)
            print(
                f"🧊 第 {round_number} 轮无新增（可能被反爬限流），冷却 {cooldown}s "
                f"让限流窗口恢复后再续跑…（连续无进展 {no_progress_rounds}/{max_no_progress_rounds}）",
                flush=True,
            )
            # 方案C:无新增多半是 cf_clearance 失效或本会话被挑战,强制重新取证一张通行证.
            ensure_cf_cookie(stop_event, force=True, reason='疑似被限流,强制刷新通行证')
            _interruptible_sleep(cooldown, stop_event)
        elif sleep_seconds > 0:
            _interruptible_sleep(sleep_seconds, stop_event)

    final_count = read_downloaded_count(cache_dir)
    postprocess_ok = True
    if final_count:
        config = json.loads((TASK_DIR / 'task_config.json').read_text(encoding='utf-8'))
        print('\n=== 监工结束：前缀整理与 SQLite 数据库导入 ===', flush=True)
        result = subprocess.run(
            [sys.executable, str(BASE_DIR / 'scripts' / 'prefix_images_and_import.py'),
             '--folder', str(cache_dir.resolve()), '--site', config['site_id'],
             '--keyword', config['keyword'], '--remove-sequence'],
            cwd=str(BASE_DIR),
            env={**os.environ.copy(), 'PYTHONIOENCODING': 'utf-8'},
            check=False,
        )
        postprocess_ok = result.returncode == 0
        if not postprocess_ok:
            print(f'⚠️ 最终整理或数据库导入失败，退出码 {result.returncode}，请检查上述错误。', flush=True)
    summary = {
        'postprocess_ok': postprocess_ok,
        'target': read_target_from_task(),
        'downloaded_records': final_count,
        'remaining_records': max(0, read_target_from_task() - final_count),
        'max_rounds': max_rounds,
        'max_no_progress_rounds': max_no_progress_rounds,
        'cooldown_seconds': cooldown_seconds,
        'cooldown_max_seconds': cooldown_max_seconds,
        'resume_first_round': resume_first_round,
        'max_reasonable_page': max_reasonable_page,
        'fallback_page': fallback_page,
        'round_timeout': round_timeout,
        'history': history,
        'completed': final_count >= read_target_from_task(),
    }
    (cache_dir / 'auto_runner_summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Auto-run worker.py until task.md target is reached.')
    parser.add_argument('--cache-dir', type=Path, help='仅用于该站点的独立下载缓存目录')
    parser.add_argument('--keyword', type=str, default=None, help='非交互地设置搜索词;与当前不同则归档旧缓存并改写 task.md')
    parser.add_argument('--target', type=int, default=None, help='非交互地设置目标下载总数并写入 task.md')
    parser.add_argument('--site', type=str, default=None, help='目标站点首页 URL(写入 task_config.json 并渲染 task.md)')
    parser.add_argument('--operation', choices=('crawl', 'adapt', 'delete'), default=None,
                        help='启动操作：已有站点爬取、新网站适配、删除新增适配器；不传则显示菜单')
    parser.add_argument('--site-id', type=str, default=None, help='动态站点标识（新网站 generic 运行内部使用）')
    parser.add_argument('--allowed-hosts', type=str, default=None, help='允许下载的域名后缀白名单,逗号分隔')
    parser.add_argument('--mode', choices=('idp_batch', 'generic_per_item'), default=None,
                        help='任务模式:idp_batch(站点专属批量)| generic_per_item(任意站点逐 item 稳定路径)')
    parser.add_argument('--item-selector', type=str, default=None, help='非注册站点的 item 详情链接 CSS 选择器(generic 模式)')
    fg = parser.add_mutually_exclusive_group()
    fg.add_argument('--force-generic', dest='force_generic', action='store_true', default=None,
                    help='通用下载跳过站点专属 manifest 加速(稳定优先)')
    fg.add_argument('--no-force-generic', dest='force_generic', action='store_false', default=None,
                    help='关闭 force_generic')
    parser.add_argument('--max-rounds', type=int, default=100)
    parser.add_argument('--max-no-progress-rounds', type=int, default=3)
    parser.add_argument('--sleep-seconds', type=int, default=5)
    parser.add_argument(
        '--cooldown-seconds',
        type=int,
        default=int(os.environ.get('BROWSER_USE_COOLDOWN_SECONDS', '60')),
        help='某一轮无新增(疑似被反爬限流)时的基础冷却秒数,按连续无进展轮次指数递增;<=0 表示沿用 --sleep-seconds',
    )
    parser.add_argument(
        '--cooldown-max-seconds',
        type=int,
        default=int(os.environ.get('BROWSER_USE_COOLDOWN_MAX_SECONDS', '600')),
        help='自适应冷却的上限秒数',
    )
    parser.add_argument(
        '--page-delay-seconds',
        type=float,
        default=float(os.environ.get('BROWSER_USE_PAGE_DELAY_SECONDS', '12')),
        help='每页批量下载前的节流延时秒数,降低触发 Cloudflare 限流概率;传给子进程的 BROWSER_USE_PAGE_DELAY_SECONDS(默认 12)',
    )
    parser.add_argument('--max-reasonable-page', type=int, default=200, help='超过该页码的断点会被视为异常跳页')
    parser.add_argument('--fallback-page', type=int, default=1, help='发现异常跳页且没有可靠续跑点时从该页重新开始')
    parser.add_argument(
        '--round-timeout',
        type=int,
        default=int(os.environ.get('BROWSER_USE_ROUND_TIMEOUT', '0')),
        help='单轮 main.py 的最长运行秒数,超时判定卡死并清理进程树;<=0 表示不限制',
    )
    # === 反爬:真实 Chrome profile + 可选代理(绕过 Cloudflare 人机验证)===
    # Cloudflare Turnstile 主要按后台指纹 + IP 信誉判定,而非"点击复选框"本身.
    # 用带真实 cookie/cf_clearance 的 Chrome profile 出场可让目标站静默放行.
    parser.add_argument(
        '--chrome-executable',
        type=str,
        default=os.environ.get('BROWSER_USE_CHROME_EXECUTABLE', ''),
        help='真实 Chrome 可执行文件路径(与 --chrome-user-data-dir 同时设置才启用真实 Chrome)',
    )
    parser.add_argument(
        '--chrome-user-data-dir',
        type=str,
        default=os.environ.get('BROWSER_USE_CHROME_USER_DATA_DIR', ''),
        help='真实 Chrome 用户数据目录(须先完全关闭该 Chrome,避免 profile 被占用)',
    )
    parser.add_argument(
        '--chrome-profile-directory',
        type=str,
        default=os.environ.get('BROWSER_USE_CHROME_PROFILE_DIRECTORY', 'Default'),
        help="Chrome profile 子目录名(默认 'Default')",
    )
    parser.add_argument(
        '--proxy-server',
        type=str,
        default=os.environ.get('BROWSER_USE_PROXY_SERVER', ''),
        help='可选代理服务器,如 http://user:pass@host:port(攻击 Cloudflare 的 IP 信誉层)',
    )
    # === 方案C:用 Scrapling 自动取 cf_clearance 通行证并注入 ===
    parser.add_argument(
        '--scrapling-python',
        type=str,
        default=os.environ.get('BROWSER_USE_SCRAPLING_PYTHON', ''),
        help='安装了 scrapling[fetchers] 的解释器路径;设置后启用自动取证/刷新 cf_clearance(不设则关闭)',
    )
    parser.add_argument(
        '--cf-url',
        type=str,
        default=os.environ.get('BROWSER_USE_CF_URL', ''),
        help='取 cf_clearance 的目标 URL(默认目标站首页,由 fetch_cf_cookie.py 兜底)',
    )
    parser.add_argument(
        '--storage-state',
        type=str,
        default=os.environ.get('BROWSER_USE_STORAGE_STATE', ''),
        help='storage_state JSON 路径(取证输出 + worker.py 注入;默认脚本目录下 cf_storage.json)',
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--resume', action='store_true', help='第一轮从上次断点续跑')
    mode.add_argument('--new-run', action='store_true', help='第一轮归档旧 ImagesCache 并从头开始')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    resume_choice = True if args.resume else False if args.new_run else None

    # -----------------------------------------------------------------------
    # 第一步:选择操作；显式 --site 保持兼容非交互调用
    # -----------------------------------------------------------------------
    while True:
        operation = args.operation or ('crawl' if args.site else select_operation())
        if operation is None:
            return 0
        if operation == 'delete':
            delete_adapter_menu()
            if args.operation:
                return 0
            continue
        if operation == 'adapt':
            site_url = args.site or prompt_new_site_url()
            if site_url is None:
                if args.operation:
                    return 0
                continue
            parsed = urlparse(site_url)
            if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
                print('❌ 新网站地址必须是带 http:// 或 https:// 的完整网址。')
                return 2
            return run_new_site_codegen(site_url)
        try:
            selection = select_site(args.site)
        except ValueError as exc:
            print(f'❌ {exc}')
            return 2
        if selection is None:
            if args.operation or args.site:
                return 0
            continue
        site_key, site_info = selection
        break
    if site_key == NEW_SITE_KEY and not os.environ.get('BROWSER_USE_GENERATED_WORKSPACE', '').strip():
        return run_new_site_codegen(site_info['site_url'])
    site_key = str(args.site_id or site_info.get('site_id') or site_key)
    config_dir = site_info['config_dir']
    cache_dir = args.cache_dir.expanduser().absolute() if getattr(args, 'cache_dir', None) else site_info['cache_dir']
    if (cache_dir.is_symlink() or cache_dir.is_junction()
            or cache_dir.resolve() in (BASE_DIR, DATA, COLLECTIONS)
            or cache_dir.resolve() in BASE_DIR.parents or cache_is_locked(cache_dir)):
        raise ValueError(f'不安全或占用中的缓存目录 {cache_dir}')
    if getattr(args, 'cache_dir', None) and cache_has_content(cache_dir) and not (cache_dir / 'run_config.json').is_file():
        raise ValueError('自定义 Agent 缓存须为空或含有 run_config.json')
    needs_cf = site_info['needs_cf']

    configure_logs()
    TASK_DIR.mkdir(parents=True, exist_ok=True)
    site_config = config_dir / 'task_config.json'
    root_config = TASK_DIR / 'task_config.json'
    if site_key in SITE_CONFIGS and not site_config.is_file():
        raise FileNotFoundError(f'缺少站点配置 {site_config}')
    if site_key in SITE_CONFIGS and site_config != root_config:
        shutil.copy2(str(site_config), str(root_config))
        print(f'📋 已加载 {site_key} 站点配置 → {root_config}')

    # -----------------------------------------------------------------------
    # 第二步:设置环境变量
    # -----------------------------------------------------------------------
    # 让每页节流延时对子进程 main.py 生效(批量下载工具读取该环境变量).
    if args.page_delay_seconds and args.page_delay_seconds > 0:
        os.environ['BROWSER_USE_PAGE_DELAY_SECONDS'] = str(args.page_delay_seconds)
    # 透传真实 Chrome / 代理配置给子进程 main.py(build_browser 读取这些环境变量).
    if args.chrome_executable:
        os.environ['BROWSER_USE_CHROME_EXECUTABLE'] = args.chrome_executable
    if args.chrome_user_data_dir:
        os.environ['BROWSER_USE_CHROME_USER_DATA_DIR'] = args.chrome_user_data_dir
    if args.chrome_profile_directory:
        os.environ['BROWSER_USE_CHROME_PROFILE_DIRECTORY'] = args.chrome_profile_directory
    if args.proxy_server:
        os.environ['BROWSER_USE_PROXY_SERVER'] = args.proxy_server

    # 方案C:仅当站点需要 CF 时才透传取证配置.
    if needs_cf:
        if args.scrapling_python:
            os.environ['BROWSER_USE_SCRAPLING_PYTHON'] = args.scrapling_python
        if args.cf_url:
            os.environ['BROWSER_USE_CF_URL'] = args.cf_url
        if args.storage_state:
            os.environ['BROWSER_USE_STORAGE_STATE'] = args.storage_state
    else:
        # 站点不需要 CF，清除所有 CF 相关环境变量，
        # _scrapling_python() 返回 None → ensure_cf_cookie 静默跳过.
        # CfWatchdog.should_enable() 也会返回 False，看门狗不启动.
        os.environ.pop('BROWSER_USE_SCRAPLING_PYTHON', None)
        os.environ.pop('BROWSER_USE_STORAGE_STATE', None)
        os.environ.pop('BROWSER_USE_CF_URL', None)
        print('🚫 当前站点不需要反 Cloudflare，已关闭 CF 取证功能')

    # -----------------------------------------------------------------------
    # 第三步:配置 + 运行
    # -----------------------------------------------------------------------
    resume_first_round = configure_before_run(
        cache_dir,
        resume_choice=resume_choice,
        keyword_override=args.keyword,
        target_override=args.target,
        site_override=args.site or site_info.get('site_url'),
        allowed_hosts_override=args.allowed_hosts or (
            ','.join(site_info.get('allowed_hosts') or [])
            if site_info.get('allowed_hosts') else None
        ),
        site_label_override=site_info.get('label'),
        mode_override=args.mode or site_info.get('mode'),
        item_selector_override=args.item_selector if args.item_selector is not None else site_info.get('item_selector'),
        force_generic_override=args.force_generic if args.force_generic is not None else site_info.get('force_generic'),
        site_id_override=args.site_id or site_info.get('site_id'),
        site_defaults=site_info,
        interactive_site=(
            args.site is None
            and all(value is None for value in (
                args.keyword, args.target, args.allowed_hosts, args.mode,
                args.item_selector, args.force_generic,
            ))
        ),
    )
    summary = auto_run_until_target(
        cache_dir=cache_dir,
        site_id=site_key,
        resume_first_round=resume_first_round,
        max_rounds=args.max_rounds,
        max_no_progress_rounds=args.max_no_progress_rounds,
        sleep_seconds=args.sleep_seconds,
        cooldown_seconds=args.cooldown_seconds,
        cooldown_max_seconds=args.cooldown_max_seconds,
        max_reasonable_page=args.max_reasonable_page,
        fallback_page=args.fallback_page,
        round_timeout=args.round_timeout,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary['completed'] and summary.get('postprocess_ok', True) else 2


if __name__ == '__main__':
    raise SystemExit(main())
