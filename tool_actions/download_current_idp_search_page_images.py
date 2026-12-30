"""`download_current_idp_search_page_images` 工具:从 tools_registry.py 拆分而来.

共享 helper / 参数模型仍由 tools_registry 提供;运行时全局通过 tr.* 实时读取.
"""
import tools_registry as tr
import asyncio
import json
import shutil
from datetime import datetime
from tools_registry import (
    DownloadCurrentIdpSearchPageImagesParams,
    IDPAdapter,
    run_search_page_batch,
    tools,
)


_IDP_BATCH_LOCK = asyncio.Lock()


def _prepare_search_checkpoint(keyword: str) -> bool:
    """Restart page offsets when upgrading an unknown/old search configuration.

    Download records stay intact for image-level deduplication. Back up old page
    state before changing offsets so switching from 24 to 50 never skips items.
    """
    root = tr.AGENT_DATA_DIR
    signature = {'keyword': keyword, 'limit': 50, 'version': 2}
    settings_file = root / 'idp_search_settings.json'
    if settings_file.exists():
        if json.loads(settings_file.read_text(encoding='utf-8')) == signature:
            return False
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    for name in ('idp_progress.json', 'idp_page_progress.json'):
        path = root / name
        if not path.exists():
            continue
        state = json.loads(path.read_text(encoding='utf-8'))
        shutil.copy2(path, root / f'{name}.before_search_settings_{stamp}.bak')
        if name == 'idp_page_progress.json':
            state.update(keyword=keyword, pages=[], active={'page': 1, 'next_index': 0})
        else:
            state.update(keyword=keyword, current_page=1, next_page=1, next_index=0, limit=50,
                         last_search_url=IDPAdapter().build_search_url(keyword, 1, 50))
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    settings_file.write_text(json.dumps(signature, ensure_ascii=False, indent=2), encoding='utf-8')
    print('♻️ 搜索配置统一为 每页50；已备份旧页进度，从第1页核对，保留图片去重记录。', flush=True)
    return True


@tools.action(
    description=(
        '批量处理当前 IDP 搜索结果页:一次提取多个 /collection/ 藏品,'
        '在浏览器上下文 fetch IIIF manifest 和图片,下载到 ImagesCache 缓存目录,并写入 image_record.jsonl.'
        '用于替代 agent 每张图逐页点击,可显著提升 china temple 这类 IDP 批量任务效率.'
    ),
    param_model=DownloadCurrentIdpSearchPageImagesParams,
)
async def download_current_idp_search_page_images(params: DownloadCurrentIdpSearchPageImagesParams, browser_session):
    async with _IDP_BATCH_LOCK:
        adapter = IDPAdapter()
        current = await tr._current_browser_url(browser_session)
        if not adapter.is_results_url(current):
            return tr.ActionResult(error='请先调用 navigate_idp_search_page 进入 IDP 搜索页。')
        keyword, _, _ = adapter.parse_search_url(current)
        if _prepare_search_checkpoint(keyword):
            await tr._navigate_to_image_url(browser_session, adapter.build_search_url(keyword, 1, 50))
            params = params.model_copy(update={'start_index': 0})
        return await run_search_page_batch(adapter, params=params, browser_session=browser_session)
