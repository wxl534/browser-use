"""Offline checks for server operations. Use only temporary collections."""

import json
import sqlite3
from contextlib import closing

import pytest
from PIL import Image

from core import jobs
from core.direct_engine import LOW_DISK, PAUSED, StopDownload, check_boundary
from database import catalog as cat
from database.incremental import update


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, 'RUNTIME', tmp_path / 'runtime')
    monkeypatch.setattr(jobs, 'data_path', lambda: tmp_path / 'data')
    return jobs.Job(site='loc', keyword='花 寺', target=3)


def test_queue_fifo_pause_resume(queue, monkeypatch):
    first, second = jobs.enqueue(queue), jobs.enqueue(queue)
    jobs.control(first, 'pause')
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return 0

    monkeypatch.setattr(jobs.subprocess, 'call', run)
    monkeypatch.setenv('IMAGE_MIN_FREE_MB', '0')
    assert jobs.work(True) == 0
    assert f'job-{second}-' in calls[0][-2]
    jobs.control(first, 'resume')
    assert jobs.work(True) == 0
    assert calls[0][-2] != calls[1][-2]
    with pytest.raises(ValueError):
        jobs.control(first, 'resume')


def test_recover_running_and_pausing(queue, monkeypatch, tmp_path):
    first, second = jobs.enqueue(queue), jobs.enqueue(queue)
    assert jobs.claim()['id'] == first
    jobs.control(first, 'pause')
    assert jobs.claim()['id'] == second
    monkeypatch.setenv('IMAGE_MIN_FREE_MB', '999999999999')
    assert jobs.work(True) == LOW_DISK
    with jobs.connection() as db:
        assert [row[0] for row in db.execute('SELECT status FROM jobs ORDER BY id')] == ['paused', 'low_disk']
    jobs.control(second, 'resume')

    def run(row):
        jobs.control(row['id'], 'pause')
        monkeypatch.setenv('IMAGE_QUEUE_JOB', str(second))
        with pytest.raises(StopDownload, match='暂停'):
            check_boundary(tmp_path)
        return PAUSED

    monkeypatch.setattr(jobs, 'execute', run)
    assert jobs.work(True) == PAUSED


def test_shutdown_requeues_job(queue, monkeypatch):
    jobs.enqueue(queue)

    def run(row):
        jobs.request_shutdown()
        assert jobs.pause_requested(row['id'])
        return PAUSED

    monkeypatch.setattr(jobs, 'execute', run)
    assert jobs.work(True) == PAUSED
    with jobs.connection() as db:
        assert db.execute('SELECT status FROM jobs').fetchone()[0] == 'queued'


def test_loc_embedded_runtime(monkeypatch, tmp_path):
    from loc.loc_new import runner
    from loc.loc_new.scripts import run_loc_scraper as loc
    import tools_registry

    from loc.loc_new.tool_actions.navigate_loc_search_page import navigate_loc_search_page
    from loc.loc_new.tool_actions.download_current_loc_search_page_images import (
        download_current_loc_search_page_images,
    )

    assert navigate_loc_search_page is tools_registry.navigate_loc_search_page
    assert download_current_loc_search_page_images is tools_registry.download_current_loc_search_page_images
    assert runner._root_runtime()[0] is tools_registry.run_search_page_batch
    assert 'loc.gov' in runner.build_loc_search_url('art')
    monkeypatch.setattr(loc, 'TASK_FILE', tmp_path / 'task.md')
    cfg = loc.render_task('temple', 12)
    assert 'download_current_loc_search_page_images' in loc.TASK_FILE.read_text(encoding='utf8')

    def capture(cmd, **kwargs):
        assert cmd[cmd.index('--site') + 1] == 'https://www.loc.gov/photos/'
        assert cmd[cmd.index('--target') + 1] == '12'
        return 2

    monkeypatch.setattr(loc.subprocess, 'call', capture)
    assert loc.run_scraper(cfg) == 2


def collection(path):
    path.mkdir()
    Image.new('RGB', (16, 16)).save(path / 'one.jpg')
    row = dict(file_name='one.jpg', status='downloaded', page_url='https://www.loc.gov/item/42/')
    (path / cat.RECORD).write_text(json.dumps(row), encoding='utf8')
    cat.build(next(cat.scan(path)))
    return path / cat.CATALOG


def test_incremental_reassign_and_rollback(tmp_path):
    a = collection(tmp_path / 'a')
    b = collection(tmp_path / 'b')

    def sync():
        return update(tmp_path, list(cat.scan(tmp_path)))

    sync()
    assert sync() == 0
    a.parent.rename(tmp_path / 'z')
    assert sync() == 2

    def check():
        with closing(sqlite3.connect(tmp_path / cat.MASTER)) as db:
            assert db.execute('SELECT file_path FROM images').fetchall() == [('b/one.jpg',)]
            assert db.execute('SELECT count(*) FROM image_sources').fetchone()[0] == 2
            assert not db.execute('PRAGMA foreign_key_check').fetchall()

    check()
    with closing(sqlite3.connect(b)) as db, db:
        db.execute("UPDATE images SET sha256='invalid'")
    with pytest.raises(ValueError):
        sync()
    check()


def test_mixed_removed(tmp_path):
    collection(tmp_path / 'a')
    collection(tmp_path / 'b')
    cat.merge(tmp_path, list(cat.scan(tmp_path)))
    (tmp_path / 'a' / cat.RECORD).write_text(
        json.dumps(
            dict(file_name='one.jpg', status='downloaded', page_url='https://idp.bl.uk/collection/42/')
        )
    )
    assert update(tmp_path, list(cat.scan(tmp_path))) == 1
    with closing(sqlite3.connect(tmp_path / cat.MASTER)) as db:
        assert db.execute('SELECT file_path FROM images').fetchone()[0] == 'b/one.jpg'


def test_site_tools_do_not_mutate_other_runs():
    import worker

    registry = worker.tools.registry.registry
    original = set(registry.actions)
    for site, other in [('idp', 'loc'), ('loc', 'kyohaku')]:
        scoped = worker.site_tools(worker.tools, site).registry.registry.actions
        assert f'navigate_{site}_search_page' in scoped
        assert f'download_current_{site}_search_page_images' in scoped
        assert f'navigate_{other}_search_page' not in scoped
        assert f'download_current_{other}_search_page_images' not in scoped
        assert 'finish_download_task' in scoped
    assert set(registry.actions) == original
