"""`navigate_cadai_search_page` 工具:CADAI 站点搜索页导航.

CADAI (tecang.cadal.edu.cn) 是 Vue.js SPA，搜索通过 POST API 执行，
不接受 URL 参数.因此需要：
1. 导航到首页
2. 通过 CDP JS 注入找到搜索框，输入关键词，点击搜索按钮
3. 等待结果加载
"""
import asyncio
import json as json_module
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
    from adapters.cadai import CADAIAdapter
except ImportError:
    CADAIAdapter = None  # type: ignore[misc,assignment]

from sites.cadai import NavigateCADAISearchPageParams


def _cadai_progress_file():
    from tools_registry import AGENT_DATA_DIR
    return AGENT_DATA_DIR / 'cadai_progress.json'


def _load_cadai_progress():
    path = _cadai_progress_file()
    if not path.exists():
        return {}
    try:
        data = json_module.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_cadai_progress(progress):
    path = _cadai_progress_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json_module.dumps(progress, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


# ---------------------------------------------------------------------------
# JS: 在 CADAI 页面中执行搜索（找到输入框 → 输入 → 点击搜索按钮）
# ---------------------------------------------------------------------------
_CADAI_DO_SEARCH_JS = r'''
(function(keyword) {
    try {
        // 策略1: 找 input 元素（placeholder="关键字" 或 type="text"）
        const inputs = Array.from(document.querySelectorAll('input[type="text"], input[placeholder*="关键字"], input[placeholder*="keyword"]'));
        let searchInput = null;
        for (const inp of inputs) {
            const rect = inp.getBoundingClientRect();
            if (rect.width > 50 && rect.height > 20) {
                searchInput = inp;
                break;
            }
        }

        // 策略2: 找所有 input，取第一个可见的
        if (!searchInput) {
            for (const inp of document.querySelectorAll('input')) {
                if (inp.type === 'text' || inp.type === 'search' || inp.type === '') {
                    const rect = inp.getBoundingClientRect();
                    if (rect.width > 50 && rect.height > 20) {
                        searchInput = inp;
                        break;
                    }
                }
            }
        }

        if (!searchInput) {
            return {success: false, error: '未找到搜索输入框'};
        }

        // 清空并输入关键词
        searchInput.value = keyword;
        // 触发 Vue 的事件
        searchInput.dispatchEvent(new Event('input', {bubbles: true}));
        searchInput.dispatchEvent(new Event('change', {bubbles: true}));

        // 找搜索按钮
        const buttons = Array.from(document.querySelectorAll('button, .search-btn, [class*="search"], [class*="Search"]'));
        let searchBtn = null;
        for (const btn of buttons) {
            const text = (btn.textContent || '').trim();
            if (text.includes('搜索') || text.includes('Search') || btn.classList.contains('search-btn')) {
                const rect = btn.getBoundingClientRect();
                if (rect.width > 20 && rect.height > 20) {
                    searchBtn = btn;
                    break;
                }
            }
        }

        // 也尝试找 input 旁边的按钮
        if (!searchBtn) {
            const parent = searchInput.closest('form, div') || searchInput.parentElement;
            if (parent) {
                const siblingBtn = parent.querySelector('button');
                if (siblingBtn) searchBtn = siblingBtn;
            }
        }

        if (searchBtn) {
            searchBtn.click();
            return {success: true, clicked: true, input: searchInput.tagName};
        }

        // 没有按钮，直接触发 Enter 键
        searchInput.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', code: 'Enter', bubbles: true}));
        searchInput.dispatchEvent(new KeyboardEvent('keyup', {key: 'Enter', code: 'Enter', bubbles: true}));
        return {success: true, clicked: false, pressedEnter: true, input: searchInput.tagName};
    } catch (error) {
        return {success: false, error: error.message};
    }
})(''' + '__KEYWORD__' + r''')
'''


def _build_search_js(keyword: str) -> str:
    return _CADAI_DO_SEARCH_JS.replace('__KEYWORD__', json_module.dumps(keyword, ensure_ascii=False))


# ---------------------------------------------------------------------------
# JS: 等待搜索结果加载完成
# ---------------------------------------------------------------------------
_CADAI_WAIT_RESULTS_JS = r'''
(function() {
    try {
        // 检查是否有 photo_ 图片（搜索结果已加载的标志）
        const photoImgs = document.querySelectorAll('img[src*="photo_"]');
        const hasResults = photoImgs.length > 0;

        // 检查是否有 "无结果" 文本
        const bodyText = (document.body && document.body.innerText || '');
        const noResults = bodyText.includes('无结果') || bodyText.includes('0 条');

        // 检查是否还在首页（没有搜索框或仍在加载）
        const isSearchPage = window.location.href.includes('list') || window.location.href.includes('search');

        return {
            has_results: hasResults,
            photo_count: photoImgs.length,
            no_results: noResults,
            is_search_page: isSearchPage,
            url: window.location.href,
            body_len: bodyText.length,
        };
    } catch (error) {
        return {success: false, error: error.message};
    }
})()
'''


@tools.action(
    description='在 CADAI (tecang.cadal.edu.cn) CADAL通用特藏平台执行搜索并跳转到结果页.该站点是 Vue SPA,通过表单交互搜索,不支持 URL 参数.',
    param_model=NavigateCADAISearchPageParams,
)
async def navigate_cadai_search_page(params: NavigateCADAISearchPageParams, browser_session):
    if CADAIAdapter is None:
        return ActionResult(error='[cadai_adapter_missing] CADAIAdapter 未加载。')
    keyword = re.sub(r'\s+', ' ', str(params.keyword or 'si')).strip() or 'si'
    page = _coerce_int(params.page, default=1, minimum=1, maximum=999)
    limit = _coerce_int(params.limit, default=50, minimum=1, maximum=100)
    adapter = CADAIAdapter()

    # 第 1 步: 导航到首页或搜索页
    base_url = 'https://tecang.cadal.edu.cn/index/list?listType=TitleList&sortWord=_score%3A1'
    await _navigate_to_image_url(browser_session, base_url)

    # 等待页面加载
    await asyncio.sleep(3)

    # 第 2 步: 通过 JS 注入执行搜索
    cdp_session = await browser_session.get_or_create_cdp_session()

    # 执行搜索
    search_js = _build_search_js(keyword)
    search_result = await cdp_session.cdp_client.send.Runtime.evaluate(
        params={
            'expression': search_js,
            'returnByValue': True,
            'awaitPromise': True,
        },
        session_id=cdp_session.session_id,
    )

    search_data = search_result.get('result', {}).get('value') or {}
    if not search_data.get('success'):
        return ActionResult(
            extracted_content=f'⚠️ CADAI 搜索执行失败: {search_data.get("error", "未知错误")}',
            include_in_memory=True,
        )

    # 第 3 步: 等待搜索结果加载（轮询最多 15 秒）
    results_found = False
    for attempt in range(15):
        await asyncio.sleep(1)
        wait_result = await cdp_session.cdp_client.send.Runtime.evaluate(
            params={
                'expression': _CADAI_WAIT_RESULTS_JS,
                'returnByValue': True,
                'awaitPromise': True,
            },
            session_id=cdp_session.session_id,
        )
        wait_data = wait_result.get('result', {}).get('value') or {}
        if wait_data.get('has_results'):
            results_found = True
            break
        if wait_data.get('no_results'):
            break  # 明确无结果，不再等待

    # 第 4 步: 如果是 page > 1，通过 JS 点击分页按钮翻页
    if page > 1 and results_found:
        # Element UI 分页: 找到 .el-pagination 下包含目标页码的按钮并点击
        _CADAI_CLICK_PAGE_JS = r'''
        (function(targetPage) {
            try {
                const pager = document.querySelector('.el-pagination');
                if (!pager) return {success: false, error: 'no pagination element'};
                const buttons = pager.querySelectorAll('button');
                for (const btn of buttons) {
                    const text = (btn.textContent || '').trim();
                    if (text === String(targetPage)) {
                        btn.click();
                        return {success: true, clicked_page: targetPage};
                    }
                }
                // 如果页码按钮不可见（超出当前显示范围），尝试输入页码跳转
                const editor = pager.querySelector('.el-pagination__editor input');
                if (editor) {
                    editor.value = targetPage;
                    editor.dispatchEvent(new Event('input', {bubbles: true}));
                    editor.dispatchEvent(new Event('change', {bubbles: true}));
                    editor.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
                    return {success: true, used_editor: true, target_page: targetPage};
                }
                return {success: false, error: 'page button not found', target: targetPage};
            } catch (e) {
                return {success: false, error: e.message};
            }
        })(''' + str(page) + r''')
        '''
        page_result = await cdp_session.cdp_client.send.Runtime.evaluate(
            params={
                'expression': _CADAI_CLICK_PAGE_JS,
                'returnByValue': True,
                'awaitPromise': True,
            },
            session_id=cdp_session.session_id,
        )
        page_data = page_result.get('result', {}).get('value') or {}
        if page_data.get('success'):
            # 等待翻页后结果加载
            for attempt in range(15):
                await asyncio.sleep(1)
                wait_result = await cdp_session.cdp_client.send.Runtime.evaluate(
                    params={
                        'expression': _CADAI_WAIT_RESULTS_JS,
                        'returnByValue': True,
                        'awaitPromise': True,
                    },
                    session_id=cdp_session.session_id,
                )
                wait_data = wait_result.get('result', {}).get('value') or {}
                if wait_data.get('has_results') or wait_data.get('no_results'):
                    break

    # 记录进度
    _write_cadai_progress({
        **_load_cadai_progress(),
        'keyword': keyword,
        'current_page': page,
        'next_page': page,
        'next_index': 0,
        'limit': limit,
        'last_search_url': base_url,
        'search_method': 'form_interaction',
        'updated_at': datetime.now(timezone.utc).isoformat(),
    })

    status = f'✅ 找到 {wait_data.get("photo_count", 0)} 个结果' if results_found else '⚠️ 未找到结果'
    return ActionResult(
        extracted_content=(
            f'{status}\n'
            f'- keyword: {keyword}\n'
            f'- page: {page}\n'
            f'- limit: {limit}\n'
            f'- search_action: {json_module.dumps(search_data, ensure_ascii=False)}\n'
            f'- wait_result: {json_module.dumps(wait_data, ensure_ascii=False)}'
        ),
        include_in_memory=True,
        long_term_memory=f'CADAI 搜索执行: keyword={keyword}, page={page}, results={"found" if results_found else "none"}',
    )
