import json
from types import SimpleNamespace

import pytest

import direct_runner as direct


def options(folder, *extra):
    return direct.parse_options(['--site', 'huntington', '--keyword', 'buddha',
                                 '--cache-dir', str(folder), *extra])


@pytest.mark.parametrize('site', list(direct.SITES))
def test_registered_adapter(site):
    import tools_registry as tr
    factory, size, _, _ = direct.SITES[site]
    adapter = factory()
    url = adapter.build_search_url('buddha temple', 2, size)
    assert adapter.is_results_url(url)
    assert adapter.parse_search_url(url) == ('buddha temple', 2, size)
    model = tr.tools.registry.registry.actions[adapter.batch_tool_name()].param_model
    assert model(max_items=4, timeout_seconds=300).max_items == 4


def test_unconfirmed_end_rejected():
    with pytest.raises(SystemExit):
        direct.parse_options(['--site', 'idp', '--keyword', 'temple', '--all'])


def test_resume_and_archive(tmp_path):
    folder = tmp_path / 'cache'
    args = options(folder)
    adapter = direct.SITES['huntington'][0]()
    cursor = direct.prepare(args, adapter)
    cursor.index = 7
    direct.save_model(direct.checkpoint_path(args), cursor)
    assert direct.prepare(args, adapter).index == 7
    assert direct.prepare(options(folder, '--new-run'), adapter).index == 0
    assert (tmp_path / 'buddha' / direct.checkpoint_path(args).name).exists()


def test_foreign_folder_never_archived(tmp_path):
    (tmp_path / 'loc_progress.json').write_text('{}')
    with pytest.raises(ValueError):
        direct.prepare(options(tmp_path, '--new-run'), direct.HuntingtonAdapter())


def test_duplicate_batch_does_not_skip_rest(tmp_path):
    args = options(tmp_path)
    cursor = direct.Cursor(keyword='buddha', page_size=25)
    result = SimpleNamespace(total_found=7, debug={'last_page': True})
    direct.advance(cursor, result, 4, 'first')
    path = tmp_path / 'huntington_page_progress.json'
    path.write_text(json.dumps({'pages': [{'page': 1, 'status': 'done'}]}))
    direct.sync_page(args, cursor)
    assert json.loads(path.read_text())['pages'][0]['next_index'] == 4
    assert not cursor.exhausted
    direct.advance(cursor, result, 3, 'first')
    assert cursor.exhausted and cursor.index == 0


def test_stalled_batch_fails():
    with pytest.raises(RuntimeError):
        direct.advance(direct.Cursor(keyword='test', page_size=25),
                       SimpleNamespace(total_found=25), 0, 'first')


@pytest.mark.asyncio
async def test_unlimited_budget_and_final_page(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    import tools_registry as tr
    args = options(tmp_path, '--all')
    adapter = direct.HuntingtonAdapter()
    cursor = direct.prepare(args, adapter)
    summary = direct.Summary(target=None, downloaded=25)
    url = adapter.build_search_url('buddha', 1)
    monkeypatch.setattr(tr, '_current_browser_url', AsyncMock(return_value=url))
    monkeypatch.setattr(adapter, 'extract_items', AsyncMock(return_value=SimpleNamespace(
        items=[{'id': '42'}], total_found=1, debug={'last_page': True})))

    async def download(adapter, params, browser_session):
        assert params.target_count == 51
        (tmp_path / adapter.progress_file_name).write_text(json.dumps({
            'downloaded_records': 26, 'last_processed_items': 1}))
        return SimpleNamespace(error=None)

    monkeypatch.setattr(tr, 'run_search_page_batch', download)
    await direct.batch(args, adapter, None, cursor, summary, False)
    assert cursor.exhausted and summary.downloaded == 26
