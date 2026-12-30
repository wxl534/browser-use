"""Generated navigation action for 中国历史图片网 - 历史影像资料库."""
import re
from tools_registry import ActionResult, _coerce_int, _navigate_to_image_url, tools
from adapters.lzp360 import Lzp360Adapter
from sites.lzp360 import NavigateLzp360SearchPageParams


@tools.action(description="Navigate to 中国历史图片网 - 历史影像资料库 search results", param_model=NavigateLzp360SearchPageParams)
async def navigate_lzp360_search_page(params: NavigateLzp360SearchPageParams, browser_session):
    adapter = Lzp360Adapter()
    keyword = re.sub(r"\s+", " ", str(params.keyword or "")).strip()
    page = _coerce_int(params.page, default=1, minimum=1, maximum=999)
    limit = _coerce_int(params.limit, default=50, minimum=1, maximum=100)
    url = adapter.build_search_url(keyword, page, limit)
    await _navigate_to_image_url(browser_session, url)
    return ActionResult(extracted_content=f"Navigated to {url}", include_in_memory=True)
