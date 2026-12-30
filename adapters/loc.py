"""
Library of Congress (loc.gov) 站点适配器.

基于真实 HTML 源码编写 (loc/source_html/):
- source2.html  → 搜索结果页结构
- item.html     → Item 详情页结构

关键发现:
1. 搜索结果在 <ul class="search-results list-view"> <li class="item"> 中
2. 详情页有 analytics.item JS 对象，包含所有图片 URL + 完整元数据
3. 图片下载链接在 <select id="select-resource0"> 的 <option value="..."> 中
4. 优先 TIFF；没有 TIFF 时按下载选项标注大小选择最大版本
"""
from __future__ import annotations

import asyncio
import json as json_module
import re
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from adapters.base import ItemImageResolution, SearchPageResult, SiteAdapter
from pydantic import BaseModel


class LOCImageOption(BaseModel):
    """A published download variant and its advertised format/size."""

    url: str
    format: str = ''
    label: str = ''


def select_preferred_image(image_urls: list[str], options: list[LOCImageOption]) -> list[str]:
    """Select one variant: TIFF first, then largest advertised byte size."""
    by_url = {option.url: option for option in options}
    urls = [url for url in dict.fromkeys([*by_url, *image_urls])
            if urlparse(url).scheme in {'http', 'https'}
            and (re.search(r'\.(tiff?|jpe?g|png|gif|webp|jp2|bmp)$', urlparse(url).path, re.I)
                 or by_url.get(url, LOCImageOption(url=url)).format.upper().strip()
                 in {'TIFF', 'TIF', 'JPEG', 'JPG', 'PNG', 'GIF', 'WEBP', 'JP2', 'BMP'})
            and '/static/images/' not in urlparse(url).path
            and not re.search(r'_150px\.|t\.gif$', urlparse(url).path, re.I)]

    def rank(url: str) -> tuple[bool, float, int]:
        option = by_url.get(url, LOCImageOption(url=url))
        path = urlparse(url).path.lower()
        tiff = path.endswith(('.tif', '.tiff')) or option.format.strip().upper() in {'TIF', 'TIFF'}
        match = re.search(r'([\d,.]+)\s*(GB|MB|KB|BYTES|B)\b', option.label, re.I)
        size = float(match[1].replace(',', '')) * {
            'GB': 1024 ** 3, 'MB': 1024 ** 2, 'KB': 1024, 'BYTES': 1, 'B': 1,
        }[match[2].upper()] if match else -1
        # No advertised sizes: retain LOC's known large-JPEG preference.
        fallback = 2 if path.endswith('v.jpg') else 1 if path.endswith('r.jpg') else 0
        return tiff, size, fallback

    return [max(urls, key=rank)] if urls else []


# ---------------------------------------------------------------------------
# 搜索结果页 JS 提取脚本
# ---------------------------------------------------------------------------

_LOC_SEARCH_EXTRACT_JS = r'''
(function() {
    try {
        const items = [];
        const seen = new Set();
        const clean = (v) => String(v || '').replace(/\s+/g, ' ').trim();

        // <ul class="search-results list-view"> <li class="item">
        for (const li of document.querySelectorAll('ul.search-results li.item')) {
            // 详情页链接
            const linkA = li.querySelector('figure a, .item-description-title a');
            if (!linkA) continue;
            const href = linkA.href || linkA.getAttribute('href') || '';
            let url;
            try { url = new URL(href, window.location.href).href; } catch(_) { continue; }

            // 只接受 /item/ 开头的详情页链接,跳过 /collections/ 等导航/推荐链接
            const m = url.match(/\/item\/([^/]+)\/?/);
            if (!m) continue;
            const id = m[1];
            if (seen.has(id)) continue;
            seen.add(id);

            // 标题
            const titleEl = li.querySelector('.item-description-title');
            const title = clean(titleEl ? titleEl.textContent : '');

            // 描述摘要
            const absEl = li.querySelector('.item-description-abstract');
            const abstract = clean(absEl ? absEl.textContent : '');

            // 缩略图
            const imgEl = li.querySelector('figure img.iconic');
            const thumbnail = imgEl ? (imgEl.getAttribute('src') || '') : '';

            // 贡献者
            const contribEl = li.querySelector('.contributor span');
            const contributor = clean(contribEl ? contribEl.textContent : '');

            // 日期
            const dateEl = li.querySelector('.date span');
            const date = clean(dateEl ? dateEl.textContent : '');

            items.push({
                url,
                title,
                abstract,
                thumbnail,
                contributor,
                date,
            });
        }

        // 总结果数: "Results: 1-25 of 130."
        const summaryEl = document.getElementById('pagination-summary');
        let total_found = items.length;
        if (summaryEl) {
            const sm = (summaryEl.textContent || '').match(/of\s+(\d+)/);
            if (sm) total_found = parseInt(sm[1], 10);
        }

        return {
            success: true,
            page_url: window.location.href,
            page_title: document.title,
            ready_state: document.readyState,
            body_excerpt: (document.body?.innerText || '').slice(0, 1500),
            total_found,
            body_text_length: (document.body && document.body.innerText || '').trim().length,
            anchor_count: document.querySelectorAll('a').length,
            collection_link_count: document.querySelectorAll('a[href*="/item/"]').length,
            items: items.slice(__START__, __END__),
        };
    } catch (error) {
        return {success: false, error: error.message, stack: error.stack};
    }
})()
'''


def _build_search_extract_js(start_index: int, max_items: int) -> str:
    return (
        _LOC_SEARCH_EXTRACT_JS
        .replace('__START__', json_module.dumps(start_index))
        .replace('__END__', json_module.dumps(start_index + max_items))
    )


# ---------------------------------------------------------------------------
# 详情页图片 + 元数据 JS 提取
# ---------------------------------------------------------------------------

_LOC_ITEM_EXTRACT_JS = r'''
(function() {
    try {
        const result = {
            image_urls: [],
            title: '',
            metadata: '',
        };

        // ===== 策略1: analytics.item (最完整) =====
        let analyticsData = null;
        try {
            if (analytics && analytics.item) {
                analyticsData = analytics.item;
            }
        } catch(_) {}

        if (analyticsData) {
            const itemData = analyticsData.item || {};

            // 标题
            result.title = itemData.title || analyticsData.title || '';

            // 图片 URL — 按优先级排列 (大图 v.jpg 优先)
            // analytics.item.image_url 数组从低分辨率到高分辨率
            const imgUrls = analyticsData.image_url || [];
            for (const u of imgUrls) {
                if (typeof u === 'string' && u.indexOf('150px') === -1 && u.indexOf('t.gif') === -1) {
                    result.image_urls.push(u);
                }
            }
            // 确保 v.jpg (大图) 在列表最前面
            const vIdx = result.image_urls.findIndex(u => u.indexOf('v.jpg') !== -1);
            if (vIdx > 0) {
                const vUrl = result.image_urls.splice(vIdx, 1)[0];
                result.image_urls.unshift(vUrl);
            }

            // 元数据 — 尽可能提取所有文字信息
            const arrJoin = (arr, key) => {
                if (!Array.isArray(arr) || !arr.length) return '';
                return arr.map(s => String(s || '').trim()).filter(Boolean).join(', ');
            };
            const arrJoinNotes = (arr) => {
                if (!Array.isArray(arr) || !arr.length) return '';
                return arr.map(s => String(s || '').trim()).filter(Boolean).join(' | ');
            };
            const parts = [];
            if (result.title) parts.push('标题: ' + result.title);
            if (itemData.date) parts.push('日期: ' + itemData.date);
            if (itemData.created_published) parts.push('出版: ' + itemData.created_published);
            if (itemData.creators && itemData.creators.length) {
                const names = itemData.creators.map(c => c.title + (c.role ? ' (' + c.role + ')' : '')).join(', ');
                parts.push('创作者: ' + names);
            }
            const contribNames = arrJoin(analyticsData.contributor_names || itemData.contributor_names, 'contributor');
            if (contribNames && !parts.some(p => p.startsWith('创作者:'))) parts.push('贡献者: ' + contribNames);
            if (itemData.source_collection) parts.push('来源: ' + itemData.source_collection);
            if (itemData.part_of) parts.push('所属: ' + itemData.part_of);
            if (itemData.genre && itemData.genre.length) parts.push('类型: ' + itemData.genre.join(', '));
            if (itemData.medium && itemData.medium.length) parts.push('媒介: ' + itemData.medium.join(', '));
            const fmt = arrJoin(analyticsData.format_headings || itemData.format_headings, 'format');
            if (fmt) parts.push('格式: ' + fmt);
            const desc = arrJoinNotes(analyticsData.description || itemData.description);
            if (desc) parts.push('描述: ' + desc);
            if (itemData.call_number) parts.push('馆藏号: ' + itemData.call_number);
            if (itemData.control_number || analyticsData.library_of_congress_control_number) {
                parts.push('控制号: ' + (itemData.control_number || analyticsData.library_of_congress_control_number));
            }
            if (itemData.reproduction_number) parts.push('复制编号: ' + itemData.reproduction_number);
            const digId = arrJoin(itemData.digital_id || analyticsData.digital_id, 'digital');
            if (digId) parts.push('数字编号: ' + digId);
            if (itemData.repository) parts.push('仓库: ' + itemData.repository);
            const lang = arrJoin(itemData.language || analyticsData.language, 'lang');
            if (lang) parts.push('语言: ' + lang);
            const notes = arrJoinNotes(itemData.notes || analyticsData.notes);
            if (notes) parts.push('注释: ' + notes);
            if (itemData.rights_advisory) parts.push('版权: ' + itemData.rights_advisory);
            result.metadata = parts.join('; ');
        }

        // ===== 策略2: <select id="select-resource0"> =====
        const opts = document.querySelectorAll('#select-resource0 option[value]');
        result.download_options = [];
        for (const opt of opts) {
            const val = opt.getAttribute('value') || '';
            if (val && val.indexOf('150px') === -1) {
                const url = new URL(val, location.href).href;
                const format = opt.getAttribute('data-file-download') || '';
                if (!/\.(tiff?|jpe?g|png|gif|webp|jp2|bmp)(?:[?#]|$)/i.test(url) &&
                    !/^(TIFF?|JPEG|JPG|PNG|GIF|WEBP|JP2|JPEG2000|BMP)$/i.test(format.trim())) continue;
                result.image_urls.push(url);
                result.download_options.push({url, format, label: opt.textContent.trim()});
            }
        }

        // 标题从 <h1> 或 <cite> 提取
        const citeEl = document.querySelector('#item-title cite');
        if (citeEl) result.title = citeEl.textContent.trim();

        // ===== 策略3: <link rel='alternate' type='image/...'> =====
        if (result.image_urls.length === 0) {
            const links = document.querySelectorAll("link[rel='alternate'][type^='image/']");
            for (const link of links) {
                const href = link.getAttribute('href') || '';
                if (href && href.indexOf('150px') === -1) {
                    result.image_urls.push(href);
                }
            }
        }

        return result;
    } catch (error) {
        return {success: false, error: error.message, image_urls: [], title: '', metadata: ''};
    }
})()
'''


# ---------------------------------------------------------------------------
# LOCAdapter
# ---------------------------------------------------------------------------

class LOCAdapter(SiteAdapter):
    """loc.gov Photos 搜索的 SiteAdapter 实现."""

    site_id = 'loc'

    def default_host_suffixes(self) -> list[str]:
        return ['loc.gov', 'tile.loc.gov', 'cdn.loc.gov']

    def evidence_template(self, keyword: str) -> str:
        return (
            f'LOC (loc.gov) search result for {keyword or "LOC photos"}; '
            'image URL resolved from analytics.item / download selector.'
        )

    def page_label(self) -> str:
        return 'LOC Photos'

    # ---------- URL ----------

    def build_search_url(self, keyword: str, page: int, limit: int) -> str:
        normalized = re.sub(r'\s+', ' ', str(keyword or '')).strip()
        try:
            page = max(1, int(page))
        except (TypeError, ValueError):
            page = 1
        try:
            limit = min(100, max(1, int(limit)))
        except (TypeError, ValueError):
            limit = 25
        return (
            f'https://www.loc.gov/photos/?q={quote(normalized)}'
            f'&sp={page}&c={limit}'
        )

    def is_results_url(self, url: str) -> bool:
        if not url:
            return False
        try:
            parsed = urlparse(url)
        except ValueError:
            return False
        host = (parsed.hostname or '').lower()
        path = (parsed.path or '').rstrip('/').lower()
        query = parse_qs(parsed.query)
        return (
            host == 'www.loc.gov'
            and path == '/photos'
            and 'q' in query
        )

    def parse_search_url(self, url: str) -> tuple[str, int, int]:
        parsed = urlparse(url or '')
        query = parse_qs(parsed.query)
        keyword = (query.get('q', [''])[0] or '').strip() or 'china buddhist'
        try:
            page = max(1, int((query.get('sp', ['1'])[0])))
        except ValueError:
            page = 1
        try:
            limit = min(100, max(1, int((query.get('c', ['25'])[0]))))
        except ValueError:
            limit = 25
        return keyword, page, limit

    # ---------- 行为 ----------

    async def extract_items(
        self,
        browser_session: Any,
        *,
        max_items: int,
        start_index: int,
    ) -> SearchPageResult:
        """从 LOC 搜索结果页提取 items.

        HTML 结构:
        <ul class="search-results list-view">
          <li class="item">
            <figure><a href='/item/xxx/'>...</a></figure>
            <div class='description'>
              <span class='item-description-title'><a>Chinese Buddhist Temple</a></span>
              <span class='item-description-abstract'>1 negative : glass</span>
              <ul>
                <li class='contributor'><strong>Contributor:</strong> Bain News Service</li>
                <li class='date'><strong>Date:</strong> 1910-01-01</li>
              </ul>
        """
        js_code = _build_search_extract_js(start_index, max_items)
        cdp_session = await browser_session.get_or_create_cdp_session()
        result = await cdp_session.cdp_client.send.Runtime.evaluate(
            params={
                'expression': js_code,
                'returnByValue': True,
                'awaitPromise': True,
            },
            session_id=cdp_session.session_id,
        )
        if result.get('exceptionDetails'):
            exc = result['exceptionDetails']
            detail = (
                (exc.get('exception') or {}).get('description')
                or exc.get('text')
                or 'LOC 搜索结果提取失败'
            )
            raise RuntimeError(detail)

        data = result.get('result', {}).get('value') or {}
        if not data.get('success'):
            raise RuntimeError(data.get('error', 'LOC 搜索结果提取失败'))

        items = [it for it in (data.get('items') or []) if isinstance(it, dict)]
        return SearchPageResult(
            items=items,
            page_url=str(data.get('page_url') or ''),
            total_found=int(data.get('total_found') or 0),
            body_text_length=int(data.get('body_text_length') or 0),
            anchor_count=int(data.get('anchor_count') or 0),
            collection_link_count=int(data.get('collection_link_count') or 0),
            debug={key: data.get(key) or '' for key in ('page_title', 'ready_state', 'body_excerpt')},
        )

    async def resolve_item_image_urls(
        self,
        browser_session: Any,
        item: dict,
    ) -> ItemImageResolution:
        """从 LOC 详情页解析图片 URL + 元数据.

        目标:优先 TIFF，否则选择下载选项中标注大小最大的图片版本。

        三种策略:
        1. analytics.item JS 对象 (最完整,含所有分辨率 + 元数据)
        2. <select id="select-resource0"> 中的 <option value="...">
        3. 从缩略图 URL 推导大图 (thumb _150px.jpg → v.jpg)
        """
        page_url = str(item.get('url') or '')

        # 导航到详情页
        cdp_session = await browser_session.get_or_create_cdp_session()
        try:
            await cdp_session.cdp_client.send.Page.navigate(
                params={'url': page_url},
                session_id=cdp_session.session_id,
            )
        except Exception:
            pass
        # 等待页面加载 (LOC 详情页通常较快)
        await asyncio.sleep(3)

        # 执行提取 JS
        result = await cdp_session.cdp_client.send.Runtime.evaluate(
            params={
                'expression': _LOC_ITEM_EXTRACT_JS,
                'returnByValue': True,
                'awaitPromise': True,
            },
            session_id=cdp_session.session_id,
        )

        if result.get('exceptionDetails'):
            exc = result['exceptionDetails']
            detail = (
                (exc.get('exception') or {}).get('description')
                or exc.get('text')
                or 'LOC 详情页图片解析失败'
            )
            # 回退:从缩略图推导
            return self._fallback_from_thumbnail(item)

        data = result.get('result', {}).get('value') or {}
        if not data or not data.get('image_urls'):
            return self._fallback_from_thumbnail(item)

        image_urls = list(dict.fromkeys(
            str(u) for u in data.get('image_urls', []) if str(u).strip()
        ))

        ordered = select_preferred_image(
            image_urls,
            [LOCImageOption.model_validate(option) for option in data.get('download_options', [])],
        )

        label = str(data.get('title') or item.get('title') or '')
        metadata = str(data.get('metadata') or '')

        return ItemImageResolution(
            image_urls=ordered,
            label=label,
            metadata=metadata,
            summary=f'LOC item: {label}; selection: TIFF first, otherwise largest advertised size',
        )

    def _fallback_from_thumbnail(self, item: dict) -> ItemImageResolution:
        """从缩略图 URL 推导大图 URL.

        LOC 图片 URL 命名规律:
        .../14586_150px.jpg  → 缩略图
        .../14586r.jpg       → 中图 640x465
        .../14586v.jpg       → 大图 1024x744  ← 目标
        .../14586u.tif       → TIFF 原始文件
        """
        thumb = str(item.get('thumbnail') or '')
        urls = []
        parsed = urlparse(thumb)
        if parsed.hostname == 'tile.loc.gov' and '/image-services/iiif/' in parsed.path:
            # IIIF filenames are not legacy P&P suffixes. Never rewrite default.jpg.
            urls.append(thumb)
        elif parsed.hostname == 'tile.loc.gov' and re.search(r'(?:_150px\.(?:jpg|jpeg|png)|\dt\.gif)$', parsed.path, re.I):
            # 去掉 _150px.jpg / _150px.jpeg 等后缀,得到 base
            base = re.sub(r'_150px\.\w+$', '', parsed._replace(query='', fragment='').geturl())
            base = re.sub(r't\.\w+$', '', base)  # also handle t.gif pattern
            # 优先 v.jpg 大图
            if thumb.endswith('.gif'):
                base_gif = re.sub(r't\.gif$', '', thumb)
                urls.append(base_gif + 'v.jpg')
            else:
                urls.append(base + 'v.jpg')
            urls.append(base + 'r.jpg')

        return ItemImageResolution(
            image_urls=select_preferred_image(urls, []),
            label=str(item.get('title') or ''),
            metadata='',
            summary=f'LOC item (fallback): {item.get("title", "")}',
        )
