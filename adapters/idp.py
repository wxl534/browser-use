"""
International Dunhuang Programme (idp.bl.uk) 适配器.

把原先散落在 ``tools_registry.py`` 里的 IDP 特定 URL / DOM / IIIF manifest
逻辑收拢到本文件.``core.batch_download`` 调度器在运行时只跟
``IDPAdapter`` 的方法打交道,不再硬编码 IDP.
"""
from __future__ import annotations

import asyncio
import json as json_module
import os
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from adapters.base import ItemImageResolution, SearchPageResult
from adapters.iiif import IIIFAdapter, fetch_iiif_manifest_in_browser


_IDP_SEARCH_EXTRACT_JS_TEMPLATE = r'''
(function() {
    try {
        const seen = new Set();
        const items = [];
        const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
        for (const link of document.querySelectorAll('a[href*="/collection/"]')) {
            const href = link.href || link.getAttribute('href') || '';
            let url;
            try {
                url = new URL(href, window.location.href).href;
            } catch (_) {
                continue;
            }
            const match = url.match(/\/collection\/([A-Fa-f0-9]{24,64})\/?/);
            if (!match) continue;
            const id = match[1].toUpperCase();
            if (seen.has(id)) continue;
            seen.add(id);
            const container = link.closest('article, li, .card, .result, .collection-item, div') || link;
            const title = clean(
                link.getAttribute('title') ||
                link.textContent ||
                (container && container.textContent) ||
                id
            );
            items.push({
                id,
                url: `https://idp.bl.uk/collection/${id}/`,
                title,
                manifest_url: `https://data.idp.bl.uk/iiif/3/manifest/${id}`,
            });
        }
        return {
            success: true,
            page_url: window.location.href,
            page_title: document.title,
            total_found: items.length,
            body_text_length: (document.body && document.body.innerText || '').trim().length,
            anchor_count: document.querySelectorAll('a').length,
            // 一个藏品卡片通常包含多个 /collection/ 链接；这里必须使用
            // 去重后的真实 item 数量，否则 start_index 到达本页末尾时会被
            // 误判为“空页”，触发 [idp_empty_page]。
            collection_link_count: items.length,
            items: items.slice(__START__, __END__),
        };
    } catch (error) {
        return {success: false, error: error.message, stack: error.stack};
    }
})()
'''


def _build_search_extract_js(start_index: int, max_items: int) -> str:
    return (
        _IDP_SEARCH_EXTRACT_JS_TEMPLATE
        .replace('__START__', json_module.dumps(start_index))
        .replace('__END__', json_module.dumps(start_index + max_items))
    )


class IDPAdapter(IIIFAdapter):
    """idp.bl.uk 的 SiteAdapter 实现."""

    site_id = 'idp'

    def batch_item_cap(self, requested_max_items: int) -> int:
        """IDP 详情页解析较慢，默认把一批限制为 4 个，避免动作超过 240 秒。"""
        raw = os.environ.get(self.batch_item_cap_env_var, '').strip()
        if raw:
            try:
                configured = int(raw)
            except ValueError:
                configured = 4
            return min(requested_max_items, min(100, max(1, configured)))
        return min(requested_max_items, 4)

    # 兼容旧文件名:idp_progress.json / idp_page_progress.json / idp_empty_page_events.jsonl
    # 由基类按 site_id 自动生成.

    def default_host_suffixes(self) -> list[str]:
        return ['idp.bl.uk', 'data.idp.bl.uk', 'iiif.io']

    def evidence_template(self, keyword: str) -> str:
        return (
            f'IDP search result for {keyword or "IDP"}; '
            'image URL resolved from official IIIF manifest.'
        )

    # ---------- URL ----------

    def build_search_url(self, keyword: str, page: int, limit: int) -> str:
        normalized_keyword = re.sub(r'\s+', ' ', str(keyword or '')).strip() or 'china temple'
        try:
            page = max(1, int(page))
        except (TypeError, ValueError):
            page = 1
        try:
            limit = min(100, max(1, int(limit)))
        except (TypeError, ValueError):
            limit = 50
        return 'https://idp.bl.uk/collection/?' + urlencode({
            'term': normalized_keyword,
            'limit': limit,
            'page': page,
        })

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
        return host == 'idp.bl.uk' and path in {'/collection', ''} and 'term' in query

    def parse_search_url(self, url: str) -> tuple[str, int, int]:
        parsed = urlparse(url or '')
        query = parse_qs(parsed.query)
        keyword = (query.get('term') or ['china temple'])[0] or 'china temple'
        try:
            page = max(1, int((query.get('page') or ['1'])[0]))
        except ValueError:
            page = 1
        try:
            limit = min(max(1, int((query.get('limit') or ['50'])[0])), 100)
        except ValueError:
            limit = 50
        return keyword, page, limit

    # ---------- 行为 ----------

    def image_identity(self, image_url: str) -> str:
        parsed = urlparse(image_url)
        if parsed.hostname == 'data.idp.bl.uk':
            match = re.search(r'/image/iiif/\d/([A-Fa-f0-9]{24,64})(?:/|$)', parsed.path)
            if not match and '/mediaLib/' in parsed.path:
                match = re.search(r'(?:/|_)([A-Fa-f0-9]{24,64})\.[a-zA-Z]+$', parsed.path)
            if match:
                return 'idp-image:' + match[1].upper()
        return image_url

    def unique_image_urls(self, urls: list[str]) -> list[str]:
        # Prefer the full IIIF image over its mediaLib/thumbnail representation.
        ordered = sorted(urls, key=lambda url: 0 if '/full/max/' in url else 1)
        seen: set[str] = set()
        result: list[str] = []
        for url in ordered:
            key = self.image_identity(url)
            if key not in seen:
                seen.add(key)
                result.append(url)
        return result

    async def extract_items(
        self,
        browser_session: Any,
        *,
        max_items: int,
        start_index: int,
    ) -> SearchPageResult:
        js_code = _build_search_extract_js(start_index, max_items)
        cdp_session = await browser_session.get_or_create_cdp_session()
        result = await cdp_session.cdp_client.send.Runtime.evaluate(
            params={'expression': js_code, 'returnByValue': True, 'awaitPromise': True},
            session_id=cdp_session.session_id,
        )
        if result.get('exceptionDetails'):
            exc_details = result['exceptionDetails']
            detail = (
                (exc_details.get('exception') or {}).get('description')
                or exc_details.get('text')
                or 'IDP 搜索结果提取失败'
            )
            raise RuntimeError(detail)
        data = result.get('result', {}).get('value') or {}
        if not data.get('success'):
            raise RuntimeError(data.get('error', 'IDP 搜索结果提取失败'))
        items = [item for item in data.get('items') or [] if isinstance(item, dict)]
        return SearchPageResult(
            items=items,
            page_url=str(data.get('page_url') or ''),
            total_found=int(data.get('total_found') or 0),
            body_text_length=int(data.get('body_text_length') or 0),
            anchor_count=int(data.get('anchor_count') or 0),
            collection_link_count=int(data.get('collection_link_count') or 0),
            debug={'page_title': data.get('page_title') or ''},
        )

    def manifest_url_for_item(self, item: dict) -> str:
        return str(item.get('manifest_url') or '')

    async def resolve_item_image_urls(self, browser_session: Any, item: dict) -> ItemImageResolution:
        """Manifest 404 时，从 IDP 条目详情页读取实际图片地址。"""
        manifest_url = (self.manifest_url_for_item(item) or '').strip()
        manifest_error = ''
        if manifest_url:
            try:
                manifest = await fetch_iiif_manifest_in_browser(browser_session, manifest_url)
                return ItemImageResolution(
                    image_urls=self.unique_image_urls([str(url) for url in manifest.get('image_urls') or [] if url]),
                    label=str(manifest.get('label') or item.get('title') or item.get('id') or '').strip(),
                    metadata=str(manifest.get('metadata') or '').strip(),
                    summary=str(manifest.get('summary') or '').strip(),
                )
            except Exception as exc:
                manifest_error = str(exc)

        detail_url = str(item.get('url') or '').strip()
        if not detail_url:
            raise RuntimeError(f'IDP manifest 解析失败：{manifest_error}')
        cdp_session = await browser_session.get_or_create_cdp_session()
        detail_js = r'''(async function(detailUrl) {
            const urls = new Set();
            const manifests = new Set();
            const add = (raw) => {
                if (!raw || !/^https?:\/\//i.test(raw)) return;
                let url = raw.replace(/[),}\]]+$/, '');
                if (/\/image\/iiif\/3\/[^/]+$/i.test(new URL(url).pathname)) {
                    url = url.replace(/\/$/, '') + '/full/max/0/default.jpg';
                }
                if (/data\.idp\.bl\.uk\/image\/iiif\//i.test(url) || /data\.idp\.bl\.uk\/mediaLib\//i.test(url)) {
                    urls.add(url);
                }
            };
            try {
                let lastError = '';
                for (let attempt = 1; attempt <= 3; attempt++) {
                    try {
                        const response = await fetch(detailUrl, {credentials: 'include', cache: 'no-store'});
                        if (!response.ok) {
                            lastError = `HTTP ${response.status}: ${response.statusText}`;
                        } else {
                            const html = await response.text();
                            for (const raw of html.match(/https?:\/\/data\.idp\.bl\.uk\/[^"'<>\s]+/gi) || []) {
                                const value = raw.replace(/\\u0026/g, '&').replace(/\\\//g, '/');
                                if (/\/manifest/i.test(value)) manifests.add(value);
                                add(value);
                            }
                            return {success: true, image_urls: [...urls], manifest_urls: [...manifests]};
                        }
                    } catch (error) {
                        lastError = error.message || String(error);
                    }
                    await new Promise(resolve => setTimeout(resolve, 700 * attempt));
                }
                return {success: false, error: lastError || '详情页请求失败'};
            } catch (error) {
                return {success: false, error: error.message};
            }
        })(__DETAIL_URL__)'''.replace('__DETAIL_URL__', json_module.dumps(detail_url, ensure_ascii=False));
        result = await cdp_session.cdp_client.send.Runtime.evaluate(
            params={'expression': detail_js, 'returnByValue': True, 'awaitPromise': True},
            session_id=cdp_session.session_id,
        )
        data = result.get('result', {}).get('value') or {}
        if not data.get('success'):
            raise RuntimeError(f'IDP manifest 解析失败：{manifest_error}；详情页解析失败：{data.get("error", "未知错误")}')
        image_urls = [str(url) for url in data.get('image_urls') or [] if url]
        for candidate in data.get('manifest_urls') or []:
            if image_urls:
                break
            try:
                manifest = await fetch_iiif_manifest_in_browser(browser_session, candidate)
            except Exception:
                continue
            image_urls = [str(url) for url in manifest.get('image_urls') or [] if url]
            if image_urls:
                return ItemImageResolution(
                    image_urls=self.unique_image_urls(image_urls),
                    label=str(manifest.get('label') or item.get('title') or item.get('id') or '').strip(),
                    metadata=str(manifest.get('metadata') or '').strip(),
                    summary=str(manifest.get('summary') or '').strip(),
                )
        if not image_urls:
            raise RuntimeError(f'IDP manifest 解析失败：{manifest_error}；详情页未找到官方图片 URL')
        return ItemImageResolution(
            image_urls=self.unique_image_urls(image_urls),
            label=str(item.get('title') or item.get('id') or '').strip(),
        )
