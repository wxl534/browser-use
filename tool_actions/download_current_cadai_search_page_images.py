"""`download_current_cadai_search_page_images` 工具:CADAI 站点批量下载.

与 `download_current_kyohaku_search_page_images.py` 对称,使用 `CADAIAdapter`.
"""
import tools_registry as tr
from tools_registry import (
    run_search_page_batch,
    tools,
)

try:
    from adapters.cadai import CADAIAdapter
except ImportError:
    CADAIAdapter = None  # type: ignore[misc,assignment]

from sites.cadai import DownloadCurrentCADAISearchPageImagesParams


@tools.action(
    description=(
        '批量处理当前 CADAI (tecang.cadal.edu.cn) CADAL通用特藏平台搜索结果页:一次提取多个藏品,'
        '在浏览器上下文 fetch 图片,下载到 ImagesCache 缓存目录,并写入 image_record.jsonl.'
        '用于替代 agent 每张图逐页点击,可显著提升 CADAI 批量任务效率.'
    ),
    param_model=DownloadCurrentCADAISearchPageImagesParams,
)
async def download_current_cadai_search_page_images(params: DownloadCurrentCADAISearchPageImagesParams, browser_session):
    if CADAIAdapter is None:
        from browser_use import ActionResult
        return ActionResult(error='[cadai_adapter_missing] CADAIAdapter 未加载，请确认 adapters/cadai.py 存在且可导入。')
    return await run_search_page_batch(
        CADAIAdapter(),
        params=params,
        browser_session=browser_session,
    )
