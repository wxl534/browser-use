"""Generated batch download action for 中国历史图片网 - 历史影像资料库."""
from tools_registry import run_search_page_batch, tools
from adapters.lzp360 import Lzp360Adapter
from sites.lzp360 import DownloadCurrentLzp360SearchPageImagesParams


@tools.action(description="Batch download the current 中国历史图片网 - 历史影像资料库 search page", param_model=DownloadCurrentLzp360SearchPageImagesParams)
async def download_current_lzp360_search_page_images(params, browser_session):
    return await run_search_page_batch(Lzp360Adapter(), params=params, browser_session=browser_session)
