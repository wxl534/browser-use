"""Navigate to a numbered Huntington result page."""
import asyncio

from adapters.huntington import HuntingtonAdapter
from sites.huntington import NavigateHuntingtonSearchPageParams
from tools_registry import ActionResult, _current_browser_url, _navigate_to_image_url, tools


@tools.action(description='搜索 Huntington Archive 或翻到指定页，每页固定 25 条',
              param_model=NavigateHuntingtonSearchPageParams)
async def navigate_huntington_search_page(params: NavigateHuntingtonSearchPageParams, browser_session):
    adapter = HuntingtonAdapter()
    url = adapter.build_search_url(params.keyword, params.page)
    await _navigate_to_image_url(browser_session, url)
    for _ in range(40):
        if await _current_browser_url(browser_session) == url:
            return ActionResult(extracted_content=f'Huntington page={params.page}, limit=25, {url}',
                                include_in_memory=True)
        await asyncio.sleep(0.5)
    return ActionResult(error=f'Huntington 第 {params.page} 页尚未加载，请重试导航')
