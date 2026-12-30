"""Generated batch download action for 国家图书馆碑帖菁华."""
from tools_registry import run_search_page_batch, tools
from adapters.nlc_rubbings import NlcRubbingsAdapter
from sites.nlc_rubbings import DownloadCurrentNlcRubbingsSearchPageImagesParams


@tools.action(description="Batch download the current 国家图书馆碑帖菁华 search page", param_model=DownloadCurrentNlcRubbingsSearchPageImagesParams)
async def download_current_nlc_rubbings_search_page_images(params, browser_session):
    return await run_search_page_batch(NlcRubbingsAdapter(), params=params, browser_session=browser_session)
