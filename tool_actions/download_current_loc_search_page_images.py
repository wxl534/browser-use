"""`download_current_loc_search_page_images` 工具:LOC 站点批量下载.

与 `download_current_idp_search_page_images.py` 对称,使用 `LOCAdapter` 替代 `IDPAdapter`.
"""
import tools_registry as tr
from tools_registry import (
    run_search_page_batch,
    tools,
)

try:
    from adapters.loc import LOCAdapter
except ImportError:
    LOCAdapter = None  # type: ignore[misc,assignment]

from sites.loc import DownloadCurrentLocSearchPageImagesParams


@tools.action(
    description=(
        '批量处理当前 LOC (loc.gov) 搜索结果页:一次提取多个 /item/ 藏品,'
        '在浏览器上下文 fetch 图片,下载到 ImagesCache 缓存目录,并写入 image_record.jsonl.'
        '用于替代 agent 每张图逐页点击,可显著提升 LOC 批量任务效率.'
    ),
    param_model=DownloadCurrentLocSearchPageImagesParams,
)
async def download_current_loc_search_page_images(params: DownloadCurrentLocSearchPageImagesParams, browser_session):
    if LOCAdapter is None:
        from browser_use import ActionResult
        return ActionResult(error='[loc_adapter_missing] LOCAdapter 未加载，请确认 adapters/loc.py 存在且可导入。')
    return await run_search_page_batch(
        LOCAdapter(),
        params=params,
        browser_session=browser_session,
    )
