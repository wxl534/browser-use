"""Completed downloads commit immediately and survive normal cancellation."""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'core'))
from batch_download import fetch_and_commit_each
from scripts.prefix_images_and_import import image_files as rename_images
from scripts.import_records_to_sqlite import image_files as import_images


@pytest.mark.asyncio
async def test_fast_download_commits_before_slow_download_finishes():
    slow = asyncio.Event()
    committed = asyncio.Event()
    saved = []
    async def fetch(index, candidate):
        if candidate == 'slow':
            await slow.wait()
        return candidate
    async def commit(result):
        saved.append(result)
        committed.set()
    task = asyncio.create_task(fetch_and_commit_each(['slow', 'fast'], fetch, commit))
    await asyncio.wait_for(committed.wait(), 1)
    assert saved == ['fast'] and not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert saved == ['fast']


@pytest.mark.asyncio
async def test_cancellation_drains_commit_already_started():
    started = asyncio.Event()
    release = asyncio.Event()
    saved = []
    async def fetch(index, candidate):
        return candidate
    async def commit(result):
        started.set()
        await release.wait()
        saved.append(result)
    task = asyncio.create_task(fetch_and_commit_each(['complete'], fetch, commit))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert saved == ['complete']


@pytest.mark.parametrize('scan', [rename_images, import_images])
def test_postprocessing_excludes_current_and_legacy_pending(tmp_path, scan):
    for name in ['loc_pending_0001.tif', 'temple_pending_0002.jpg',
                 'loc_monastery_temple_pending_0019.tif', 'loc_pending_0003.tif.part',
                 'monastery_985_valid.tif']:
        (tmp_path / name).write_bytes(b'test')
    assert [path.name for path in scan(tmp_path)] == ['monastery_985_valid.tif']
