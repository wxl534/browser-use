import pytest

from adapters import huntington as ha


def test_search_url_and_id():
    adapter = ha.HuntingtonAdapter()
    url = adapter.build_search_url('Buddha & temple', 2)
    assert adapter.parse_search_url(url) == ('Buddha & temple', 2, 25)
    assert adapter.is_results_url(url)
    assert not adapter.is_results_url(url.replace('start_hit=26', 'start_hit=25'))
    assert ha.object_id(ha.DETAIL + '?ObjectID=123') == '123'
    assert not ha.object_id('https://example.org/?ObjectID=123')


@pytest.mark.asyncio
async def test_last_page_resume(monkeypatch):
    adapter = ha.HuntingtonAdapter()

    async def evaluate(browser, expression):
        return dict(url=adapter.build_search_url('temple', 2), empty=False, length=1000,
                    links=[(ha.DETAIL + '?ObjectID=' + key, '') for key in ('1', '1', '2')],
                    range=['26', '27', '27'])

    monkeypatch.setattr(ha, '_evaluate', evaluate)
    page = await adapter.extract_items(None, max_items=25, start_index=1)
    assert page.total_found == 2 and page.debug['last_page']
    assert [item['id'] for item in page.items] == ['2']
