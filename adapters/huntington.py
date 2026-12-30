"""Huntington Archive's public keyword catalogue, hosted by UChicago DSAL."""
import json
import re
from urllib.parse import parse_qs, urlencode, urlparse

from adapters.base import ItemImageResolution, SearchPageResult, SiteAdapter

ROOT = 'https://dsal.uchicago.edu/cgi-bin/huntington/'
SEARCH = ROOT + 'browse_hub.py'
DETAIL = ROOT + 'show_detail.py'
PAGE_SIZE = 25


def object_id(url: str, image_url: str = '') -> str:
    parsed = urlparse(url)
    if parsed._replace(query='', fragment='').geturl() != DETAIL:
        return ''
    value = parse_qs(parsed.query).get('ObjectID', [''])[0]
    return value if re.fullmatch('[0-9]+', value) else ''


async def _evaluate(browser, expression):
    session = await browser.get_or_create_cdp_session()
    result = await session.cdp_client.send.Runtime.evaluate(
        params={'expression': expression, 'returnByValue': True, 'awaitPromise': True},
        session_id=session.session_id,
    )
    if result.get('exceptionDetails'):
        exc = result['exceptionDetails']
        raise RuntimeError(exc.get('exception', {}).get('description') or exc.get('text'))
    return result['result']['value']


class HuntingtonAdapter(SiteAdapter):
    site_id = 'huntington'

    def default_host_suffixes(self):
        return ['dsal.uchicago.edu', 'huntingtonarchive.org']

    def build_search_url(self, keyword, page, limit=PAGE_SIZE):
        return SEARCH + '?' + urlencode({
            'browseType': 'keyword', 'listOfKeyWords': keyword.strip(),
            'start_hit': 1 + (max(1, int(page)) - 1) * PAGE_SIZE,
        })

    def parse_search_url(self, url):
        query = parse_qs(urlparse(url).query)
        start = query.get('start_hit', ['1'])[0]
        offset = int(start) - 1 if start.isdecimal() else 0
        return query.get('listOfKeyWords', [''])[0], max(0, offset) // PAGE_SIZE + 1, PAGE_SIZE

    def is_results_url(self, url):
        parsed = urlparse(url or '')
        query = parse_qs(parsed.query)
        start = query.get('start_hit', ['1'])[0]
        return (parsed._replace(query='', fragment='').geturl() == SEARCH
                and query.get('browseType') == ['keyword'] and bool(query.get('listOfKeyWords'))
                and start.isdecimal() and int(start) % PAGE_SIZE == 1)

    async def extract_items(self, browser_session, *, max_items, start_index):
        data = await _evaluate(browser_session, r"""(() => ({
            url: location.href,
            empty: !!document.querySelector('#results_container table#browse:not(:has(td))')
                && document.body.innerText.includes('Keyword search:'),
            links: Array.from(document.querySelectorAll('#results_container a[href*="show_detail.py"]'),
                a => [a.href, a.querySelector('img')?.alt || '']),
            range: document.body.innerText.match(/Displaying results\s+(\d+)\s*-\s*(\d+)\s+of\s+([\d,]+)/i)?.slice(1),
            length: document.body.innerText.length
        }))()""")
        if not self.is_results_url(data['url']):
            raise RuntimeError('Huntington 搜索页未加载')
        items = {}
        for url, title in data['links']:
            oid = object_id(url)
            if oid:
                items.setdefault(oid, dict(id=oid, url=DETAIL + '?ObjectID=' + oid, title=title))
        count = len(items)
        debug = {'last_page': data['empty'] and not count}
        if data.get('range'):
            first, last, total = (int(n.replace(',', '')) for n in data['range'])
            if total and (last - first + 1 != count or first != (self.parse_search_url(data['url'])[1]-1)*PAGE_SIZE+1):
                raise RuntimeError('Huntington 页码或藏品数量与页面标注不符')
            debug['last_page'] = last >= total
        return SearchPageResult(
            items=list(items.values())[start_index:start_index + max_items],
            page_url=data['url'], total_found=count, collection_link_count=count,
            anchor_count=len(data['links']), body_text_length=data['length'], debug=debug,
        )

    async def resolve_item_image_urls(self, browser_session, item):
        oid = object_id(item['url'])
        if not oid:
            raise ValueError('无效的 Huntington ObjectID')
        data = await _evaluate(browser_session, r"""(async url => {
            const res = await fetch(url, {signal: AbortSignal.timeout(20000), redirect:'error'});
            if (!res.ok) throw Error('Huntington HTTP ' + res.status);
            const doc = new DOMParser().parseFromString(await res.text(), 'text/html');
            const fields = [];
            for (const b of doc.querySelectorAll('#results_container td > b')) {
                const value = b.parentElement.textContent.slice(b.textContent.length).trim();
                if (value) fields.push([b.textContent.trim().replace(/:$/, ''), value]);
            }
            const urls = Array.from(doc.querySelectorAll('#results_container img[src]'),
                img => new URL(img.getAttribute('src'), url).href);
            return {fields, urls};
        })(""" + json.dumps(item['url']) + ')')
        urls = list(dict.fromkeys(u for u in data['urls'] if re.fullmatch(
            r'https://dsal\.uchicago\.edu/images/huntington/HuntingtonArchiveJPEGs[^/]*/[^/?#]+\.jpe?g', u, re.I)))
        if not urls:
            raise RuntimeError(f'Huntington {oid} 未找到公开大图')
        fields = dict(data['fields'])
        return ItemImageResolution(
            image_urls=urls, label=fields.get('Subject') or item.get('title') or oid,
            metadata=' | '.join([f'ObjectID: {oid}', *(f'{k}: {v}' for k, v in data['fields'])]),
            summary=fields.get('Monument/Object', ''),
        )
