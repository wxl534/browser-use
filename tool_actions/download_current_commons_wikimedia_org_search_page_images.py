"""Generated batch download action for Wikimedia Commons."""
from tools_registry import run_search_page_batch, tools
from adapters.commons_wikimedia_org import CommonsWikimediaOrgAdapter
from sites.commons_wikimedia_org import DownloadCurrentCommonsWikimediaOrgSearchPageImagesParams


@tools.action(description="Batch download the current Wikimedia Commons search page", param_model=DownloadCurrentCommonsWikimediaOrgSearchPageImagesParams)
async def download_current_commons_wikimedia_org_search_page_images(params, browser_session):
    return await run_search_page_batch(CommonsWikimediaOrgAdapter(), params=params, browser_session=browser_session)
