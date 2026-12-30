"""Generated navigation action for 国家图书馆碑帖菁华."""
import re
from tools_registry import ActionResult, _coerce_int, _navigate_to_image_url, tools
from adapters.nlc_rubbings import NlcRubbingsAdapter
from sites.nlc_rubbings import NavigateNlcRubbingsSearchPageParams


@tools.action(description="Navigate to 国家图书馆碑帖菁华 search results", param_model=NavigateNlcRubbingsSearchPageParams)
async def navigate_nlc_rubbings_search_page(params: NavigateNlcRubbingsSearchPageParams, browser_session):
    adapter = NlcRubbingsAdapter()
    keyword = re.sub(r"\s+", " ", str(params.keyword or "")).strip()
    page = _coerce_int(params.page, default=1, minimum=1, maximum=999)
    limit = _coerce_int(params.limit, default=50, minimum=1, maximum=100)
    url = adapter.build_search_url(keyword, page, limit)
    await _navigate_to_image_url(browser_session, url)
    return ActionResult(extracted_content=f"Navigated to {url}", include_in_memory=True)
