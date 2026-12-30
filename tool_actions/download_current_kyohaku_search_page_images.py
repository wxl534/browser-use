"""`download_current_kyohaku_search_page_images` 工具:Kyohaku 站点批量下载.

与 `download_current_loc_search_page_images.py` 对称,使用 `KyohakuAdapter` 替代 `LOCAdapter`.
"""
import tools_registry as tr
from tools_registry import (
    run_search_page_batch,
    tools,
)

try:
    from adapters.kyohaku import KyohakuAdapter
except ImportError:
    KyohakuAdapter = None  # type: ignore[misc,assignment]

from sites.kyohaku import DownloadCurrentKyohakuSearchPageImagesParams


@tools.action(
    description=(
        '批量处理当前 Kyohaku (knmdb.kyohaku.go.jp) 搜索结果页:一次提取多个藏品,'
        '在浏览器上下文 fetch 图片,下载到 ImagesCache 缓存目录,并写入 image_record.jsonl.'
        '用于替代 agent 每张图逐页点击,可显著提升 Kyohaku 批量任务效率.'
    ),
    param_model=DownloadCurrentKyohakuSearchPageImagesParams,
)
async def download_current_kyohaku_search_page_images(params: DownloadCurrentKyohakuSearchPageImagesParams, browser_session):
    if KyohakuAdapter is None:
        from browser_use import ActionResult
        return ActionResult(error='[kyohaku_adapter_missing] KyohakuAdapter 未加载，请确认 kyohaku.go/adapters/kyohaku.py 存在且可导入。')
    return await run_search_page_batch(
        KyohakuAdapter(),
        params=params,
        browser_session=browser_session,
    )
