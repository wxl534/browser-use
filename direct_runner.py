"""Run registered image adapters without an Agent or LLM."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import subprocess
import sys
import traceback
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'core'))
load_dotenv(ROOT / '.env')
os.environ.setdefault('BROWSER_USE_LIGHTWEIGHT_DOWNLOADS', '1')
os.environ.setdefault('BROWSER_USE_DISABLE_SCREENSHOTS', '1')

from core.direct_engine import StopDownload, check_boundary, download_batch, exit_status, finalize
from core.paths import cache_path, configure_logs, headless_default
from adapters import CADAIAdapter, HuntingtonAdapter, IDPAdapter, KyohakuAdapter
from cache_layout import cache_is_locked
from direct_common import prepare_cache, save_model, stream_process_log
from idp_page_progress import load_page_progress, write_page_progress

# Each entry uses the adapter's registered batch parameter model and URL contract.
SITES = {
    'huntington': (HuntingtonAdapter, 25, 'Huntington', True),
    'idp': (IDPAdapter, 50, 'idp', False),
    'kyohaku': (KyohakuAdapter, 50, 'kyohaku.go', False),
    'cadai': (CADAIAdapter, 30, 'CADAI', False),
}


class Cursor(BaseModel):
    keyword: str
    page_size: int
    page: int = Field(default=1, ge=1)
    index: int = Field(default=0, ge=0)
    exhausted: bool = False
    previous_first: str = ''


class Summary(BaseModel):
    downloaded: int = 0
    target: int | None
    reason: str = 'running'
    error: str = ''
    postprocess_ok: bool | None = None


def parse_options(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site', choices=[*SITES, 'loc'])
    parser.add_argument('--list-sites', action='store_true')
    parser.add_argument('--keyword', type=lambda x: ' '.join(x.split()))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--target', type=int, help='目标图片总数，含已下载，默认 10')
    mode.add_argument('--all', action='store_true', help='仅支持能够确认末页的站点')
    parser.add_argument('--cache-dir', type=Path)
    parser.add_argument('--new-run', action='store_true', help='归档同关键词旧缓存并重新开始')
    parser.add_argument('--batch-size', type=int, help='每批藏品上限，默认 4，LOC 按页处理')
    parser.add_argument('--concurrency', type=int, choices=range(1, 33))
    parser.add_argument('--download-timeout', type=int, default=300)
    parser.add_argument('--retries', type=int, default=3, help='每批最大尝试次数')
    parser.add_argument('--headless', action=argparse.BooleanOptionalAction, default=headless_default())
    parser.add_argument('--no-import', action='store_true', help='跳过重命名及 SQLite 入库')
    args = parser.parse_args(argv)
    if args.list_sites:
        print('loc (50, --all)')
        for site, (_, size, _, complete) in SITES.items():
            print(f'{site} ({size}{", --all" if complete else ""})')
        parser.exit()
    if not args.site or not args.keyword:
        parser.error('请指定 --site 和非空 --keyword')
    if not args.all and args.target is None:
        args.target = 10
    if args.target is not None and args.target < 1:
        parser.error('--target 必须大于 0')
    if not 1 <= args.retries <= 10 or not 30 <= args.download_timeout <= 900:
        parser.error('--retries 范围 1 到 10，--download-timeout 范围 30 到 900')
    if args.site == 'loc':
        if args.no_import or args.batch_size is not None:
            parser.error('LOC 专用流程不支持 --no-import 和 --batch-size')
        return args
    factory, args.page_size, directory, supports_all = SITES[args.site]
    if not factory or (args.all and not supports_all):
        parser.error('适配器不可用或没有可靠末页标记，请检查站点并指定 --target')
    if args.batch_size is None:
        args.batch_size = 4
    if not 1 <= args.batch_size <= args.page_size:
        parser.error(f'--batch-size 必须在 1 到 {args.page_size} 之间')
    args.cache_dir = (args.cache_dir or cache_path(args.site, 'direct', ROOT / directory / 'Images/DirectCache')).expanduser().absolute()
    return args


def records(folder, adapter):
    path = folder / 'image_record.jsonl'
    rows = []
    if path.exists():
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.get('status') != 'downloaded':
                    continue
                host = urlparse(row.get('page_url', '')).hostname or ''
                if not any(host == s or host.endswith('.' + s) for s in adapter.default_host_suffixes()):
                    raise ValueError('缓存包含其他站点的记录，请使用独立 --cache-dir')
                rows.append(row)
    return rows


def checkpoint_path(args):
    return args.cache_dir / f'{args.site}_direct_checkpoint.json'


def prepare(args, adapter):
    folder = args.cache_dir
    checkpoint = checkpoint_path(args)
    legacy = folder / adapter.progress_file_name
    if folder.exists() and any(folder.iterdir()):
        if not checkpoint.exists() and not legacy.exists():
            raise ValueError('非空目录缺少本站断点，请使用独立 --cache-dir')
        records(folder, adapter)
        for path in folder.glob('*_direct_checkpoint.json'):
            if path != checkpoint:
                raise ValueError('缓存已属于其他站点')
        if not checkpoint.exists():
            data = json.loads(legacy.read_text(encoding='utf-8'))
            if not data.get('keyword') or data.get('limit') != args.page_size:
                raise ValueError('旧进度缺少关键词或每页条数不一致')
    prepare_cache(args, args.site)
    if checkpoint.exists():
        cursor = Cursor.model_validate_json(checkpoint.read_text(encoding='utf-8'))
    else:
        data = json.loads(legacy.read_text(encoding='utf-8')) if legacy.exists() else {}
        cursor = Cursor(keyword=args.keyword, page_size=args.page_size,
                        page=data.get('next_page', 1), index=data.get('next_index', 0),
                        exhausted=data.get('results_exhausted', False))
        save_model(checkpoint, cursor)
    if cursor.keyword != args.keyword or cursor.page_size != args.page_size:
        raise ValueError('断点与当前搜索不匹配')
    return cursor


def sync_page(args, cursor):
    # The shared queue can mark a partial, duplicate-only batch as a finished page.
    # Restore the direct cursor before retrying or continuing that page.
    state = load_page_progress(args.cache_dir, site_id=args.site)
    for entry in state.get('pages', []):
        if entry['page'] == cursor.page:
            entry.update(status='in_progress', next_index=cursor.index)
            state['active'] = {'page': cursor.page, 'next_index': cursor.index}
            write_page_progress(args.cache_dir, state, site_id=args.site)
            return


def advance(cursor, result, processed, first):
    if not 0 < processed <= result.total_found - cursor.index:
        raise RuntimeError('批量工具返回的处理数量异常，保留断点')
    cursor.index += processed
    if cursor.index == result.total_found:
        cursor.previous_first = first
        cursor.exhausted = bool(result.debug.get('last_page'))
        cursor.page += 1
        cursor.index = 0


async def batch(args, adapter, browser, cursor, summary, reload):
    import tools_registry as tr

    wanted = (args.keyword, cursor.page, args.page_size)
    url = adapter.build_search_url(*wanted)
    current = await tr._current_browser_url(browser)
    if reload or not adapter.is_results_url(current) or adapter.parse_search_url(current) != wanted:
        await tr._navigate_to_image_url(browser, url)
    for _ in range(30):
        current = await tr._current_browser_url(browser)
        if adapter.is_results_url(current) and adapter.parse_search_url(current) == wanted:
            result = await adapter.extract_items(browser, max_items=args.page_size, start_index=0)
            if result.items or result.debug.get('last_page'):
                break
        await asyncio.sleep(1)
    else:
        raise RuntimeError('未能确认搜索结果，请检查浏览器页面。若需验证，请手动完成后续跑')
    if not result.items:
        cursor.exhausted = True
        return
    first = result.items[0].get('url') or result.items[0].get('id')
    if first and first == cursor.previous_first:
        raise RuntimeError('连续两页首条藏品相同，停止以防重复下载')
    if cursor.index >= result.total_found:
        raise RuntimeError('断点超出当前页范围，请核对搜索结果')
    sync_page(args, cursor)
    model = tr.tools.registry.registry.actions[adapter.batch_tool_name()].param_model
    await download_batch(adapter, browser, args, summary, site=args.site,
                         start=cursor.index, size=args.batch_size, model=model)
    progress = json.loads((args.cache_dir / adapter.progress_file_name).read_text(encoding='utf-8'))
    summary.downloaded = progress['downloaded_records']
    if progress.get('last_error_count'):
        raise RuntimeError(str(progress['last_errors'][:3]))
    # A target may cut a multi-image item in half. Replay that batch on a larger target.
    if progress.get('last_batch_truncated'):
        if not progress['last_downloaded_count']:
            raise RuntimeError('多图批次达到容量上限但未新增记录，保留当前断点')
        return
    advance(cursor, result, progress['last_processed_items'], first or '')


async def crawl(args, adapter, cursor):
    from browser_use import Browser
    import tools_registry as tr

    folder = args.cache_dir
    summary = Summary(target=args.target, downloaded=len(records(folder, adapter)))
    tr.configure_runtime_paths(run_dir=folder, image_dir=folder, data_dir=folder)
    browser = None
    reload = True
    try:
        check_boundary(folder)
        while not cursor.exhausted and (args.all or summary.downloaded < args.target):
            if browser is None:
                settings = dict(headless=args.headless, enable_default_extensions=False,
                                downloads_path=str(folder), user_data_dir=str(folder / 'browser_profile'))
                if os.getenv('BROWSER_USE_CHROME_EXECUTABLE'):
                    settings['executable_path'] = os.environ['BROWSER_USE_CHROME_EXECUTABLE']
                browser = Browser(**settings)
                await asyncio.wait_for(browser.start(), 90)
            check_boundary(folder)
            for attempt in range(args.retries):
                try:
                    print(f'{args.site} page={cursor.page} index={cursor.index} 已下载 {summary.downloaded}')
                    await batch(args, adapter, browser, cursor, summary, reload)
                    save_model(checkpoint_path(args), cursor)
                    reload = cursor.index == 0
                    break
                except StopDownload:
                    raise
                except Exception as exc:
                    if attempt + 1 >= args.retries:
                        raise
                    print(f'本批失败，保留断点重试 {attempt + 1}/{args.retries}，{exc}')
                    reload = True
                    await asyncio.sleep(3)
        summary.reason = 'results_exhausted' if cursor.exhausted else 'target_reached'
    except StopDownload as exc:
        summary.reason = exc.reason
        summary.error = str(exc)
    except (Exception, asyncio.CancelledError) as exc:
        summary.reason = 'interrupted' if isinstance(exc, asyncio.CancelledError) else 'failed'
        summary.error = str(exc)
        traceback.print_exc()
    finally:
        if browser:
            try:
                await asyncio.wait_for(browser.kill(), 20)
            except Exception as exc:
                print(f'关闭浏览器时出错 {exc}')
        summary.downloaded = len(records(folder, adapter))
        if summary.downloaded and not args.no_import and summary.reason not in ('paused', 'low_disk'):
            try:
                summary.postprocess_ok = await finalize(folder, args.site, args.keyword, lambda: records(folder, adapter))
            except StopDownload as exc:
                summary.reason = exc.reason
                summary.error = str(exc)
            except Exception as exc:
                summary.postprocess_ok = False
                summary.error += str(exc)
        save_model(folder / f'{args.site}_direct_summary.json', summary)
        print(summary.model_dump_json(indent=2))
    return exit_status(summary)


def main():
    args = parse_options()
    configure_logs()
    if args.concurrency:
        os.environ['BROWSER_USE_IMAGE_DOWNLOAD_CONCURRENCY'] = str(args.concurrency)
    if args.site == 'loc':
        command = [sys.executable, str(ROOT / 'loc_runner.py'), '--keyword', args.keyword,
                   '--retries', str(args.retries), '--download-timeout', str(args.download_timeout)]
        command.extend(['--all'] if args.all else ['--target', str(args.target)])
        command.append('--headless' if args.headless else '--no-headless')
        if args.new_run:
            command.append('--new-run')
        if args.cache_dir:
            command.extend(['--cache-dir', str(args.cache_dir)])
        return subprocess.call(command)
    adapter = SITES[args.site][0]()
    token = os.environ.pop('DIRECT_RUNNER_CHILD', '')
    if token:
        owner = json.loads((args.cache_dir / 'run.lock').read_text(encoding='utf-8'))
        if owner.get('token') != token or owner['keyword'] != args.keyword:
            raise RuntimeError('缓存锁与启动进程不匹配')
        cursor = Cursor.model_validate_json(checkpoint_path(args).read_text(encoding='utf-8'))
        return asyncio.run(crawl(args, adapter, cursor))
    prepare(args, adapter)
    lock = args.cache_dir / 'run.lock'
    if lock.exists():
        if cache_is_locked(args.cache_dir) or not lock.stat().st_size:
            raise RuntimeError('缓存正在使用')
        lock.unlink()
    token = secrets.token_hex(16)
    with lock.open('x', encoding='utf-8') as stream:
        json.dump({'pid': os.getpid(), 'keyword': args.keyword, 'token': token}, stream)
    try:
        env = {**os.environ, 'DIRECT_RUNNER_CHILD': token, 'PYTHONIOENCODING': 'utf-8'}
        return stream_process_log([sys.executable, '-u', str(Path(__file__).resolve()), *sys.argv[1:]],
                                  args.cache_dir / f'{args.site}_direct.log', env=env, label=args.site)
    finally:
        lock.unlink(missing_ok=True)


if __name__ == '__main__':
    raise SystemExit(main())
