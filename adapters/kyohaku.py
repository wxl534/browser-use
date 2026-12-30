"""
Kyoto National Museum (knmdb.kyohaku.go.jp) 站点适配器.

基于真实 HTML 源码编写 (kyohaku.go/source/):
- source1.html  → 搜索首页 (knmdb.kyohaku.go.jp/eng/)
- source2.html  → 搜索结果页 (/eng/list.html?sf=si&s8=1&limit=50&pageNo=1)
- item.html     → Item 详情页 (/eng/250.html)

关键发现:
1. 搜索 URL: /eng/list.html?sf={keyword}&s8=1&limit={limit}&pageNo={page}
2. 搜索结果在 <div class="item" id="{id}"> 中
3. item 链接: <a href="./{id}.html"> (相对路径)
4. 缩略图: <img src="/art_images/{dir}/{file}_difile{N}-M.jpg">
5. 详情页有大图选择器:
   - 主图: <img src="...-L.jpg" id="_main_img">
   - 缩略图列表: <img src="...-S.jpg" data-i="...-L.jpg">
   - 隐藏 #_viewer div 包含所有大图 <img src="...-L.jpg">
6. 元数据在 <table> 内: Title, Designation, Artist, Category, Region, Period, Century, Year, Quantity, Materials, Dimensions
7. 描述在 .commentary .cmt p 中
8. 总结果数: <div class="count"><p>1-50 of 1,584</p></div>
9. 图片命名: -M.jpg(中图), -L.jpg(大图), -S.jpg(缩略图)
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

_KYO_SEARCH_EXTRACT_JS = r'''
(function() {
    try {
        const items = [];
        const seen = new Set();
        const clean = (v) => String(v || '').replace(/\s+/g, ' ').trim();

        // <div class="item" id="{id}">
        for (const item of document.querySelectorAll('div.result .item')) {
            const linkA = item.querySelector('.imgArea a, .ttl a');
            if (!linkA) continue;
            const href = linkA.href || linkA.getAttribute('href') || '';
            let url;
            try { url = new URL(href, window.location.href).href; } catch(_) { continue; }

            // 提取 item id: ./250.html → 250
            const m = url.match(/\/eng\/(\d+)\.html\/?/);
            if (!m) continue;
            const id = m[1];
            if (seen.has(id)) continue;
            seen.add(id);

            // 标题
            const titleEl = item.querySelector('.ttl a');
            const title = clean(titleEl ? titleEl.textContent : '');

            // 缩略图
            const imgEl = item.querySelector('.imgArea img');
            const thumbnail = imgEl ? (imgEl.getAttribute('src') || '') : '';

            // 艺术家
            const artistEl = item.querySelector('.name dd');
            const artist = clean(artistEl ? artistEl.textContent : '');

            // 博物馆编号
            const museumNoEl = item.querySelectorAll('dd')[1];
            const museumNo = clean(museumNoEl ? museumNoEl.textContent : '');

            // 地区
            const regionEl = item.querySelectorAll('dd')[2];
            const region = clean(regionEl ? regionEl.textContent : '');

            // 世纪/时期
            const centuryEl = item.querySelectorAll('dd')[3];
            const century = clean(centuryEl ? centuryEl.textContent : '');

            // 分类
            const categoryEl = item.querySelectorAll('dd')[4];
            const category = clean(categoryEl ? categoryEl.textContent : '');

            // 指定 (国宝/重要文化财等)
            const cateEl = item.querySelector('.cate span');
            const designation = clean(cateEl ? cateEl.textContent : '');

            items.push({
                id,
                url,
                title,
                thumbnail,
                artist,
                museum_no: museumNo,
                region,
                century,
                category,
                designation,
            });
        }

        // 总结果数: "1-50 of 1,584"
        const countEl = document.querySelector('.count p');
        let total_found = items.length;
        if (countEl) {
            const cm = (countEl.textContent || '').match(/of\s+([\d,]+)/);
            if (cm) total_found = parseInt(cm[1].replace(/,/g, ''), 10);
        }

        return {
            success: true,
            page_url: window.location.href,
            page_title: document.title,
            total_found,
            body_text_length: (document.body && document.body.innerText || '').trim().length,
            anchor_count: document.querySelectorAll('a').length,
            collection_link_count: document.querySelectorAll('div.result .item').length,
            items: items.slice(__START__, __END__),
        };
    } catch (error) {
        return {success: false, error: error.message, stack: error.stack};
    }
})()
'''


def _build_search_extract_js(start_index: int, max_items: int) -> str:
    return (
        _KYO_SEARCH_EXTRACT_JS
        .replace('__START__', json_module.dumps(start_index))
        .replace('__END__', json_module.dumps(start_index + max_items))
    )


# ---------------------------------------------------------------------------
# 详情页图片 + 元数据 JS 提取
# ---------------------------------------------------------------------------

_KYO_ITEM_EXTRACT_JS = r'''
(function() {
    try {
        const result = {
            image_urls: [],
            title: '',
            metadata: '',
            description: '',
        };

        // ===== 图片 URL 提取 =====
        // 策略1: 从 #_viewer 隐藏 div 中提取所有大图 (最完整)
        const viewer = document.getElementById('_viewer');
        if (viewer) {
            const viewerImgs = viewer.querySelectorAll('img[src]');
            for (const img of viewerImgs) {
                const src = img.getAttribute('src') || '';
                if (src && src.includes('-L.jpg')) {
                    // 构造完整 URL
                    const fullUrl = src.startsWith('http') ? src :
                        (src.startsWith('/') ? 'https://knmdb.kyohaku.go.jp' + src :
                         new URL(src, window.location.href).href);
                    result.image_urls.push(fullUrl);
                }
            }
        }

        // 策略2: 从缩略图 data-i 属性提取大图 URL
        if (result.image_urls.length === 0) {
            const thumbs = document.querySelectorAll('.thumbnail .item a');
            for (const a of thumbs) {
                const dataI = a.getAttribute('data-i');
                if (dataI) {
                    const img = a.querySelector('img');
                    if (img) {
                        const largeSrc = img.getAttribute('data-i') || '';
                        if (largeSrc) {
                            const fullUrl = largeSrc.startsWith('http') ? largeSrc :
                                (largeSrc.startsWith('/') ? 'https://knmdb.kyohaku.go.jp' + largeSrc :
                                 new URL(largeSrc, window.location.href).href);
                            result.image_urls.push(fullUrl);
                        }
                    }
                }
            }
        }

        // 策略3: 从主图 + 缩略图推导
        if (result.image_urls.length === 0) {
            const mainImg = document.getElementById('_main_img');
            if (mainImg) {
                const src = mainImg.getAttribute('src') || '';
                if (src) {
                    const fullUrl = src.startsWith('http') ? src :
                        (src.startsWith('/') ? 'https://knmdb.kyohaku.go.jp' + src :
                         new URL(src, window.location.href).href);
                    result.image_urls.push(fullUrl);
                }
            }
        }

        // 去重并保持顺序
        const seenUrls = new Set();
        result.image_urls = result.image_urls.filter(function(url) {
            if (seenUrls.has(url)) return false;
            seenUrls.add(url);
            return true;
        });

        // ===== 元数据提取 =====
        // 标题
        const titleEl = document.querySelector('.block.detail .ttl');
        result.title = titleEl ? titleEl.textContent.trim() : '';

        // 从 <table class="overview"> 提取字段
        const table = document.querySelector('.overview table');
        if (table) {
            const rows = table.querySelectorAll('tr');
            const data = {};
            for (const row of rows) {
                const th = row.querySelector('th');
                const td = row.querySelector('td');
                if (th && td) {
                    const key = th.textContent.trim();
                    const val = td.textContent.replace(/\s+/g, ' ').trim();
                    data[key] = val;
                }
            }
            result._tableData = data;
        }

        // 描述
        const descEl = document.querySelector('.commentary .cmt p');
        result.description = descEl ? descEl.textContent.trim() : '';

        // 地区+时期标注
        const attnEl = document.querySelector('.commentary .attn');
        result._attn = attnEl ? attnEl.textContent.trim() : '';

        // 构建 metadata 字符串
        const parts = [];
        if (result.title) parts.push('标题: ' + result.title);
        if (result._tableData) {
            const d = result._tableData;
            if (d['Designation']) parts.push('指定: ' + d['Designation']);
            if (d['Artist']) parts.push('艺术家: ' + d['Artist']);
            if (d['Category']) parts.push('分类: ' + d['Category']);
            if (d['Region']) parts.push('地区: ' + d['Region']);
            if (d['Period']) parts.push('时期: ' + d['Period']);
            if (d['Century']) parts.push('世纪: ' + d['Century']);
            if (d['Year']) parts.push('年份: ' + d['Year']);
            if (d['Quantity']) parts.push('数量: ' + d['Quantity']);
            if (d['Materials']) parts.push('材质: ' + d['Materials']);
            if (d['Dimensions']) parts.push('尺寸: ' + d['Dimensions']);
            if (d['Inscription by']) parts.push('题跋: ' + d['Inscription by']);
            if (d['Signature/Seals Etc']) parts.push('署名/印章: ' + d['Signature/Seals Etc']);
            if (d['Donor']) parts.push('捐赠者: ' + d['Donor']);
        }
        if (result._attn) parts.push('地区时期: ' + result._attn);
        if (result.description) parts.push('描述: ' + result.description);

        result.metadata = parts.join('; ');

        // 清理内部字段
        delete result._tableData;
        delete result._attn;

        return result;
    } catch (error) {
        return {success: false, error: error.message, image_urls: [], title: '', metadata: ''};
    }
})()
'''


# ---------------------------------------------------------------------------
# KyohakuAdapter
# ---------------------------------------------------------------------------

class KyohakuAdapter(SiteAdapter):
    """knmdb.kyohaku.go.jp KNM Collection Database 的 SiteAdapter 实现."""

    site_id = 'kyohaku'

    def default_host_suffixes(self) -> list[str]:
        return ['kyohaku.go.jp']

    def evidence_template(self, keyword: str) -> str:
        return (
            f'Kyohaku (knmdb.kyohaku.go.jp) search result for {keyword or "Kyohaku collection"}; '
            'image URL resolved from detail page viewer/thumbnail DOM.'
        )

    def page_label(self) -> str:
        return 'Kyohaku KNM'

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
            limit = 50
        return (
            f'https://knmdb.kyohaku.go.jp/eng/list.html?'
            f'sf={quote(normalized)}&s8=1&limit={limit}&pageNo={page}'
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
            host == 'knmdb.kyohaku.go.jp'
            and path in {'/eng/list', '/eng/list.html'}
            and 'sf' in query
        )

    def parse_search_url(self, url: str) -> tuple[str, int, int]:
        parsed = urlparse(url or '')
        query = parse_qs(parsed.query)
        keyword = (query.get('sf', [''])[0] or '').strip() or 'si'
        try:
            page = max(1, int((query.get('pageNo', ['1'])[0])))
        except ValueError:
            page = 1
        try:
            limit = min(100, max(1, int((query.get('limit', ['50'])[0]))))
        except ValueError:
            limit = 50
        return keyword, page, limit

    # ---------- 行为 ----------

    async def extract_items(
        self,
        browser_session: Any,
        *,
        max_items: int,
        start_index: int,
    ) -> SearchPageResult:
        """从 Kyohaku 搜索结果页提取 items.

        HTML 结构:
        <div class="result">
          <div class="item" id="250">
            <div class="imgArea"><a href="./250.html"><img src="/art_images/...-M.jpg"></a></div>
            <div class="txtArea">
              <h2 class="ttl"><a href="./250.html">Title</a></h2>
              <dl class="overview">
                <div class="name"><dt>Artist</dt><dd>...</dd></div>
                <div><dt>Museum No.</dt><dd>AK3</dd></div>
                <div><dt>Region</dt><dd>Japan</dd></div>
                <div><dt>Century</dt><dd>Edo</dd></div>
                <div><dt>Category</dt><dd>Painting(A)</dd></div>
              </dl>
            </div>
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
                or 'Kyohaku 搜索结果提取失败'
            )
            raise RuntimeError(detail)

        data = result.get('result', {}).get('value') or {}
        if not data.get('success'):
            raise RuntimeError(data.get('error', 'Kyohaku 搜索结果提取失败'))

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
        """从 Kyohaku 详情页解析图片 URL + 元数据.

        目标:下载大图 -L.jpg.

        三种策略:
        1. #_viewer 隐藏 div 中所有 <img src="...-L.jpg"> (最完整,含所有图片)
        2. 缩略图 .thumbnail .item a img[data-i="...-L.jpg"]
        3. 从缩略图 URL 推导大图 (-M.jpg → -L.jpg)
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
        # 等待页面加载
        await asyncio.sleep(3)

        # 执行提取 JS
        result = await cdp_session.cdp_client.send.Runtime.evaluate(
            params={
                'expression': _KYO_ITEM_EXTRACT_JS,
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
                or 'Kyohaku 详情页图片解析失败'
            )
            return self._fallback_from_thumbnail(item)

        data = result.get('result', {}).get('value') or {}
        if not data or not data.get('image_urls'):
            return self._fallback_from_thumbnail(item)

        image_urls = list(dict.fromkeys(
            str(u) for u in data.get('image_urls', []) if str(u).strip()
        ))

        label = str(data.get('title') or item.get('title') or '')
        metadata = str(data.get('metadata') or '')

        return ItemImageResolution(
            image_urls=image_urls,
            label=label,
            metadata=metadata,
            summary=f'Kyohaku KNM item: {label}',
        )

    def _fallback_from_thumbnail(self, item: dict) -> ItemImageResolution:
        """从缩略图 URL 推导大图 URL.

        Kyohaku 图片 URL 命名规律:
        .../204902_difile2-S.jpg  → 缩略图
        .../204902_difile2-M.jpg  → 中图 (搜索结果页显示)
        .../204902_difile2-L.jpg  → 大图  ← 目标
        """
        thumb = str(item.get('thumbnail') or '')
        urls = []
        if thumb and 'art_images' in thumb:
            # -M.jpg → -L.jpg (大图)
            large_url = re.sub(r'-[MS]\.jpg$', '-L.jpg', thumb, flags=re.IGNORECASE)
            urls.append(large_url)
            # 也保留中图作为备选
            medium_url = re.sub(r'-[LS]\.jpg$', '-M.jpg', thumb, flags=re.IGNORECASE)
            if medium_url != large_url:
                urls.append(medium_url)

        return ItemImageResolution(
            image_urls=urls,
            label=str(item.get('title') or ''),
            metadata='',
            summary=f'Kyohaku KNM item (fallback): {item.get("title", "")}',
        )
