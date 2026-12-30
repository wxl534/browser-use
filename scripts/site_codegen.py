#!/usr/bin/env python
"""Generate a first-pass browser-use site adapter from three saved HTML pages.

The generator is intentionally semi-automatic.  It extracts facts that are
observable in HTML and emits a reviewable JSON spec plus root-runner-compatible
Python files.  Search query parameter names and the final result-card selector
are kept as explicit decisions in the spec because SPA routing and repeated
generic containers cannot be inferred safely from static HTML alone.

Expected inputs:
  --url             a representative search URL
  --search-html    saved search-results HTML
  --detail-html    saved item-detail HTML
  --home-html      optional landing/home HTML (one of the three source pages)

Example:
  python scripts/site_codegen.py generate \
    --url "https://example.org/search?q=temple&page=1&limit=25" \
    --home-html source-home.html \
    --search-html source-search.html \
    --detail-html source-detail.html \
    --output generated/example

The generated files are a scaffold: review ``site_spec.json`` and the
``TODO`` markers before copying them into the production root.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import shutil
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlparse


ROOT = Path(__file__).resolve().parents[1]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(value or "")).strip()


def _site_id(host: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "_", host.lower()).strip("_")
    value = re.sub(r"^(www|m)\_", "", value)
    return value or "new_site"


def _normalize_site_id(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9_]+", "_", str(value or "").lower()).strip("_")
    return normalized or "new_site"


def _css_escape(value: str) -> str:
    return re.sub(r"([^\w-])", r"\\\1", value)


def _class_tokens(tag: str) -> list[str]:
    match = re.search(r'\bclass=["\']([^"\']+)["\']', tag, re.I)
    return [item for item in re.split(r"\s+", match.group(1)) if item] if match else []


def _tag_name(tag: str) -> str:
    match = re.match(r"<\s*([a-z0-9]+)", tag, re.I)
    return match.group(1).lower() if match else ""


def _candidate_selector(tag: str) -> list[str]:
    name = _tag_name(tag)
    classes = _class_tokens(tag)
    selectors = []
    if name and classes:
        selectors.append(name + "".join("." + _css_escape(item) for item in classes[:2]))
    if classes:
        selectors.append("." + _css_escape(classes[0]))
    return selectors


def _tag_counts(source: str) -> Counter[str]:
    return Counter(_tag_name(tag) for tag in re.findall(r"<[a-z][^>]*>", source, re.I))


def _class_stats(source: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for tag in re.findall(r"<[a-z][^>]*>", source, re.I):
        counts.update(_class_tokens(tag))
    return counts


def _extract_urls(source: str, base_url: str) -> list[str]:
    values = []
    for raw in re.findall(r'(?:src|href|content|data-src|data-original|data-full)=["\']([^"\']+)["\']', source, re.I):
        if raw.startswith(("javascript:", "mailto:", "#")):
            continue
        values.append(urljoin(base_url, html.unescape(raw)))
    return list(dict.fromkeys(values))


def _host_suffixes(url: str, *sources: str) -> list[str]:
    hosts = []
    parsed = urlparse(url)
    if parsed.hostname:
        hosts.append(parsed.hostname.lower().removeprefix("www."))
    for source in sources:
        for value in _extract_urls(source, url):
            host = urlparse(value).hostname
            if host and host.lower().endswith(parsed.hostname or ""):
                hosts.append(host.lower().removeprefix("www."))
    return list(dict.fromkeys(hosts)) or ["example.org"]


def _image_patterns(source: str, base_url: str) -> list[str]:
    urls = _extract_urls(source, base_url)
    images = [value for value in urls if re.search(r"\.(?:jpe?g|png|webp|gif|tiff?)(?:[?#]|$)", value, re.I)]
    names = [urlparse(value).path.rsplit("/", 1)[-1] for value in images]
    if not names:
        return []
    patterns = []
    for name in names:
        pattern = re.sub(r"\d+", r"{id}", name)
        pattern = re.sub(r"(?:thumb|small|medium|large|original|full|cover)", "{size}", pattern, flags=re.I)
        if pattern != name:
            patterns.append(pattern)
    return list(dict.fromkeys(patterns))[:8]


def _url_template(url: str) -> tuple[str, dict[str, str]]:
    parsed = urlparse(url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    params = {key: (values[0] if values else "") for key, values in query.items()}
    return parsed._replace(query="").geturl(), params


def _guess_param(params: dict[str, str], kind: str) -> str:
    aliases = {
        "keyword": ("q", "query", "keyword", "search", "term", "kw"),
        "page": ("page", "p", "page_no", "pageNo", "pageNum", "page_number", "sp"),
        "limit": ("limit", "size", "page_size", "pageSize", "per_page", "c"),
    }
    for key in aliases[kind]:
        if key in params:
            return key
    return ""


def _selector_candidates(source: str, base_url: str) -> dict[str, list[dict[str, object]]]:
    class_stats = _class_stats(source)
    candidates: dict[str, list[dict[str, object]]] = {
        "item": [],
        "title": [],
        "image": [],
        "metadata": [],
        "total": [],
        "link": [],
    }
    for class_name, count in class_stats.most_common(80):
        if count < 2:
            continue
        escaped = _css_escape(class_name)
        score = count
        lower = class_name.lower()
        if any(word in lower for word in ("item", "result", "card", "record", "list")):
            candidates["item"].append({"selector": f".{escaped}", "score": score + 50, "reason": "repeated item-like class"})
        if any(word in lower for word in ("title", "name", "caption", "subject")):
            candidates["title"].append({"selector": f".{escaped}", "score": score + 40, "reason": "title-like class"})
        if any(word in lower for word in ("meta", "field", "author", "date", "creator", "content", "value")):
            candidates["metadata"].append({"selector": f".{escaped}", "score": score + 20, "reason": "metadata-like class"})
        if any(word in lower for word in ("total", "count", "pagination", "result")):
            candidates["total"].append({"selector": f".{escaped}", "score": score + 20, "reason": "count/pagination-like class"})

    link_count = len(re.findall(r'<a\b[^>]+href=', source, re.I))
    if link_count:
        candidates["link"].append({"selector": "a[href]", "score": link_count, "reason": "available links"})
    if re.search(r"<img\b", source, re.I):
        candidates["image"].append({"selector": "img", "score": 10, "reason": "image elements"})
    for key in candidates:
        candidates[key] = sorted(candidates[key], key=lambda item: (-int(item["score"]), str(item["selector"])))[:12]
    return candidates


def analyze(args: argparse.Namespace) -> dict:
    search_source = _read(Path(args.search_html))
    detail_source = _read(Path(args.detail_html))
    home_source = _read(Path(args.home_html)) if args.home_html else ""

    # Prefer --search-url (the actual search results page) over --url (entry/home).
    # When --search-url is omitted, fall back to --url for backward compatibility.
    search_url = getattr(args, 'search_url', None) or args.url
    parsed = urlparse(search_url)
    base_url, params = _url_template(search_url)
    host = (parsed.hostname or "").lower()
    site_id = args.site_id or _site_id(host)
    image_patterns = _image_patterns(detail_source + search_source, search_url)
    return {
        "site_id": site_id,
        "site_label": args.site_label or host or site_id.upper(),
        "base_url": base_url,
        "results_host": host,
        "results_path": parsed.path or "/",
        "search": {
            "url": search_url,
            "query_params": params,
            "keyword_param": _guess_param(params, "keyword"),
            "page_param": _guess_param(params, "page"),
            "limit_param": _guess_param(params, "limit"),
            "fixed_query_params": {
                key: value for key, value in params.items()
                if key not in {_guess_param(params, "keyword"), _guess_param(params, "page"), _guess_param(params, "limit")}
            },
        },
        "allowed_host_suffixes": _host_suffixes(search_url, search_source, detail_source, home_source),
        "image_filename_patterns": image_patterns,
        "search_candidates": _selector_candidates(search_source, search_url),
        "detail_candidates": _selector_candidates(detail_source, search_url),
        "source_files": {
            "home_html": str(args.home_html or ""),
            "search_html": str(args.search_html),
            "detail_html": str(args.detail_html),
        },
        "manual_decisions": [
            "Confirm search keyword/page/limit parameter names; SPA routes may not expose them in saved HTML.",
            "Choose the item-card selector from search_candidates.item.",
            "Confirm how a result link maps to the detail page and how the largest image URL is derived.",
            "Choose which detail metadata selectors should be recorded.",
        ],
    }


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _py(value: str) -> str:
    return repr(value)


def _apply_decisions(spec: dict, decisions_path: str | None) -> dict:
    if not decisions_path:
        return spec
    data = json.loads(Path(decisions_path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("--decisions must contain a JSON object")
    result = dict(spec)
    for key in ("site_id", "site_label", "allowed_host_suffixes"):
        if data.get(key):
            result[key] = data[key]
    # Normalize site_id once; all downstream steps use this canonical value.
    result["site_id"] = _normalize_site_id(result["site_id"])

    # If the discovery agent recorded the actual search results URL
    # (source2_url), use it to rebuild the search endpoint config.
    source2_url = str(data.get("source2_url") or "").strip()
    if source2_url:
        s_base, s_params = _url_template(source2_url)
        s_parsed = urlparse(source2_url)
        result["base_url"] = s_base
        result["results_host"] = (s_parsed.hostname or "").lower()
        result["results_path"] = s_parsed.path or "/"
        search = {
            "url": source2_url,
            "query_params": s_params,
            "keyword_param": _guess_param(s_params, "keyword"),
            "page_param": _guess_param(s_params, "page"),
            "limit_param": _guess_param(s_params, "limit"),
            "fixed_query_params": {
                key: value for key, value in s_params.items()
                if key not in {_guess_param(s_params, "keyword"),
                               _guess_param(s_params, "page"),
                               _guess_param(s_params, "limit")}
            },
        }
    else:
        search = dict(result["search"])

    # Override param names from agent decisions if provided.
    for key, decision_key in (
        ("keyword_param", "keyword_param"),
        ("page_param", "page_param"),
        ("limit_param", "limit_param"),
    ):
        val = data.get(decision_key)
        # When source2_url is available, do not let an Agent hallucinated
        # parameter override the URL evidence.  A parameter is accepted only
        # if it is present in the observed query string.
        if val and (not source2_url or str(val) in s_params):
            search[key] = str(val)
        elif val is not None and not str(val).strip():
            # Explicit None/empty from agent — keep empty (will fail validation later)
            search[key] = ""
    if data.get("fixed_query_params") and isinstance(data["fixed_query_params"], dict):
        search["fixed_query_params"] = data["fixed_query_params"]
    result["search"] = search

    candidates = {
        "item": data.get("item_selector") or data.get("item_card_selector"),
        "link": data.get("item_link_selector"),
        "title": data.get("title_selector"),
        "image": data.get("image_selector"),
    }
    for kind, selector in candidates.items():
        if selector:
            result["search_candidates" if kind in {"item", "link", "title"} else "detail_candidates"][kind if kind != "link" else "link"] = [
                {"selector": str(selector), "score": 1000, "reason": "agent-confirmed decision"}
            ]
    # If the agent provided a separate detail title selector, record it.
    # The generic title_selector above is for search cards; detail_title_selector
    # is scoped to the item detail page (Bug D).
    detail_title = data.get("detail_title_selector")
    if detail_title:
        result["detail_candidates"]["title"] = [
            {"selector": str(detail_title), "score": 1000, "reason": "agent-confirmed decision"}
        ]

    # metadata_selectors may be a dict {"field": "selector", ...} or a list.
    ms = data.get("metadata_selectors")
    if ms:
        if isinstance(ms, dict):
            result["detail_candidates"]["metadata"] = [
                {"selector": str(sel), "score": 1000, "reason": "agent-confirmed decision"}
                for sel in ms.values()
                if str(sel).strip()
            ]
            # Preserve the field→selector mapping for future field-aware extraction.
            result["metadata_field_map"] = {k: str(v) for k, v in ms.items() if str(v).strip()}
        else:
            result["detail_candidates"]["metadata"] = [
                {"selector": str(selector), "score": 1000, "reason": "agent-confirmed decision"}
                for selector in ms
                if str(selector).strip()
            ]

    aliases = {'direct_link': 'direct_url', 'direct_image': 'direct_src'}
    if str(data.get('image_strategy') or '') in aliases:
        result['agent_decisions'] = dict(data)
        result['agent_decisions']['image_strategy'] = aliases[str(data['image_strategy'])]
    else:
        result["agent_decisions"] = data
    return result


def render_adapter(spec: dict) -> str:
    site = spec["site_id"]
    search = spec["search"]
    item_selector = (spec["search_candidates"]["item"][0]["selector"]
                     if spec["search_candidates"]["item"] else "TODO_ITEM_SELECTOR")
    item_link_selector = (spec["search_candidates"]["link"][0]["selector"]
                          if spec["search_candidates"]["link"] else "a[href]")
    # Search-card title: use search_candidates.title (scope: search results page)
    search_title_selector = (spec["search_candidates"]["title"][0]["selector"]
                             if spec["search_candidates"]["title"] else "TODO_TITLE_SELECTOR")
    # Detail-page title: prefer detail_candidates.title if available, else reuse search title.
    # They serve different scopes and should not be conflated (Bug D).
    detail_title_selector = (spec["detail_candidates"]["title"][0]["selector"]
                             if spec["detail_candidates"]["title"]
                             else search_title_selector)
    image_selector = (spec["detail_candidates"]["image"][0]["selector"]
                       if spec["detail_candidates"]["image"] else "img")
    fixed = search["fixed_query_params"]
    image_strategy = str(spec.get("image_strategy") or (spec.get("agent_decisions") or {}).get("image_strategy") or "direct_src")
    # A confirmed detail-link selector is safer than guessing a repeated card
    # container. Many archives render result links directly without stable card IDs.
    link_first = bool(item_link_selector and "href" in item_link_selector)
    extraction_selector = item_link_selector if link_first else item_selector
    return f'''"""Generated adapter scaffold for {spec["site_label"]}.

Review site_spec.json before production use.  Codegen intentionally leaves
ambiguous selector and search-parameter choices explicit.
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlparse

from adapters.base import ItemImageResolution, SearchPageResult, SiteAdapter

_ITEM_SELECTOR = {_py(item_selector)}
_ITEM_LINK_SELECTOR = {_py(item_link_selector)}
_SEARCH_TITLE_SELECTOR = {_py(search_title_selector)}
_DETAIL_TITLE_SELECTOR = {_py(detail_title_selector)}
_IMAGE_SELECTOR = {_py(image_selector)}
_IMAGE_STRATEGY = {_py(image_strategy)}
_FIXED_QUERY = {_json(fixed)}
_KEYWORD_PARAM = {_py(search["keyword_param"] or "TODO_KEYWORD_PARAM")}
_PAGE_PARAM = {_py(search["page_param"] or None)}
_LIMIT_PARAM = {_py(search["limit_param"] or None)}
_RESULTS_HOST = {_py(spec["results_host"])}
_RESULTS_PATH = {_py(spec["results_path"].rstrip("/") or "/")}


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
(function() {{
  const clean = value => String(value || '').replace(/\\s+/g, ' ').trim();
  const items = [];
  const seen = new Set();
  for (const candidate of document.querySelectorAll({_json(extraction_selector)})) {{
    const link = {("candidate" if link_first else "candidate.querySelector(" + _json(item_link_selector) + ") || candidate.querySelector('a[href]') || candidate")}
    const card = link.closest('li, article, .item, .card, .result') || link;
    const href = link.href || link.getAttribute('href') || '';
    if (!href || seen.has(href)) continue;
    seen.add(href);
    const titleNode = card.querySelector({_json(search_title_selector)});
    const imageNode = card.querySelector('img');
    items.push({{
      url: href,
      title: clean(titleNode ? (titleNode.getAttribute('title') || titleNode.textContent) : (link.getAttribute('title') || card.textContent)),
      thumbnail: imageNode ? (imageNode.currentSrc || imageNode.src || imageNode.getAttribute('data-src') || '') : '',
      text: clean(card.textContent)
    }});
  }}
  return {{
    success: true,
    page_url: location.href,
    page_title: document.title,
    total_found: items.length,
    body_text_length: clean(document.body && document.body.innerText).length,
    anchor_count: document.querySelectorAll('a').length,
    collection_link_count: items.length,
    items: items.slice(__START__, __END__)
  }};
}})()
"""


class {''.join(part.title() for part in site.split("_"))}Adapter(SiteAdapter):
    site_id = {_py(site)}

    def default_host_suffixes(self) -> list[str]:
        return {_json(spec["allowed_host_suffixes"])}

    def build_search_url(self, keyword: str, page: int, limit: int) -> str:
        keyword = re.sub(r"\\s+", " ", str(keyword or "")).strip()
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
        return {_py(spec["base_url"])} + "?" + urlencode(query)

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
            params={{"expression": expression, "returnByValue": True, "awaitPromise": True}},
            session_id=cdp.session_id,
        )
        data = result.get("result", {{}}).get("value") or {{}}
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
        await cdp.cdp_client.send.Page.navigate(params={{"url": page_url}}, session_id=cdp.session_id)
        expression = r"""(function() {{
          const clean = value => String(value || '').replace(/\\s+/g, ' ').trim();
          const urls = Array.from(document.querySelectorAll({_json(image_selector)}))
            .map(node => node.currentSrc || node.src || node.getAttribute('data-src') || '')
            .filter(Boolean);
          const titleNode = document.querySelector({_json(detail_title_selector)});
          return {{
            image_urls: [...new Set(urls)],
            title: clean(titleNode ? (titleNode.getAttribute('title') || titleNode.textContent) : document.title),
            metadata: clean(document.body && document.body.innerText).slice(0, 4000)
          }};
        }})()
        """
        result = await cdp.cdp_client.send.Runtime.evaluate(
            params={{"expression": expression, "returnByValue": True, "awaitPromise": True}},
            session_id=cdp.session_id,
        )
        data = result.get("result", {{}}).get("value") or {{}}
        return ItemImageResolution(
            image_urls=list(dict.fromkeys(_normalize_image_url(str(url)) for url in data.get("image_urls", []) if url)),
            label=str(data.get("title") or item.get("title") or ""),
            metadata=str(data.get("metadata") or ""),
            summary=f"{spec["site_label"]} item: {{data.get('title') or item.get('title') or ''}}",
        )
'''


def render_site(spec: dict) -> str:
    site = spec["site_id"]
    class_name = "".join(part.title() for part in site.split("_"))
    hosts = _json(spec["allowed_host_suffixes"])
    label = spec["site_label"]
    agent_decisions = spec.get("agent_decisions") or {}
    item_link_selector = str(agent_decisions.get("item_link_selector") or "a[href]")
    return f'''"""Generated Pydantic site plugin for {label}."""
from pydantic import BaseModel, Field

from tools_registry import register_download_site_hint


class Navigate{class_name}SearchPageParams(BaseModel):
    keyword: str = Field(default="search", description="Search keyword")
    page: str | int = Field(default=1, description="Search result page")
    limit: str | int = Field(default=50, description="Items per page")


class DownloadCurrent{class_name}SearchPageImagesParams(BaseModel):
    target_count: int = Field(default=100, ge=1)
    max_items: int = Field(default=50, ge=1, le=100)
    start_index: int = Field(default=0, ge=0)
    images_per_item: int = Field(default=1, ge=1, le=5)
    file_prefix: str = Field(default="{site}")
    title_prefix: str = Field(default="{site}")
    allowed_host_suffixes: list[str] = Field(default_factory=lambda: {hosts})
    record_filename: str = Field(default="image_record.jsonl")
    info_filename: str = Field(default="photo_info.md")
    timeout_seconds: int = Field(default=120, ge=30, le=900)


register_download_site_hint(
    {hosts},
    item_link_selector={_py(item_link_selector)},
)
'''


def render_action(spec: dict, navigate: bool) -> str:
    site = spec["site_id"]
    class_name = "".join(part.title() for part in site.split("_"))
    if navigate:
        return f'''"""Generated navigation action for {spec["site_label"]}."""
import re
from tools_registry import ActionResult, _coerce_int, _navigate_to_image_url, tools
from adapters.{site} import {class_name}Adapter
from sites.{site} import Navigate{class_name}SearchPageParams


@tools.action(description="Navigate to {spec["site_label"]} search results", param_model=Navigate{class_name}SearchPageParams)
async def navigate_{site}_search_page(params: Navigate{class_name}SearchPageParams, browser_session):
    adapter = {class_name}Adapter()
    keyword = re.sub(r"\\s+", " ", str(params.keyword or "")).strip()
    page = _coerce_int(params.page, default=1, minimum=1, maximum=999)
    limit = _coerce_int(params.limit, default=50, minimum=1, maximum=100)
    url = adapter.build_search_url(keyword, page, limit)
    await _navigate_to_image_url(browser_session, url)
    return ActionResult(extracted_content=f"Navigated to {{url}}", include_in_memory=True)
'''
    return f'''"""Generated batch download action for {spec["site_label"]}."""
from tools_registry import run_search_page_batch, tools
from adapters.{site} import {class_name}Adapter
from sites.{site} import DownloadCurrent{class_name}SearchPageImagesParams


@tools.action(description="Batch download the current {spec["site_label"]} search page", param_model=DownloadCurrent{class_name}SearchPageImagesParams)
async def download_current_{site}_search_page_images(params, browser_session):
    return await run_search_page_batch({class_name}Adapter(), params=params, browser_session=browser_session)
'''


_SUPPORTED_IMAGE_STRATEGIES = frozenset({
    "dom_attribute",
    "direct_src",
    "wikimedia_thumb_to_original",
    "direct_url",
    "click_view_large_button",
    "iiif_manifest",
    "api_json",
    "custom",
})


def _validate_spec(spec: dict) -> list[str]:
    """Return a list of validation error strings; empty list means valid."""
    errors = []
    search = spec.get("search") or {}
    # Some sites paginate through an internal cursor or infinite scroll.
    # Only the keyword parameter is required for a first search request.
    for param in ("keyword_param",):
        val = search.get(param)
        if not val or str(val).startswith("TODO"):
            errors.append(f"search.{param} is not set ({val!r}); cannot generate adapter")
    site_id = spec.get("site_id", "")
    if not re.match(r"^[a-z][a-z0-9_]*$", str(site_id)):
        errors.append(f"site_id {site_id!r} is not a valid identifier")
    if not search.get("url"):
        errors.append("search.url is empty; cannot generate adapter")

    # Validate image_strategy if provided by discovery decisions.
    agent_decisions = spec.get("agent_decisions") or {}
    image_strategy = str(agent_decisions.get("image_strategy") or "").strip()
    if image_strategy and image_strategy not in _SUPPORTED_IMAGE_STRATEGIES:
        errors.append(
            f"image_strategy {image_strategy!r} is not supported. "
            f"Supported: {', '.join(sorted(_SUPPORTED_IMAGE_STRATEGIES))}. "
            f"A custom adapter implementation is needed."
        )

    return errors


def _image_attribute_values(source: str) -> list[dict[str, str]]:
    """Collect image URL attributes without executing page JavaScript."""
    found: list[dict[str, str]] = []
    for tag in re.findall(r'<img\b[^>]*>', source, flags=re.I):
        attrs = {
            key.lower(): html.unescape(value)
            for key, value in re.findall(r'''([:\w-]+)\s*=\s*["']([^"']+)["']''', tag)
        }
        for key in ('src', 'data-src', 'data-original', 'data-lazy-src'):
            value = str(attrs.get(key) or '').strip()
            if value.startswith(('http://', 'https://', '//')):
                found.append({'attribute': key, 'url': value})
        srcset = attrs.get('srcset', '')
        for value in re.split(r'\s*,\s*', srcset):
            candidate = value.strip().split(' ', 1)[0]
            if candidate.startswith(('http://', 'https://', '//')):
                found.append({'attribute': 'srcset', 'url': candidate})
    return found


def _repair_image_decision(spec: dict, detail_source: str) -> None:
    """Repair a zero-match agent image selector using observed HTML evidence.

    The repair is deliberately conservative: it only chooses a selector when
    at least two real image URLs are observed and records the evidence in the
    generated spec for review.
    """
    detail = spec.setdefault('detail_candidates', {})
    image_candidates = detail.setdefault('image', [])
    current = str(image_candidates[0].get('selector') if image_candidates else '').strip()
    images = _image_attribute_values(detail_source)
    if not images:
        return

    def urls_for(selector: str) -> list[str]:
        selector = selector.strip()
        host_match = re.search(r"\[(?:src|data-src)\*=[\"']([^\"']+)[\"']\]", selector)
        attr_match = re.search(r'\[(src|data-src|data-original|data-lazy-src)(?:\*=["\'][^"\']+["\'])?\]', selector)
        values = [item['url'] for item in images
                  if (not attr_match or item['attribute'] == attr_match.group(1))
                  and (not host_match or host_match.group(1).lower() in item['url'].lower())]
        return list(dict.fromkeys(values))

    if current and len(urls_for(current)) > 0:
        return

    hosts: dict[str, int] = {}
    for item in images:
        host = (urlparse(item['url']).hostname or '').lower()
        if host:
            hosts[host] = hosts.get(host, 0) + 1
    candidates: list[tuple[int, int, str, list[str]]] = []
    attr_priority = {'data-src': 4, 'src': 3, 'data-original': 2, 'data-lazy-src': 1}
    for host, count in hosts.items():
        if count >= 2:
            for attr in ('data-src', 'src', 'data-original', 'data-lazy-src'):
                selector = f"img[{attr}*='{host}']"
                values = urls_for(selector)
                if values:
                    score = len(values) * 10 + (5 if attr in {'data-src', 'src'} else 0)
                    candidates.append((score, attr_priority[attr], selector, values))
    for attr in ('data-src', 'src', 'data-original', 'data-lazy-src'):
        selector = f'img[{attr}]'
        values = urls_for(selector)
        if values:
            candidates.append((len(values), attr_priority[attr], selector, values))
    if not candidates:
        return
    score, _priority, selector, values = max(candidates, key=lambda item: (item[0], item[1], item[2]))
    image_candidates.insert(0, {
        'selector': selector,
        'score': score,
        'reason': 'auto-repaired from observed image URL attributes',
    })
    repair = spec.setdefault('image_repair', {})
    repair.update({
        'applied': True,
        'original_selector': current,
        'selected_selector': selector,
        'matched_url_count': len(values),
        'status': 'needs_review',
    })
    allowed = list(spec.get('allowed_host_suffixes') or [])
    for host, count in hosts.items():
        if count >= 2 and host not in allowed:
            allowed.append(host)
    spec['allowed_host_suffixes'] = allowed
    if any('thumb.wikimedia.org' in item['url'].lower() for item in images):
        spec['image_strategy'] = 'wikimedia_thumb_to_original'
        spec.setdefault('agent_decisions', {})['image_strategy'] = 'wikimedia_thumb_to_original'


def generate(args: argparse.Namespace) -> Path:
    spec = _apply_decisions(analyze(args), args.decisions)
    _repair_image_decision(spec, _read(Path(args.detail_html)))
    spec["site_id"] = _normalize_site_id(spec["site_id"])

    # Validate before generating files; fail fast on broken specs.
    errors = _validate_spec(spec)
    if errors:
        for error in errors:
            print(f"❌ spec validation: {error}", file=sys.stderr)
        raise ValueError(f"spec validation failed ({len(errors)} error(s))")

    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / "site_spec.json").write_text(_json(spec) + "\n", encoding="utf-8")
    # Persistent menu manifest consumed by runner.py after a process restart.
    # output is generated/<host>/adapter, so output.parent is generated/<host>.
    # Use output.parent as the per-site workspace to avoid writing into the
    # shared generated/ directory (Bug G).
    workspace = output.parent
    manifest = {
        "site_id": spec["site_id"],
        "site_label": spec["site_label"],
        "site_url": spec["search"].get("url") or spec["base_url"],
        "allowed_hosts": spec["allowed_host_suffixes"],
        "needs_cf": True,
        "generated_dir": output.name,
        "cache_dir": "Images/ImagesCache",
        "keyword": (spec.get("agent_decisions") or {}).get("keyword", ""),
        "status": "draft",
        "installed": False,
    }
    (output / "SITE_CONFIG.json").write_text(_json(manifest) + "\n", encoding="utf-8")
    adapters = output / "adapters"
    sites = output / "sites"
    actions = output / "tool_actions"
    adapters.mkdir(exist_ok=True)
    sites.mkdir(exist_ok=True)
    actions.mkdir(exist_ok=True)
    (adapters / f"{spec['site_id']}.py").write_text(render_adapter(spec), encoding="utf-8")
    (sites / f"{spec['site_id']}.py").write_text(render_site(spec), encoding="utf-8")
    (actions / f"navigate_{spec['site_id']}_search_page.py").write_text(render_action(spec, True), encoding="utf-8")
    (actions / f"download_current_{spec['site_id']}_search_page_images.py").write_text(render_action(spec, False), encoding="utf-8")
    (output / "REVIEW.md").write_text(
        "# Generated adapter review\n\n"
        "Review `site_spec.json` and the generated selectors before real downloads. "
        "This candidate has status=draft and is NOT registered as a production adapter "
        "until it passes offline + online validation.\n\n"
        "Highest-risk decisions: item-card selector, search parameter names, detail-page "
        "image URL strategy, and metadata fields.\n",
        encoding="utf-8",
    )
    # Compile-check generated files but do NOT auto-install into the root project.
    # Installation happens only after validation passes (future phase).
    import py_compile
    for generated_file in (
        adapters / f"{spec['site_id']}.py",
        sites / f"{spec['site_id']}.py",
        actions / f"navigate_{spec['site_id']}_search_page.py",
        actions / f"download_current_{spec['site_id']}_search_page_images.py",
    ):
        py_compile.compile(str(generated_file), doraise=True)
    if args.install_root:
        print("⚠️  --install-root is deprecated. Generated adapters are marked as draft "
              "and will only be installed after validation passes.", file=sys.stderr)
    return output


def _append_once(path: Path, marker: str, text: str) -> None:
    current = path.read_text(encoding="utf-8")
    if marker in current:
        return
    path.write_text(current.rstrip() + "\n\n" + text.rstrip() + "\n", encoding="utf-8")


def install_generated_site(spec: dict, generated: Path, root: Path) -> None:
    """Install a reviewed/generated site into the root import and tool registries.

    Existing files are backed up once per installation. This is intentionally
    explicit (`--install-root`) so ordinary codegen remains non-destructive.
    """
    site = spec["site_id"]
    class_name = "".join(part.title() for part in site.split("_"))
    adapter_src = generated / "adapters" / f"{site}.py"
    site_src = generated / "sites" / f"{site}.py"
    action_dir = generated / "tool_actions"
    target_files = [
        root / "adapters" / f"{site}.py",
        root / "sites" / f"{site}.py",
        root / "tool_actions" / f"navigate_{site}_search_page.py",
        root / "tool_actions" / f"download_current_{site}_search_page_images.py",
    ]
    backup = generated / "install_backup"
    backup.mkdir(parents=True, exist_ok=True)
    for target in target_files:
        if target.exists():
            shutil.copy2(target, backup / target.name)
    for source, target in (
        (adapter_src, target_files[0]),
        (site_src, target_files[1]),
        (action_dir / f"navigate_{site}_search_page.py", target_files[2]),
        (action_dir / f"download_current_{site}_search_page_images.py", target_files[3]),
    ):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)

    _append_once(
        root / "adapters" / "__init__.py",
        f"from adapters.{site} import {class_name}Adapter",
        f"try:\n    from adapters.{site} import {class_name}Adapter\nexcept ImportError:\n    {class_name}Adapter = None\n",
    )
    _append_once(
        root / "adapters" / "registry.py",
        f"from adapters.{site} import {class_name}Adapter",
        f"try:\n    from adapters.{site} import {class_name}Adapter\nexcept ImportError:\n    {class_name}Adapter = None\n",
    )
    registry = root / "adapters" / "registry.py"
    registry_text = registry.read_text(encoding="utf-8")
    block = (
        f"    if {class_name}Adapter is not None:\n"
        f"        generated = {class_name}Adapter()\n"
        f"        if current_url and generated.is_results_url(current_url):\n"
        f"            return generated\n"
    )
    if block not in registry_text:
        needle = "    for adapter in load_config_adapters():\n"
        registry.write_text(registry_text.replace(needle, block + needle), encoding="utf-8")

    tools_registry = root / "core" / "tools_registry.py"
    _append_once(
        tools_registry,
        f"from tool_actions.navigate_{site}_search_page import",
        (
            f"from sites.{site} import (\n"
            f"    Navigate{class_name}SearchPageParams,\n"
            f"    DownloadCurrent{class_name}SearchPageImagesParams,\n"
            f")\n"
            f"from tool_actions.navigate_{site}_search_page import navigate_{site}_search_page\n"
            f"from tool_actions.download_current_{site}_search_page_images import "
            f"download_current_{site}_search_page_images\n"
        ),
    )
    render_task = root / "scripts" / "render_task.py"
    render_text = render_task.read_text(encoding="utf-8")
    host = spec["results_host"]
    map_line = (
        f"    {host!r}: ({site!r}, "
        f"'download_current_{site}_search_page_images', 'navigate_{site}_search_page'),\n"
    )
    if map_line not in render_text:
        marker = "_SITE_TOOL_MAP = {\n"
        render_task.write_text(render_text.replace(marker, marker + map_line), encoding="utf-8")

    (generated / "INSTALLED.json").write_text(
        _json({
            "site_id": site,
            "root": str(root),
            "files": [str(path) for path in target_files],
            "backup_dir": str(backup),
        }) + "\n",
        encoding="utf-8",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Semi-automatic browser-use site adapter code generator")
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("generate", help="analyze three HTML sources and emit an adapter scaffold")
    command.add_argument("--url", required=True, help="site entry/home URL (used as fallback if --search-url is not given)")
    command.add_argument("--search-url", default=None, help="actual search results page URL (prefer this over --url for analysis)")
    command.add_argument("--home-html", help="saved home/landing HTML")
    command.add_argument("--search-html", required=True, help="saved search-results HTML")
    command.add_argument("--detail-html", required=True, help="saved item-detail HTML")
    command.add_argument("--site-id", help="override generated site id")
    command.add_argument("--site-label", help="human-readable site name")
    command.add_argument("--output", required=True, help="output directory for generated files")
    command.add_argument("--decisions", help="JSON decisions produced by the discovery agent")
    command.add_argument(
        "--install-root",
        help="install generated files and registry imports into this browser-use root",
    )
    command.set_defaults(func=generate)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        output = args.func(args)
    except (OSError, ValueError) as exc:
        print(f"codegen failed: {exc}", file=sys.stderr)
        return 1
    print(f"Generated adapter scaffold: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
