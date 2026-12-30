"""Embedded LOC runner interface for the root browser-use project.

This module intentionally wraps the canonical LOC adapter instead of maintaining a duplicate
implementation. It provides the stable contract expected by a site-specific runner:
- `build_loc_search_url()`
- `navigate_loc_search_page()`
- `run_loc_batch()`
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
for candidate in (ROOT, ROOT / 'core', ROOT / 'scripts'):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))


def _loc_adapter_cls():
    try:
        from loc.adapters.loc import LOCAdapter
        return LOCAdapter
    except Exception:
        return None


def _root_runtime():
    try:
        from tools_registry import run_search_page_batch, _navigate_to_image_url
        from sites.loc import DownloadCurrentLocSearchPageImagesParams
        return run_search_page_batch, _navigate_to_image_url, DownloadCurrentLocSearchPageImagesParams
    except Exception:
        return None, None, None


def _fallback_search_url(keyword: str, page: int = 1, limit: int = 50) -> str:
    normalized = re.sub(r'\s+', ' ', str(keyword or '')).strip()
    try:
        page_no = max(1, int(page))
    except (TypeError, ValueError):
        page_no = 1
    try:
        limit_no = min(100, max(1, int(limit)))
    except (TypeError, ValueError):
        limit_no = 25
    return f'https://www.loc.gov/photos/?q={quote(normalized)}&sp={page_no}&c={limit_no}'


def build_loc_search_url(keyword: str, page: int = 1, limit: int = 50) -> str:
    """Return the canonical LOC search URL. Falls back to a direct URL builder when the project runtime is still initializing."""
    adapter_cls = _loc_adapter_cls()
    if adapter_cls is not None:
        return adapter_cls().build_search_url(keyword, page, limit)
    return _fallback_search_url(keyword, page, limit)


async def navigate_loc_search_page(browser_session, keyword: str, page: int = 1, limit: int = 50) -> str:
    """Navigate the browser session to the LOC search page using the project helper when available, else a direct browser navigate."""
    url = build_loc_search_url(keyword, page, limit)
    if browser_session is None:
        return url

    run_search_page_batch, _navigate_to_image_url, _ = _root_runtime()
    if _navigate_to_image_url is not None:
        await _navigate_to_image_url(browser_session, url)
        return url

    goto = getattr(browser_session, 'goto', None)
    if callable(goto):
        await goto(url)
        return url

    navigate = getattr(browser_session, 'navigate', None)
    if callable(navigate):
        await navigate(url)
        return url

    cdp_factory = getattr(browser_session, 'get_or_create_cdp_session', None)
    if callable(cdp_factory):
        try:
            cdp_session = await cdp_factory()
            cdp_client = getattr(cdp_session, 'cdp_client', None)
            if cdp_client is not None:
                await cdp_client.send.Page.navigate(params={'url': url}, session_id=getattr(cdp_session, 'session_id', None))
        except Exception:
            pass
    return url


async def run_loc_batch(browser_session, *, keyword: str, target_count: int = 100, page: int = 1, max_items: int = 50, start_index: int = 0):
    """Run the real root batch flow when available; otherwise keep a safe fallback summary so the API remains stable."""
    run_search_page_batch, _, DownloadCurrentLocSearchPageImagesParams = _root_runtime()
    if run_search_page_batch is not None and DownloadCurrentLocSearchPageImagesParams is not None:
        adapter_cls = _loc_adapter_cls()
        if adapter_cls is None:
            return {'keyword': keyword, 'page': page, 'status': 'adapter_missing'}
        params = DownloadCurrentLocSearchPageImagesParams(
            target_count=target_count,
            max_items=max_items,
            start_index=start_index,
            file_prefix='temple',
            title_prefix='loc',
            timeout_seconds=120,
        )
        await navigate_loc_search_page(browser_session, keyword, page, limit=50)
        return await run_search_page_batch(adapter_cls(), params=params, browser_session=browser_session)

    await navigate_loc_search_page(browser_session, keyword, page, limit=50)
    return {
        'keyword': keyword,
        'page': page,
        'target_count': target_count,
        'max_items': max_items,
        'start_index': start_index,
        'url': build_loc_search_url(keyword, page, limit=50),
        'status': 'fallback_prepared',
    }


if __name__ == '__main__':
    import asyncio

    async def _demo():
        print(build_loc_search_url('china buddhist', page=1, limit=25))

    asyncio.run(_demo())
