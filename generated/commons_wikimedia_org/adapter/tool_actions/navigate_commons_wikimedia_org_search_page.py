"""Generated navigation action for Wikimedia Commons."""
import re
from tools_registry import ActionResult, _coerce_int, _navigate_to_image_url, tools
from adapters.commons_wikimedia_org import CommonsWikimediaOrgAdapter
from sites.commons_wikimedia_org import NavigateCommonsWikimediaOrgSearchPageParams


@tools.action(description="Navigate to Wikimedia Commons search results", param_model=NavigateCommonsWikimediaOrgSearchPageParams)
async def navigate_commons_wikimedia_org_search_page(params: NavigateCommonsWikimediaOrgSearchPageParams, browser_session):
    adapter = CommonsWikimediaOrgAdapter()
    keyword = re.sub(r"\s+", " ", str(params.keyword or "")).strip()
    page = _coerce_int(params.page, default=1, minimum=1, maximum=999)
    limit = _coerce_int(params.limit, default=50, minimum=1, maximum=100)
    url = adapter.build_search_url(keyword, page, limit)
    await _navigate_to_image_url(browser_session, url)
    return ActionResult(extracted_content=f"Navigated to {url}", include_in_memory=True)
