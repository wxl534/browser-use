"""Generated adapter scaffold for Wikimedia Commons.

Review site_spec.json before production use.  Codegen intentionally leaves
ambiguous selector and search-parameter choices explicit.
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlparse

from adapters.base import ItemImageResolution, SearchPageResult, SiteAdapter

_ITEM_SELECTOR = 'div[role=group] > div > div > a'
_ITEM_LINK_SELECTOR = "a[title^='File:']"
_SEARCH_TITLE_SELECTOR = "a[title^='File:']"
_DETAIL_TITLE_SELECTOR = "a[title^='File:']"
_IMAGE_SELECTOR = "img[data-src*='thumb.wikimedia.org']"
_IMAGE_STRATEGY = 'wikimedia_thumb_to_original'
_FIXED_QUERY = {
  "title": "Special:MediaSearch",
  "type": "image"
}
_KEYWORD_PARAM = 'search'
_PAGE_PARAM = None
_LIMIT_PARAM = None
_RESULTS_HOST = 'commons.wikimedia.org'
_RESULTS_PATH = '/w/index.php'


def _normalize_image_url(url: str) -> str:
    """Convert Wikimedia thumbnail URLs to their original upload URL."""
    if _IMAGE_STRATEGY != "wikimedia_thumb_to_original":
        return url
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() != "thumb.wikimedia.org":
        return url
    parts = parsed.path.split("/")
    try:
        thumb_index = parts.index("thumb")
        # /wikipedia/commons/thumb/a/bc/File.jpg/250px-File.jpg
        original_parts = parts[:thumb_index] + parts[thumb_index + 1:-1]
        if not original_parts or len(parts) < thumb_index + 3:
            return url
        filename = original_parts[-1]
        if filename.startswith("thumb/"):
            filename = filename[6:]
        return "https://upload.wikimedia.org" + "/".join(original_parts)
    except (ValueError, IndexError):
        return url

_EXTRACT_JS = r"""
(function() {
  const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
  const items = [];
  const seen = new Set();
  for (const candidate of document.querySelectorAll("div[role=group] > div > div > a")) {
    const link = candidate.querySelector("a[title^='File:']") || candidate.querySelector('a[href]') || candidate
    const card = link.closest('li, article, .item, .card, .result') || link;
    const href = link.href || link.getAttribute('href') || '';
    if (!href || seen.has(href)) continue;
    seen.add(href);
    const titleNode = card.querySelector("a[title^='File:']");
    const imageNode = card.querySelector('img');
    items.push({
      url: href,
      title: clean(titleNode ? (titleNode.getAttribute('title') || titleNode.textContent) : (link.getAttribute('title') || card.textContent)),
      thumbnail: imageNode ? (imageNode.currentSrc || imageNode.src || imageNode.getAttribute('data-src') || '') : '',
      text: clean(card.textContent)
    });
  }
  return {
    success: true,
    page_url: location.href,
    page_title: document.title,
    total_found: items.length,
    body_text_length: clean(document.body && document.body.innerText).length,
    anchor_count: document.querySelectorAll('a').length,
    collection_link_count: items.length,
    items: items.slice(__START__, __END__)
  };
})()
"""


class CommonsWikimediaOrgAdapter(SiteAdapter):
    site_id = 'commons_wikimedia_org'

    def default_host_suffixes(self) -> list[str]:
        return [
  "upload.wikimedia.org",
  "thumb.wikimedia.org"
]

    def build_search_url(self, keyword: str, page: int, limit: int) -> str:
        keyword = re.sub(r"\s+", " ", str(keyword or "")).strip()
        page = max(1, int(page))
        limit = min(100, max(1, int(limit)))
        query = dict(_FIXED_QUERY)
        if _KEYWORD_PARAM.startswith("TODO"):
            raise ValueError("Review generated _KEYWORD_PARAM before use")
        query[_KEYWORD_PARAM] = keyword
        if _PAGE_PARAM:
            query[_PAGE_PARAM] = str(page)
        if _LIMIT_PARAM:
            query[_LIMIT_PARAM] = str(limit)
        return 'https://commons.wikimedia.org/w/index.php' + "?" + urlencode(query)

    def is_results_url(self, url: str) -> bool:
        parsed = urlparse(url or "")
        return (parsed.hostname or "").lower() == _RESULTS_HOST and parsed.path.rstrip("/") == _RESULTS_PATH.rstrip("/")

    def parse_search_url(self, url: str) -> tuple[str, int, int]:
        query = parse_qs(urlparse(url or "").query)
        keyword = (query.get(_KEYWORD_PARAM) or [""])[0]
        page = max(1, int((query.get(_PAGE_PARAM) or ["1"])[0])) if _PAGE_PARAM else 1
        limit = min(100, max(1, int((query.get(_LIMIT_PARAM) or ["50"])[0]))) if _LIMIT_PARAM else 50
        return keyword, page, limit

    async def extract_items(self, browser_session: Any, *, max_items: int, start_index: int) -> SearchPageResult:
        cdp = await browser_session.get_or_create_cdp_session()
        expression = _EXTRACT_JS.replace("__START__", str(start_index)).replace("__END__", str(start_index + max_items))
        result = await cdp.cdp_client.send.Runtime.evaluate(
            params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            session_id=cdp.session_id,
        )
        data = result.get("result", {}).get("value") or {}
        if not data.get("success"):
            raise RuntimeError(data.get("error", "search extraction failed"))
        return SearchPageResult(
            items=[item for item in data.get("items", []) if isinstance(item, dict)],
            page_url=str(data.get("page_url") or ""),
            total_found=int(data.get("total_found") or 0),
            body_text_length=int(data.get("body_text_length") or 0),
            anchor_count=int(data.get("anchor_count") or 0),
            collection_link_count=int(data.get("collection_link_count") or 0),
        )

    async def resolve_item_image_urls(self, browser_session: Any, item: dict) -> ItemImageResolution:
        # TODO: review the detail-page image rule.  This generic fallback is deliberately conservative.
        page_url = str(item.get("url") or "")
        cdp = await browser_session.get_or_create_cdp_session()
        await cdp.cdp_client.send.Page.navigate(params={"url": page_url}, session_id=cdp.session_id)
        expression = r"""(function() {
          const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
          const urls = Array.from(document.querySelectorAll("img[data-src*='thumb.wikimedia.org']"))
            .map(node => node.currentSrc || node.src || node.getAttribute('data-src') || '')
            .filter(Boolean);
          const titleNode = document.querySelector("a[title^='File:']");
          return {
            image_urls: [...new Set(urls)],
            title: clean(titleNode ? (titleNode.getAttribute('title') || titleNode.textContent) : document.title),
            metadata: clean(document.body && document.body.innerText).slice(0, 4000)
          };
        })()
        """
        result = await cdp.cdp_client.send.Runtime.evaluate(
            params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            session_id=cdp.session_id,
        )
        data = result.get("result", {}).get("value") or {}
        return ItemImageResolution(
            image_urls=list(dict.fromkeys(_normalize_image_url(str(url)) for url in data.get("image_urls", []) if url)),
            label=str(data.get("title") or item.get("title") or ""),
            metadata=str(data.get("metadata") or ""),
            summary=f"Wikimedia Commons item: {data.get('title') or item.get('title') or ''}",
        )
