"""No-model LOC entry: checkpoint integrity and challenge recovery."""
import json
from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest

from loc_runner import Options, Checkpoint, read_records, save_model, reset_current_page, clear_challenge


def test_checkpoint_roundtrip(tmp_path):
    state = Checkpoint(keyword='monastery', page_size=50, page=18)
    path = tmp_path / 'state.json'
    save_model(path, state)
    assert Checkpoint.model_validate_json(path.read_text()) == state


def test_foreign_cache_rejected(tmp_path):
    (tmp_path / 'image_record.jsonl').write_text(json.dumps({
        'status': 'downloaded', 'page_url': 'https://idp.bl.uk/collection/1',
    }))
    with pytest.raises(ValueError, match='非 LOC'):
        read_records(tmp_path)


def test_retry_resets_only_current_page(tmp_path):
    from idp_page_progress import write_page_progress, load_page_progress
    write_page_progress(tmp_path, {'pages': [
        {'page': 17, 'status': 'done', 'next_index': 50},
        {'page': 18, 'status': 'done', 'next_index': 50},
    ]}, site_id='loc')
    reset_current_page(tmp_path, 18)
    pages = load_page_progress(tmp_path, site_id='loc')['pages']
    assert pages[0]['status'] == 'done'
    assert pages[1]['status'] == 'pending' and pages[1]['next_index'] == 0


@pytest.mark.asyncio
async def test_challenge_failure_is_not_success(monkeypatch):
    import tools_registry as tr
    monkeypatch.delenv('BROWSER_USE_SCRAPLING_PYTHON', raising=False)
    monkeypatch.setattr(tr, '_detect_human_verification', AsyncMock(return_value={
        'url': 'https://www.loc.gov/photos/', 'is_challenge': True,
    }))
    with pytest.raises(RuntimeError, match='未放行'):
        await clear_challenge(object(), Options(keyword='monastery', manual_wait=0))


@pytest.mark.asyncio
async def test_clear_page_needs_no_solver(monkeypatch):
    import tools_registry as tr
    monkeypatch.setattr(tr, '_detect_human_verification', AsyncMock(return_value={
        'url': 'https://www.loc.gov/photos/', 'is_challenge': False,
    }))
    await clear_challenge(object(), Options(keyword='monastery'))


@pytest.mark.asyncio
@pytest.mark.parametrize('all_results,partial_failure', [(False, False), (True, False), (True, True)])
async def test_full_loop_reaches_target_without_model_and_retains_page(tmp_path, monkeypatch, all_results, partial_failure):
    import browser_use
    import loc_runner
    import tools_registry as tr
    from loc.adapters.loc import LOCAdapter

    browser = SimpleNamespace(start=AsyncMock(), kill=AsyncMock(),
        get_or_create_cdp_session=AsyncMock(return_value=SimpleNamespace(
            session_id='test', cdp_client=SimpleNamespace(send=SimpleNamespace(
                Runtime=SimpleNamespace(evaluate=AsyncMock(return_value={
                    'result': {'value': '{"pagination":true,"next":true}'},
                })))))))
    monkeypatch.setattr(browser_use, 'Browser', lambda **kwargs: browser)
    if all_results:
        session = await browser.get_or_create_cdp_session()
        session.cdp_client.send.Runtime.evaluate.side_effect = [
            {'result': {'value': '{"pagination":true,"next":true}'}},
            {'result': {'value': '{"pagination":true,"next":false}'}},
        ]
    monkeypatch.setattr(tr, 'configure_runtime_paths', lambda **kwargs: None)
    monkeypatch.setattr(tr, '_navigate_to_image_url', AsyncMock())
    monkeypatch.setattr(tr, '_detect_human_verification', AsyncMock(return_value={
        'url': 'https://www.loc.gov/photos/?q=test', 'is_challenge': False,
    }))
    monkeypatch.setattr(LOCAdapter, 'extract_items', AsyncMock(return_value=SimpleNamespace(items=[{'url': 'item'}])))
    async def batch(*args, **kwargs):
        count = len(read_records(tmp_path)) + 1
        with (tmp_path / 'image_record.jsonl').open('a') as stream:
            stream.write(json.dumps({'status': 'downloaded', 'page_url': f'https://www.loc.gov/item/{count}/'}) + '\n')
        (tmp_path / 'loc_progress.json').write_text(json.dumps({
            'last_error_count': 1 if partial_failure and count == 1 else 0,
            'last_errors': ['invalid image'] if partial_failure and count == 1 else [],
        }))
        return SimpleNamespace(error=None)
    monkeypatch.setattr(tr, 'run_search_page_batch', batch)
    monkeypatch.setattr(tr, '_rewrite_image_info_file', lambda *args: None)
    monkeypatch.setattr(loc_runner.asyncio, 'sleep', AsyncMock())
    postprocess = AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=0)))
    monkeypatch.setattr(loc_runner.asyncio, 'create_subprocess_exec', postprocess)
    options = Options(keyword='test', target=None if all_results else 2, cache_dir=tmp_path, retries=1)
    summary = await loc_runner.crawl(options)
    expected = 'results_exhausted_with_errors' if partial_failure else 'results_exhausted' if all_results else 'target_reached'
    assert summary.reason == expected and summary.downloaded == 2
    assert Checkpoint.model_validate_json((tmp_path / 'loc_direct_checkpoint.json').read_text()).page == 2
    assert postprocess.await_count == 1  # finalization only, never once per page
    assert not (tmp_path / 'run.lock').exists()
    if partial_failure:
        assert summary.failed_pages == [1]
        assert 'invalid image' in (tmp_path / 'loc_failed_pages.json').read_text()
        session.cdp_client.send.Runtime.evaluate.side_effect = [
            {'result': {'value': '{"pagination":true,"next":true}'}}
        ]
        recovered = await loc_runner.crawl(options)
        assert recovered.reason == 'results_exhausted'
        assert recovered.failed_pages == [] and recovered.downloaded == 3
        assert json.loads((tmp_path / 'loc_failed_pages.json').read_text()) == {}


def test_keyword_change_archives_records_and_database(tmp_path):
    import sqlite3
    from loc_runner import prepare_cache
    folder = tmp_path / 'ImagesCache'
    folder.mkdir()
    save_model(folder / 'loc_direct_checkpoint.json', Checkpoint(keyword='old', page_size=50))
    image = folder / 'photo.tif'
    image.write_bytes(b'preserve')
    record = {'file_path': str(image), 'file_name': image.name}
    (folder / 'image_record.jsonl').write_text(json.dumps(record) + '\n')
    (folder / 'loc_direct.log').write_text('old log')
    with sqlite3.connect(folder / 'image_catalog.sqlite3') as db:
        db.execute('CREATE TABLE images(file_path TEXT, metadata_json TEXT)')
        db.execute('INSERT INTO images VALUES (?,?)', (str(image), json.dumps(record)))
    db.close()
    archive = prepare_cache(Options(keyword='new', cache_dir=folder))
    assert archive == tmp_path / 'old'
    assert folder.is_dir() and list(folder.iterdir()) == []
    assert (archive / image.name).read_bytes() == b'preserve'
    assert (archive / 'loc_direct.log').read_text() == 'old log'
    assert json.loads((archive / 'image_record.jsonl').read_text())['file_path'] == image.name
    with sqlite3.connect(archive / 'image_catalog.sqlite3') as db:
        path, metadata = db.execute('SELECT file_path,metadata_json FROM images').fetchone()
    db.close()
    assert path == json.loads(metadata)['file_path'] == image.name


def test_archive_collision_and_active_lock(tmp_path):
    import os
    from loc_runner import prepare_cache
    folder = tmp_path / 'ImagesCache'
    folder.mkdir()
    (tmp_path / 'old').mkdir()
    save_model(folder / 'loc_direct_checkpoint.json', Checkpoint(keyword='old', page_size=50))
    (folder / 'run.lock').write_text(json.dumps({'pid': os.getpid()}))
    with pytest.raises(RuntimeError, match='正在运行'):
        prepare_cache(Options(keyword='new', cache_dir=folder))
    (folder / 'run.lock').unlink()
    archive = prepare_cache(Options(keyword='new', cache_dir=folder))
    assert archive.name.startswith('old_') and (tmp_path / 'old').is_dir()


def test_same_keyword_resumes_and_final_page_requires_evidence(tmp_path):
    from loc_runner import prepare_cache, last_result_page, target_reached
    save_model(tmp_path / 'loc_direct_checkpoint.json', Checkpoint(keyword='same', page_size=50, page=7))
    assert prepare_cache(Options(keyword='same', cache_dir=tmp_path)) is None
    assert json.loads((tmp_path / 'loc_direct_checkpoint.json').read_text())['page'] == 7
    assert not target_reached(1000000, None)
    assert last_result_page({'summary': 'Results: 1-12 of 12'})
    with pytest.raises(RuntimeError):
        last_result_page({})


def test_explicit_new_run_archives_same_keyword_once(tmp_path):
    from loc_runner import prepare_cache
    folder = tmp_path / 'ImagesCache'
    folder.mkdir()
    save_model(folder / 'loc_direct_checkpoint.json', Checkpoint(keyword='buddhist', page_size=50, page=8))
    (folder / 'old.tif').write_bytes(b'preserved')
    options = Options(keyword='buddhist', cache_dir=folder, new_run=True)
    archive = prepare_cache(options)
    assert (archive / 'old.tif').read_bytes() == b'preserved'
    assert not (folder / 'loc_direct_checkpoint.json').exists()
    assert prepare_cache(options) is None  # Logging parent and crawler child both prepare.


@pytest.mark.asyncio
async def test_search_waits_for_redirect_and_empty_dom(monkeypatch):
    import loc_runner
    monkeypatch.setattr(loc_runner.asyncio, 'sleep', AsyncMock())
    populated = SimpleNamespace(items=[{'url': 'https://www.loc.gov/item/1/'}])
    adapter = SimpleNamespace(extract_items=AsyncMock(side_effect=[
        RuntimeError('Execution context was destroyed'), SimpleNamespace(items=[]), populated,
    ]))
    result = await loc_runner.wait_for_search_results(adapter, object(), Options(keyword='test'))
    assert result is populated
    assert adapter.extract_items.await_count == 3


def test_solver_recognizes_navigation_not_disconnection():
    from scripts.solve_cf_attached import is_navigation_transition
    assert is_navigation_transition(RuntimeError('Page.content: page is navigating and changing the content'))
    assert not is_navigation_transition(RuntimeError('Target page, context or browser has been closed'))
    assert is_navigation_transition(RuntimeError('Locator.inner_text: Timeout 3000ms exceeded. waiting for locator("body")'))
    from scripts.solve_cf_attached import is_challenge_control_timeout
    assert is_challenge_control_timeout(RuntimeError('Locator.bounding_box: Timeout 30000ms exceeded. .main-content p+div>div>div'))
    assert not is_challenge_control_timeout(RuntimeError('Browser closed'))


@pytest.mark.asyncio
async def test_empty_search_recovers_once_and_saves_diagnostics(tmp_path, monkeypatch):
    import loc_runner
    import tools_registry as tr
    sleep = loc_runner.asyncio.sleep
    monkeypatch.setattr(loc_runner.asyncio, 'sleep', lambda seconds: sleep(0.002))
    clear = AsyncMock()
    navigate = AsyncMock()
    monkeypatch.setattr(loc_runner, 'clear_challenge', clear)
    monkeypatch.setattr(tr, '_navigate_to_image_url', navigate)
    page = SimpleNamespace(items=[], page_url='https://www.loc.gov/photos/?q=test',
        debug={'page_title': 'Service unavailable', 'body_excerpt': 'Try again'}, collection_link_count=0)
    adapter = SimpleNamespace(extract_items=AsyncMock(return_value=page), is_results_url=lambda url: True)
    with pytest.raises(RuntimeError, match='Service unavailable'):
        await loc_runner.wait_for_search_results(adapter, object(),
            Options(keyword='test', cache_dir=tmp_path), timeout=0.2)
    assert navigate.await_count == 1
    assert clear.await_count == 2
    diagnostic = json.loads((tmp_path / 'loc_search_failure.json').read_text(encoding='utf-8'))
    assert diagnostic['page']['body_excerpt'] == 'Try again'
