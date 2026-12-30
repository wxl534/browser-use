"""
CADAL通用特藏平台 (tecang.cadal.edu.cn) 站点适配器.

基于真实 HTML 源码编写 (CADAI/source/):
- source1.html  → 搜索首页 (/index/list?listType=TitleList&sortWord=_score%3A1)
- source2.html  → 搜索结果页 (搜索 keyword=si 后的结果)
- item.html     → Item 详情页 (/collection/bookDetail/{collectionId}/{itemId}=?pdfKeyword=)

关键发现:
1. 搜索 URL: /index/list?listType=TitleList&sortWord=_score%3A1&keyword={kw}&pageNum={p}&pageSize={l}
2. 搜索结果在 div.title-list-content > div.list-item 中
3. 缩略图: <img class="view-img" src="photo_{id}_cover.jpg">
4. 标题: .title-box h3 span.title (完整文本在 title 属性中)
5. 元数据字段: .fieldvalue1 (责任者, 日期, 照片格式)
6. 总结果数: .el-pagination__total "共 769 条" 或 .list-header .left-text "769 条相关结果"
7. 默认每页 30 条
8. 详情页 /collection/bookDetail/{encryption}/{dbinfo}=?pdfKeyword=
9. 详情页图片: .img-content img (photo_{id}_cover.jpg)
10. 详情页元数据: .proList-item > .label-item + .content > .content-p
11. 网站是 Vue.js SPA，item 点击通过 Vue Router 导航，不是 <a href>
12. 图片 URL 模式: https://tecang.cadal.edu.cn/photo_{id}_cover.jpg
"""
from __future__ import annotations

import asyncio
import json as json_module
import re
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from adapters.base import ItemImageResolution, SearchPageResult, SiteAdapter


# ---------------------------------------------------------------------------
# 搜索结果页 JS 提取脚本
# ---------------------------------------------------------------------------

_CADAI_SEARCH_EXTRACT_JS = r'''
(function() {
    try {
        const items = [];
        const seen = new Set();
        const clean = (v) => String(v || '').replace(/\s+/g, ' ').trim();

        // ===== 调试信息 =====
        const debugInfo = {
            url: window.location.href,
            title: document.title,
            bodyLen: (document.body && document.body.innerText || '').trim().length,
        };

        // ===== 核心策略: 扫描所有 <img>，检查 src / currentSrc / data-src 中是否有 photo_ 模式 =====
        const allImgs = document.querySelectorAll('img');
        debugInfo.allImgCount = allImgs.length;

        // 收集所有可能的图片 src 模式用于调试
        const sampleSrcs = [];
        for (const imgEl of allImgs) {
            const src = imgEl.getAttribute('src') || '';
            const currentSrc = imgEl.currentSrc || imgEl.src || '';
            const dataSrc = imgEl.getAttribute('data-src') || '';
            // 检查所有可能的 src 属性
            const checkUrls = [src, currentSrc, dataSrc].filter(Boolean);
            for (const checkUrl of checkUrls) {
                const photoMatch = checkUrl.match(/photo_(\d+)_cover/);
                if (photoMatch) {
                    const id = photoMatch[1];
                    if (seen.has(id)) continue;
                    seen.add(id);

                    // 使用匹配到的 URL
                    const matchedSrc = checkUrl;

                    // 向上找到最近的卡片容器
                    const card = imgEl.closest('.list-item, .list-item-inside, .img-box, [class*="item"], [class*="card"], .content-box, .title-box');

                    // 标题提取
                    let title = '';
                    if (card) {
                        const titleSpan = card.querySelector('.title-box span.title, span.title');
                        if (titleSpan) {
                            title = titleSpan.getAttribute('title') || clean(titleSpan.textContent) || '';
                        }
                        if (!title) {
                            const tf = card.querySelector('.list-title');
                            if (tf) title = clean(tf.textContent);
                        }
                        if (!title) {
                            const h = card.querySelector('h3 span, h4 span, h5 span, h3, h4, h5');
                            if (h) title = clean(h.textContent);
                        }
                    }

                    // 如果 card 没找到标题，尝试从 img 的 alt/title 获取
                    if (!title) {
                        title = imgEl.getAttribute('alt') || imgEl.getAttribute('title') || '';
                        title = clean(title);
                    }

                    // 构造绝对 URL
                    let thumbnail = '';
                    if (matchedSrc) {
                        thumbnail = matchedSrc.startsWith('http') ? matchedSrc :
                            (matchedSrc.startsWith('/') ? 'https://tecang.cadal.edu.cn' + matchedSrc :
                             new URL(matchedSrc, window.location.href).href);
                    }

                    // 元数据
                    const metadataFields = [];
                    if (card) {
                        card.querySelectorAll('.fieldvalue1, .meta-item, [class*="meta"], [class*="field"], dl, dt, dd').forEach(function(el) {
                            const t = clean(el.textContent);
                            if (t && t.length > 2 && t.length < 200) metadataFields.push(t);
                        });
                    }

                    items.push({
                        id,
                        title: title,
                        thumbnail: thumbnail,
                        abstract: metadataFields.join('; '),
                        _photoId: id,
                    });
                    sampleSrcs.push(matchedSrc.substring(0, 80));
                    break; // 每个 img 只处理一次
                }
            }
        }

        // ===== 如果 photo_ 模式没找到，尝试扫描所有 img 找规律 =====
        if (items.length === 0) {
            debugInfo.fallbackSrcs = [];
            for (const imgEl of allImgs) {
                const src = imgEl.getAttribute('src') || imgEl.src || '';
                if (src && src.length > 10 && src.length < 2000 && !src.includes('data:image')) {
                    debugInfo.fallbackSrcs.push(src.substring(0, 120));
                }
            }
        }

        // ===== 总结果数 =====
        let total_found = items.length;

        // 策略1: .el-pagination__total "共 769 条"
        const paginationTotal = document.querySelector('.el-pagination__total');
        if (paginationTotal) {
            const m = (paginationTotal.textContent || '').match(/共\s*(\d+)/);
            if (m) total_found = parseInt(m[1], 10);
        }

        // 策略2: .list-header .left-text "769 条相关结果"
        if (total_found === items.length) {
            const leftText = document.querySelector('.list-header .left-text');
            if (leftText) {
                const m = (leftText.textContent || '').match(/(\d+)\s*条相关结果/);
                if (m) total_found = parseInt(m[1], 10);
            }
        }

        // 策略3: [total] 属性
        if (total_found === items.length) {
            const totalEl = document.querySelector('[class*="title-list"][total]');
            if (totalEl) {
                const t = parseInt(totalEl.getAttribute('total'), 10);
                if (t > 0) total_found = t;
            }
        }

        // 策略4: body text 扫描
        if (total_found === items.length) {
            const bodyText = (document.body && document.body.innerText || '');
            const m4 = bodyText.match(/共\s*(\d+)\s*条/);
            if (m4) total_found = parseInt(m4[1], 10);
        }

        // 调试信息
        debugInfo.listItemCount = document.querySelectorAll('div.list-item').length;
        debugInfo.photoImgCount = document.querySelectorAll('img[src*="photo_"]').length;
        debugInfo.sampleSrcs = sampleSrcs.slice(0, 5);

        return {
            success: true,
            page_url: window.location.href,
            page_title: document.title,
            total_found,
            body_text_length: debugInfo.bodyLen,
            anchor_count: document.querySelectorAll('a').length,
            collection_link_count: items.length,
            debug: debugInfo,
            items: items.slice(__START__, __END__),
        };
    } catch (error) {
        return {success: false, error: error.message, stack: error.stack};
    }
})()
'''


def _build_search_extract_js(start_index: int, max_items: int) -> str:
    return (
        _CADAI_SEARCH_EXTRACT_JS
        .replace('__START__', json_module.dumps(start_index))
        .replace('__END__', json_module.dumps(start_index + max_items))
    )


# ---------------------------------------------------------------------------
# 详情页图片 + 元数据 JS 提取
# ---------------------------------------------------------------------------

_CADAI_ITEM_EXTRACT_JS = r'''
(function() {
    try {
        const result = {
            image_urls: [],
            title: '',
            metadata: '',
            description: '',
        };

        // ===== 图片 URL 提取 =====
        // 详情页封面图: <img src="photo_{id}_cover.jpg">
        const coverImg = document.querySelector('.img-content img');
        if (coverImg) {
            const src = coverImg.getAttribute('src') || '';
            if (src) {
                const fullUrl = src.startsWith('http') ? src :
                    (src.startsWith('/') ? 'https://tecang.cadal.edu.cn' + src :
                     new URL(src, window.location.href).href);
                result.image_urls.push(fullUrl);
            }
        }

        // 查找所有图片
        const allImgs = document.querySelectorAll('img[src*="photo_"]');
        allImgs.forEach(function(img) {
            const src = img.getAttribute('src') || '';
            if (src && src.includes('photo_')) {
                const fullUrl = src.startsWith('http') ? src :
                    (src.startsWith('/') ? 'https://tecang.cadal.edu.cn' + src :
                     new URL(src, window.location.href).href);
                // 去重添加
                if (result.image_urls.indexOf(fullUrl) === -1) {
                    result.image_urls.push(fullUrl);
                }
            }
        });

        // ===== 元数据提取 =====
        // 标题: .bookTitle span
        const titleEl = document.querySelector('.bookTitle span');
        result.title = titleEl ? titleEl.textContent.trim() : '';

        // 从 .proList li.proList-item 提取字段
        const metadataParts = [];
        const proList = document.querySelectorAll('.proList-item');
        const data = {};
        proList.forEach(function(item) {
            const labelEl = item.querySelector('.label-item');
            const contentEl = item.querySelector('.content-p');
            if (labelEl && contentEl) {
                const label = labelEl.textContent.replace(/[:：]$/, '').trim();
                const value = contentEl.textContent.replace(/\s+/g, ' ').trim();
                data[label] = value;
                if (value) {
                    metadataParts.push(label + ': ' + value);
                }
            }
        });

        // 构建 metadata 字符串
        const orderedParts = [];
        if (result.title) orderedParts.push('标题: ' + result.title);
        if (data['责任者']) orderedParts.push('责任者: ' + data['责任者']);
        if (data['年份']) orderedParts.push('年份: ' + data['年份']);
        if (data['空间范围']) orderedParts.push('空间范围: ' + data['空间范围']);
        if (data['主题词']) orderedParts.push('主题词: ' + data['主题词']);
        if (data['照片尺寸']) orderedParts.push('照片尺寸: ' + data['照片尺寸']);
        if (data['照片格式']) orderedParts.push('照片格式: ' + data['照片格式']);
        if (data['来源']) orderedParts.push('来源: ' + data['来源']);
        if (data['权限']) orderedParts.push('权限: ' + data['权限']);
        // 添加任何其他字段
        Object.keys(data).forEach(function(key) {
            if (!['责任者', '年份', '空间范围', '主题词', '照片尺寸', '照片格式', '来源', '权限'].includes(key)) {
                orderedParts.push(key + ': ' + data[key]);
            }
        });

        result.metadata = orderedParts.join('; ');

        // 描述 - 从主题词或其他字段构建简短描述
        const descParts = [];
        if (data['主题词']) descParts.push(data['主题词']);
        if (data['空间范围']) descParts.push(data['空间范围']);
        result.description = descParts.join('; ');

        return result;
    } catch (error) {
        return {success: false, error: error.message, image_urls: [], title: '', metadata: ''};
    }
})()
'''


# ---------------------------------------------------------------------------
# CADAIAdapter
# ---------------------------------------------------------------------------

class CADAIAdapter(SiteAdapter):
    """tecang.cadal.edu.cn CADAL通用特藏平台 的 SiteAdapter 实现."""

    site_id = 'cadai'

    def default_host_suffixes(self) -> list[str]:
        return ['cadal.edu.cn']

    def evidence_template(self, keyword: str) -> str:
        return (
            f'CADAI (tecang.cadal.edu.cn) search result for {keyword or "CADAL special collection"}; '
            'image URL resolved from detail page cover image DOM.'
        )

    def page_label(self) -> str:
        return 'CADAI CADAL'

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
            limit = 30
        return (
            f'https://tecang.cadal.edu.cn/index/list?'
            f'listType=TitleList&sortWord=_score%3A1'
            f'&keyword={quote(normalized)}'
            f'&pageNum={page}'
            f'&pageSize={limit}'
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
            host == 'tecang.cadal.edu.cn'
            and path in {'/index/list', '/index/list.html'}
            and ('listType' in query or 'keyword' in query)
        )

    def parse_search_url(self, url: str) -> tuple[str, int, int]:
        parsed = urlparse(url or '')
        query = parse_qs(parsed.query)
        keyword = (query.get('keyword', [''])[0] or '').strip() or 'si'
        try:
            page = max(1, int((query.get('pageNum', ['1'])[0])))
        except ValueError:
            page = 1
        try:
            limit = min(100, max(1, int((query.get('pageSize', ['30'])[0]))))
        except ValueError:
            limit = 30
        return keyword, page, limit

    # ---------- 行为 ----------

    async def extract_items(
        self,
        browser_session: Any,
        *,
        max_items: int,
        start_index: int,
    ) -> SearchPageResult:
        """从 CADAI 搜索结果页提取 items.

        HTML 结构:
        <div class="list-item">
          <div class="list-item-inside">
            <img class="view-img" src="photo_{id}_cover.jpg">
            <span class="list-title">Title</span>
            <div class="list-content">...</div>
          </div>
        </div>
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
                or 'CADAI 搜索结果提取失败'
            )
            raise RuntimeError(detail)

        data = result.get('result', {}).get('value') or {}
        if not data.get('success'):
            raise RuntimeError(data.get('error', 'CADAI 搜索结果提取失败'))

        items = [it for it in (data.get('items') or []) if isinstance(it, dict)]
        return SearchPageResult(
            items=items,
            page_url=str(data.get('page_url') or ''),
            total_found=int(data.get('total_found') or 0),
            body_text_length=int(data.get('body_text_length') or 0),
            anchor_count=int(data.get('anchor_count') or 0),
            collection_link_count=int(data.get('collection_link_count') or 0),
            debug={'page_title': data.get('page_title') or ''},
        )

    async def resolve_item_image_urls(
        self,
        browser_session: Any,
        item: dict,
    ) -> ItemImageResolution:
        """从 CADAI 详情页解析图片 URL + 元数据.

        目标: 下载封面图 photo_{id}_cover.jpg.

        策略:
        1. 直接从缩略图 URL 获取封面图（搜索结果页已有封面图 URL）
        2. 导航到详情页提取封面图和完整元数据
        """
        photo_id = str(item.get('_photoId') or item.get('id') or '')

        # 策略1: 如果已有 thumbnail URL，直接使用
        thumb = str(item.get('thumbnail') or '')
        if thumb and 'photo_' in thumb:
            # 清理本地文件引用，构造真实 URL
            # 从保存的 HTML 中 src 可能是相对路径，需要还原为真实 URL
            image_url = thumb
            if 'CADAL通用特藏平台' in image_url or 'item_files' in image_url:
                # 从本地保存路径还原
                image_url = f'https://tecang.cadal.edu.cn/photo_{photo_id}_cover.jpg'

            label = str(item.get('title') or '')
            metadata_parts = []
            if label:
                metadata_parts.append('标题: ' + label)
            abstract = str(item.get('abstract') or '')
            if abstract:
                metadata_parts.append(abstract)

            return ItemImageResolution(
                image_urls=[image_url],
                label=label,
                metadata='; '.join(metadata_parts),
                summary=f'CADAI item: {label}',
            )

        # 策略2: 从 photo_id 构造 URL
        if photo_id:
            image_url = f'https://tecang.cadal.edu.cn/photo_{photo_id}_cover.jpg'
            return ItemImageResolution(
                image_urls=[image_url],
                label=str(item.get('title') or ''),
                metadata='',
                summary=f'CADAI item (from photo ID): {item.get("title", "")}',
            )

        # 策略3: 导航到详情页
        page_url = str(item.get('url') or '')
        if page_url:
            cdp_session = await browser_session.get_or_create_cdp_session()
            try:
                await cdp_session.cdp_client.send.Page.navigate(
                    params={'url': page_url},
                    session_id=cdp_session.session_id,
                )
            except Exception:
                pass
            await asyncio.sleep(3)

            result = await cdp_session.cdp_client.send.Runtime.evaluate(
                params={
                    'expression': _CADAI_ITEM_EXTRACT_JS,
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
                    or 'CADAI 详情页图片解析失败'
                )
                return ItemImageResolution(
                    image_urls=[],
                    label=str(item.get('title') or ''),
                    metadata='',
                    summary=f'CADAI item (error): {detail}',
                )

            data = result.get('result', {}).get('value') or {}
            if data and data.get('image_urls'):
                image_urls = list(dict.fromkeys(
                    str(u) for u in data.get('image_urls', []) if str(u).strip()
                ))
                return ItemImageResolution(
                    image_urls=image_urls,
                    label=str(data.get('title') or item.get('title') or ''),
                    metadata=str(data.get('metadata') or ''),
                    summary=f'CADAI item: {data.get("title", "")}',
                )

        return ItemImageResolution(
            image_urls=[],
            label=str(item.get('title') or ''),
            metadata='',
            summary=f'CADAI item (no image found): {item.get("title", "")}',
        )
