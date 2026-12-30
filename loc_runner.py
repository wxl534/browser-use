"""Deterministic LOC downloader. No Agent, model client, or LLM credentials required."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'core'))
from core.direct_engine import StopDownload, check_boundary, download_batch, exit_status, finalize
from core.paths import cache_path, configure_logs, headless_default
from direct_common import prepare_cache, save_model, stream_process_log, rebase_archive_paths

load_dotenv(ROOT / '.env')
os.environ.setdefault('BROWSER_USE_LIGHTWEIGHT_DOWNLOADS', '1')
os.environ.setdefault('BROWSER_USE_DISABLE_SCREENSHOTS', '1')


class Options(BaseModel):
    """Validated command-line settings for a single LOC crawl."""
    keyword: str = Field(min_length=1)
    target: int | None = Field(default=10000, ge=1)
    cache_dir: Path = cache_path('loc', 'direct', ROOT / 'loc/loc_new/Images/ImagesCache')
    headless: bool = Field(default_factory=headless_default)
    page_size: int = Field(default=50, ge=1, le=100)
    retries: int = Field(default=3, ge=1, le=10)
    manual_wait: int = Field(default=180, ge=0, le=1800)
    solver_timeout: int = Field(default=150, ge=10, le=600)
    download_timeout: int = Field(default=300, ge=30, le=900)
    new_run: bool = False


class Checkpoint(BaseModel):
    """Resume the same keyword and page size without relying on model memory."""
    keyword: str
    page_size: int
    page: int = Field(default=1, ge=1)
    exhausted: bool = False
    failed_pages: list[int] = Field(default_factory=list)


class Summary(BaseModel):
    """Persist the actual outcome, including incomplete and postprocessing failures."""
    downloaded: int = 0
    target: int | None
    reason: str = 'running'
    error: str = ''
    postprocess_ok: bool | None = None
    failed_pages: list[int] = Field(default_factory=list)


def target_reached(count: int, target: int | None) -> bool:
    """Unlimited mode ends only on confirmed result exhaustion."""
    return target is not None and count >= target


def last_result_page(flags: dict) -> bool:
    """Require pagination or a displayed complete result range before declaring exhaustion."""
    if flags.get('next'):
        return False
    if flags.get('pagination'):
        return True
    text = str(flags.get('summary', '')).replace(',', '')
    match = re.search(r'(\d+)\s*[-–—]\s*(\d+)\s+of\s+(\d+)', text, re.I)
    if match and int(match[2]) >= int(match[3]):
        return True
    raise RuntimeError('未找到可靠的末页标记，不能确认结束；保留当前页')


def read_records(folder: Path) -> list[dict]:
    """Read records strictly and reject cross-site cache contamination."""
    path = folder / 'image_record.jsonl'
    records = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()] if path.exists() else []
    downloaded = [record for record in records if record.get('status') == 'downloaded']
    for record in downloaded:
        host = urlparse(record.get('page_url', '')).hostname or ''
        if host != 'loc.gov' and not host.endswith('.loc.gov'):
            raise ValueError('缓存包含非 LOC 记录，请使用独立缓存目录')
    return downloaded


async def clear_challenge(browser, options: Options) -> None:
    """Use the existing attached Scrapling solver; verify recovery, then allow manual completion."""
    import tools_registry as tr

    state = await tr._detect_human_verification(browser)
    if not state.get('url'):
        raise RuntimeError('无法读取当前页面，不能确认验证状态')
    if not state.get('is_challenge'):
        return
    interpreter = os.environ.get('BROWSER_USE_SCRAPLING_PYTHON', '').strip()
    if interpreter and browser.cdp_url:
        for attempt in range(options.retries):
            print(f'Cloudflare：调用现有 Scrapling solver，尝试 {attempt + 1}/{options.retries}', flush=True)
            process = await asyncio.create_subprocess_exec(
                interpreter, str(ROOT / 'scripts/solve_cf_attached.py'),
                '--cdp-url', str(browser.cdp_url), '--target-url', state['url'],
            )
            try:
                await asyncio.wait_for(process.wait(), options.solver_timeout)
            except asyncio.TimeoutError:
                print('Scrapling 超时，将终止本次处理并重新检测页面。', flush=True)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            state = await tr._detect_human_verification(browser)
            if state.get('url') and not state.get('is_challenge'):
                print('✅ 主程序复核：当前页面已无验证挑战，继续等待并处理 LOC 内容。', flush=True)
                return
    else:
        print('未配置 BROWSER_USE_SCRAPLING_PYTHON 或 CDP 不可用，无法自动处理验证。', flush=True)
    print(f'自动验证未通过，等待人工处理，最多 {options.manual_wait} 秒。', flush=True)
    deadline = asyncio.get_running_loop().time() + options.manual_wait
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(3)
        state = await tr._detect_human_verification(browser)
        if state.get('url') and not state.get('is_challenge'):
            return
    raise RuntimeError('Cloudflare 未放行，保留当前页断点')


async def crawl(options: Options) -> Summary:
    """Run fixed search/download/pagination steps using the existing batch pipeline."""
    from browser_use import Browser
    from browser_use.browser import ProxySettings
    import tools_registry as tr
    from cache_layout import cache_is_locked
    from adapters.loc import LOCAdapter
    from sites.loc import DownloadCurrentLocSearchPageImagesParams

    class VerifiedLOCAdapter(LOCAdapter):
        async def resolve_item_image_urls(self, browser_session, item):
            # The shared adapter navigates to the detail page before extracting.
            result = await super().resolve_item_image_urls(browser_session, item)
            state = await tr._detect_human_verification(browser_session)
            if state.get('is_challenge'):
                await clear_challenge(browser_session, options)
                result = await super().resolve_item_image_urls(browser_session, item)
                state = await tr._detect_human_verification(browser_session)
                if state.get('is_challenge'):
                    raise RuntimeError('详情页再次出现 Cloudflare，拒绝使用缩略图兜底结果')
            return result

    folder = options.cache_dir.expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    if cache_is_locked(folder):
        raise RuntimeError('缓存正在被其他进程使用，请先停止该任务')
    records = read_records(folder)
    checkpoint_file = folder / 'loc_direct_checkpoint.json'
    if checkpoint_file.exists():
        checkpoint = Checkpoint.model_validate_json(checkpoint_file.read_text(encoding='utf-8'))
        if checkpoint.keyword != options.keyword or checkpoint.page_size != options.page_size:
            raise ValueError('关键词或页大小与断点不同，请指定新的 --cache-dir')
    else:
        checkpoint = Checkpoint(keyword=options.keyword, page_size=options.page_size)
        legacy = folder / 'loc_progress.json'
        if records and not legacy.exists():
            raise ValueError('已有图片但缺少 LOC 进度，无法确认关键词，请指定新的 --cache-dir')
        if legacy.exists():
            progress = json.loads(legacy.read_text(encoding='utf-8'))
            if progress.get('keyword') != options.keyword or int(progress.get('limit', 50)) != options.page_size:
                raise ValueError('现有 LOC 进度与关键词或页大小不一致')
            checkpoint.page = max(1, int(progress.get('next_page') or 1))
    lock = folder / 'run.lock'
    if lock.exists():
        lock.unlink()  # stale PID was checked above
    with lock.open('x', encoding='utf-8') as stream:
        json.dump({'pid': os.getpid(), 'keyword': options.keyword}, stream)
    summary = Summary(target=options.target, downloaded=len(records))
    retry_pages = sorted(set(checkpoint.failed_pages)) if checkpoint.exhausted else []
    if retry_pages:
        checkpoint.page = retry_pages[0]
        checkpoint.exhausted = False
    browser = None
    browser_started = False
    try:
        save_model(checkpoint_file, checkpoint)
        check_boundary(folder)
        tr.configure_runtime_paths(run_dir=folder, image_dir=folder, data_dir=folder)
        # Permit challenge handling within the shared per-item timeout.
        os.environ['BROWSER_USE_ITEM_RESOLVE_TIMEOUT_SECONDS'] = str(options.retries * options.solver_timeout + options.manual_wait + 60)
        settings = dict(headless=options.headless, enable_default_extensions=False, downloads_path=str(folder),
                        user_data_dir=os.environ.get('BROWSER_USE_CHROME_USER_DATA_DIR') or str(folder / 'browser_profile'),
                        profile_directory=os.environ.get('BROWSER_USE_CHROME_PROFILE_DIRECTORY', 'Default'))
        executable = os.environ.get('BROWSER_USE_CHROME_EXECUTABLE', '').strip()
        if executable:
            settings['executable_path'] = executable
        proxy = os.environ.get('BROWSER_USE_PROXY_SERVER', '').strip()
        if proxy:
            settings['proxy'] = ProxySettings(server=proxy,
                username=os.environ.get('BROWSER_USE_PROXY_USERNAME') or None,
                password=os.environ.get('BROWSER_USE_PROXY_PASSWORD') or None)
        browser = Browser(**settings)
        adapter = VerifiedLOCAdapter()
        if not target_reached(summary.downloaded, options.target) and not checkpoint.exhausted:
            await asyncio.wait_for(browser.start(), 90)
            browser_started = True
        while not target_reached(summary.downloaded, options.target) and not checkpoint.exhausted:
            check_boundary(folder)
            for attempt in range(options.retries):
                try:
                    url = adapter.build_search_url(options.keyword, checkpoint.page, options.page_size)
                    await tr._navigate_to_image_url(browser, url)
                    await asyncio.sleep(3)
                    await clear_challenge(browser, options)
                    page = await wait_for_search_results(adapter, browser, options)
                    # Fail closed on missing DOM; do not confuse a challenge/error page with exhausted results.
                    if not page.items:
                        raise RuntimeError('搜索页未提取到藏品，不能确认结果耗尽；保留断点')
                    cdp = await browser.get_or_create_cdp_session()
                    navigation = await cdp.cdp_client.send.Runtime.evaluate(params={
                        'expression': "JSON.stringify({pagination:!!document.querySelector('nav.pagination-links'),next:!!document.querySelector('nav.pagination-links a.next[href]'),summary:document.querySelector('#pagination-summary')?.textContent || ''})",
                        'returnByValue': True,
                    }, session_id=cdp.session_id)
                    flags = json.loads(navigation['result']['value'])
                    # Retry the whole current page; URL/hash dedup skips successful images.
                    # The shared queue otherwise advances its index even after item failures.
                    reset_current_page(folder, checkpoint.page)
                    await download_batch(adapter, browser, options, summary, site='loc', start=0,
                                         size=options.page_size, model=DownloadCurrentLocSearchPageImagesParams)
                    summary.downloaded = len(read_records(folder))
                    if target_reached(summary.downloaded, options.target):
                        # The batch may stop mid-page. Keep this page for a later larger target.
                        save_model(checkpoint_file, checkpoint)
                        break
                    progress = json.loads((folder / 'loc_progress.json').read_text(encoding='utf-8'))
                    error_count = progress.get('last_error_count', 0)
                    if error_count:
                        for message in progress.get('last_errors', []):
                            print(f'  下载失败详情：{message}', flush=True)
                        failure_file = folder / 'loc_failed_pages.json'
                        failures = json.loads(failure_file.read_text(encoding='utf-8')) if failure_file.exists() else {}
                        failures[str(checkpoint.page)] = {
                            'error_count': error_count, 'errors': progress.get('last_errors', []),
                            'updated_at': datetime.now().astimezone().isoformat(),
                        }
                        failure_file.write_text(json.dumps(failures, ensure_ascii=False, indent=2), encoding='utf-8')
                        if checkpoint.page not in checkpoint.failed_pages:
                            checkpoint.failed_pages.append(checkpoint.page)
                        save_model(checkpoint_file, checkpoint)
                        if attempt + 1 < options.retries:
                            raise RuntimeError(f'本页有 {error_count} 项失败，重试当前页')
                        print(f'第 {checkpoint.page} 页仍有失败，已保存补试清单，继续处理其他页。', flush=True)
                    else:
                        checkpoint.failed_pages = [value for value in checkpoint.failed_pages if value != checkpoint.page]
                        failure_file = folder / 'loc_failed_pages.json'
                        if failure_file.exists():
                            failures = json.loads(failure_file.read_text(encoding='utf-8'))
                            failures.pop(str(checkpoint.page), None)
                            failure_file.write_text(json.dumps(failures, ensure_ascii=False, indent=2), encoding='utf-8')
                    if retry_pages:
                        remaining = [value for value in retry_pages if value > checkpoint.page]
                        checkpoint.exhausted = not remaining
                        if remaining:
                            checkpoint.page = remaining[0]
                    else:
                        checkpoint.exhausted = last_result_page(flags)
                        if not checkpoint.exhausted:
                            checkpoint.page += 1
                    save_model(checkpoint_file, checkpoint)
                    print(f'LOC：{summary.downloaded}/{options.target or "全部搜索结果"}，下一页 {checkpoint.page}，结果耗尽={checkpoint.exhausted}', flush=True)
                    break
                except StopDownload:
                    raise
                except Exception as exc:
                    print(f'第 {checkpoint.page} 页失败（{attempt + 1}/{options.retries}）：{exc}', flush=True)
                    if attempt + 1 == options.retries:
                        raise
                    await asyncio.wait_for(browser.kill(), 20)
                    # kill() clears the event bus and handlers; a killed session is not restartable here.
                    browser = Browser(**settings)
                    await asyncio.wait_for(browser.start(), 90)
                    await browser.get_or_create_cdp_session()
                    await asyncio.sleep(5)
        summary.reason = 'target_reached' if target_reached(summary.downloaded, options.target) else 'results_exhausted'
        if summary.reason == 'results_exhausted' and checkpoint.failed_pages:
            summary.reason = 'results_exhausted_with_errors'
    except StopDownload as exc:
        summary.reason = exc.reason
        summary.error = str(exc)
    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, asyncio.CancelledError):
            print('下载已停止；已完成的图片已提交记录，正在收尾。', flush=True)
        else:
            traceback.print_exc()
        summary.reason = 'interrupted' if isinstance(exc, asyncio.CancelledError) else 'failed'
        summary.error = str(exc)
    finally:
        try:
            if browser is not None:
                await asyncio.wait_for(browser.kill(), 20)
        except Exception:
            pass
        try:
            summary.downloaded = len(read_records(folder))
            if summary.downloaded and summary.reason not in ('paused', 'low_disk') and (browser_started or summary.reason in {'target_reached', 'results_exhausted'}):
                summary.postprocess_ok = await finalize(folder, 'loc', options.keyword, lambda: read_records(folder))
        except StopDownload as exc:
            summary.reason = exc.reason
            summary.error = str(exc)
        except (Exception, asyncio.CancelledError) as exc:
            summary.postprocess_ok = False
            summary.error += f'; 收尾失败: {exc}'
            traceback.print_exc()
        finally:
            summary.failed_pages = sorted(set(checkpoint.failed_pages))
            save_model(folder / 'loc_direct_summary.json', summary)
            lock.unlink(missing_ok=True)
    return summary


async def wait_for_search_results(adapter, browser, options: Options, timeout: float = 60):
    """Wait through post-challenge redirects until actual LOC items are available."""
    deadline = asyncio.get_running_loop().time() + timeout
    last_error = '搜索结果尚未加载'
    recovered = False
    diagnostic = {}
    recover_at = asyncio.get_running_loop().time() + timeout / 2
    while asyncio.get_running_loop().time() < deadline:
        try:
            page = await adapter.extract_items(browser, max_items=options.page_size, start_index=0)
            if page.items:
                return page
            diagnostic = {
                'url': getattr(page, 'page_url', ''),
                **getattr(page, 'debug', {}),
                'item_links': getattr(page, 'collection_link_count', 0),
            }
            last_error = json.dumps(diagnostic, ensure_ascii=False)
        except Exception as exc:
            last_error = str(exc)
            if 'Root CDP client not initialized' in last_error:
                raise
        if not recovered and asyncio.get_running_loop().time() >= recover_at:
            # A challenge can appear after the initial navigation check.
            import tools_registry as tr
            recovered = True
            print(f'搜索页暂未提取到藏品，检查验证状态并重新加载一次：{last_error}', flush=True)
            await clear_challenge(browser, options)
            url = diagnostic.get('url', '')
            if adapter.is_results_url(url):
                await tr._navigate_to_image_url(browser, url)
                await asyncio.sleep(3)
                await clear_challenge(browser, options)
            deadline = asyncio.get_running_loop().time() + timeout
        await asyncio.sleep(2)
    options.cache_dir.mkdir(parents=True, exist_ok=True)
    (options.cache_dir / 'loc_search_failure.json').write_text(
        json.dumps({'time': datetime.now().astimezone().isoformat(), 'error': last_error,
                    'page': diagnostic}, ensure_ascii=False, indent=2), encoding='utf-8')
    raise RuntimeError(f'等待 LOC 搜索结果超时，保留当前页：{last_error}')


def reset_current_page(folder: Path, page: int) -> None:
    """Keep successful records but recheck failed page items on every retry."""
    from idp_page_progress import load_page_progress, write_page_progress

    progress = load_page_progress(folder, site_id='loc')
    for entry in progress.get('pages', []):
        if int(entry.get('page', 0)) == page:
            entry.update(status='pending', next_index=0)
    if progress:
        write_page_progress(folder, progress, site_id='loc')


def parse_options() -> Options:
    """Parse mutually exclusive bounded and unlimited download modes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--keyword', required=True)
    parser.add_argument('--new-run', action='store_true', help='归档现有缓存，从第 1 页重新运行（同关键词也归档）')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--target', type=int, default=10000)
    mode.add_argument('--all', dest='target', action='store_const', const=None,
                      help='下载所有搜索结果的首选图片，直到确认最后一页')
    parser.add_argument('--cache-dir', type=Path, default=Options.model_fields['cache_dir'].default)
    parser.add_argument('--headless', action=argparse.BooleanOptionalAction, default=headless_default())
    parser.add_argument('--page-size', type=int, default=50)
    parser.add_argument('--retries', type=int, default=3)
    parser.add_argument('--manual-wait', type=int, default=180)
    parser.add_argument('--solver-timeout', type=int, default=150)
    parser.add_argument('--download-timeout', type=int, default=300)
    return Options(**vars(parser.parse_args()))


def main() -> int:
    """Read LOC settings and launch deterministic downloading without a model."""
    options = parse_options()
    configure_logs()
    prepare_cache(options)
    try:
        summary = asyncio.run(crawl(options))
    except KeyboardInterrupt:
        return 130
    print(summary.model_dump_json(indent=2))
    return exit_status(summary)


def logged_main() -> int:
    """Run the actual crawler in an unbuffered child so subprocess output is captured too."""
    if os.environ.get('LOC_DIRECT_LOG_CHILD') == '1' or '--help' in sys.argv or '-h' in sys.argv:
        return main()
    options = parse_options()
    archived = prepare_cache(options)  # Windows cannot move a directory with an open log handle.
    log_file = options.cache_dir.expanduser().resolve() / 'loc_direct.log'
    if archived:
        log_file.write_text(f'旧缓存已归档：{archived}\n新关键词：{options.keyword}\n', encoding='utf-8')
    env = {**os.environ, 'LOC_DIRECT_LOG_CHILD': '1', 'PYTHONIOENCODING': 'utf-8', 'PYTHONUNBUFFERED': '1'}
    return stream_process_log([sys.executable, '-u', str(Path(__file__).resolve()), *sys.argv[1:]], log_file, env=env)


if __name__ == '__main__':
    raise SystemExit(logged_main())
