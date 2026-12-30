"""`navigate_kyohaku_search_page` 工具:Kyohaku 站点搜索页导航.

与 `navigate_loc_search_page.py` 对称,使用 `KyohakuAdapter` 替代 `LOCAdapter`.
"""
import tools_registry as tr
from tools_registry import (
    ActionResult,
    _coerce_int,
    _navigate_to_image_url,
    datetime,
    re,
    timezone,
    tools,
)

try:
    from adapters.kyohaku import KyohakuAdapter
except ImportError:
    KyohakuAdapter = None  # type: ignore[misc,assignment]

from sites.kyohaku import NavigateKyohakuSearchPageParams


def _kyohaku_progress_file():
    from tools_registry import AGENT_DATA_DIR
    return AGENT_DATA_DIR / 'kyohaku_progress.json'


def _load_kyohaku_progress():
    import json as json_module
    path = _kyohaku_progress_file()
    if not path.exists():
        return {}
    try:
        data = json_module.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_kyohaku_progress(progress):
    import json as json_module
    path = _kyohaku_progress_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json_module.dumps(progress, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


@tools.action(
    description='生成并跳转到 Kyohaku (knmdb.kyohaku.go.jp) 官方搜索结果页,避免 agent 手拼 URL 时参数错误.',
    param_model=NavigateKyohakuSearchPageParams,
)
async def navigate_kyohaku_search_page(params: NavigateKyohakuSearchPageParams, browser_session):
    if KyohakuAdapter is None:
        return ActionResult(error='[kyohaku_adapter_missing] KyohakuAdapter 未加载。')
    keyword = re.sub(r'\s+', ' ', str(params.keyword or 'si')).strip() or 'si'
    page = _coerce_int(params.page, default=1, minimum=1, maximum=999)
    limit = _coerce_int(params.limit, default=50, minimum=1, maximum=100)
    adapter = KyohakuAdapter()
    url = adapter.build_search_url(keyword, page, limit)
    await _navigate_to_image_url(browser_session, url)
    _write_kyohaku_progress({
        **_load_kyohaku_progress(),
        'keyword': keyword,
        'current_page': page,
        'next_page': page,
        'next_index': 0,
        'limit': limit,
        'last_search_url': url,
        'updated_at': datetime.now(timezone.utc).isoformat(),
    })
    return ActionResult(
        extracted_content=(
            f'✅ 已跳转到 Kyohaku 搜索结果页\n'
            f'- keyword: {keyword}\n'
            f'- page: {page}\n'
            f'- limit: {limit}\n'
            f'- url: {url}'
        ),
        include_in_memory=True,
        long_term_memory=f'Kyohaku 搜索页已跳转: page={page}, keyword={keyword}',
    )
