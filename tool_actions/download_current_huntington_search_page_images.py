"""Batch download for the Huntington Archive."""
from adapters.huntington import HuntingtonAdapter
from sites.huntington import DownloadCurrentHuntingtonSearchPageImagesParams
from tools_registry import ActionResult, _current_browser_url, run_search_page_batch, tools


@tools.action(description='按页下载 Huntington Archive 详情页大图与馆藏信息，自动读取页内断点',
              param_model=DownloadCurrentHuntingtonSearchPageImagesParams)
async def download_current_huntington_search_page_images(
    params: DownloadCurrentHuntingtonSearchPageImagesParams, browser_session,
):
    adapter = HuntingtonAdapter()
    if not adapter.is_results_url(await _current_browser_url(browser_session)):
        return ActionResult(error='请先调用 navigate_huntington_search_page 进入检索页')
    return await run_search_page_batch(adapter, params=params, browser_session=browser_session)
