"""Execution shared by all Direct sites. Site pagination stays with each strategy."""

import asyncio
import os
import shutil
import sys
from pathlib import Path

from core.paths import PROJECT

PAUSED = 75
LOW_DISK = 76


class StopDownload(Exception):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


def check_space(folder: Path):
    minimum = int(os.getenv('IMAGE_MIN_FREE_MB', '1024'))
    if minimum < 0:
        raise ValueError('IMAGE_MIN_FREE_MB must be non-negative')
    if minimum:
        free = shutil.disk_usage(folder).free // (1024 * 1024)
        if free < minimum:
            raise StopDownload('low_disk', f'{folder} 仅余 {free} MiB，低于 {minimum} MiB，保留断点')


def check_boundary(folder):
    if job := os.getenv('IMAGE_QUEUE_JOB'):
        from core.jobs import pause_requested

        if pause_requested(int(job)):
            raise StopDownload('paused', '任务已暂停，保留断点')
    check_space(folder)


async def download_batch(adapter, browser, options, summary, *, site, start, size, model):
    import tools_registry as tr

    check_boundary(options.cache_dir)
    params = model(
        target_count=options.target or summary.downloaded + options.page_size + 1,
        max_items=size,
        start_index=start,
        file_prefix=site,
        title_prefix=options.keyword,
        timeout_seconds=options.download_timeout,
    )
    response = await tr.run_search_page_batch(adapter, params=params, browser_session=browser)
    check_space(options.cache_dir)
    if response.error:
        raise RuntimeError(response.error)


async def finalize(folder, site, keyword, records):
    import tools_registry as tr

    check_space(folder)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(PROJECT / 'scripts/prefix_images_and_import.py'),
        '--folder',
        str(folder),
        '--site',
        site,
        '--keyword',
        keyword,
        '--remove-sequence',
    )
    if await process.wait():
        return False
    tr._rewrite_image_info_file(folder, records(), 'temple_photo_info.md')
    return True


def exit_status(summary):
    if summary.reason == 'paused':
        return PAUSED
    if summary.reason == 'low_disk':
        return LOW_DISK
    if summary.reason == 'interrupted':
        return 130
    completed = summary.reason in ('target_reached', 'results_exhausted') and (
        summary.target is None or summary.downloaded >= summary.target
    )
    return 0 if completed and summary.postprocess_ok is not False else 2
