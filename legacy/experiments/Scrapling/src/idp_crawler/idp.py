from __future__ import annotations

import re
from urllib.parse import urlencode, urlparse, parse_qs

from .identity import unique_image_urls
from .models import SearchItem


def build_search_url(keyword: str, page: int = 1) -> str:
    return "https://idp.bl.uk/collection/?" + urlencode({"term": " ".join(keyword.split()), "limit": 50, "page": max(1, page)})


def parse_search_url(url: str) -> tuple[str, int, int]:
    query = parse_qs(urlparse(url).query)
    try: page = max(1, int(query.get("page", [1])[0]))
    except ValueError: page = 1
    try: limit = int(query.get("limit", [50])[0])
    except ValueError: limit = 50
    return query.get("term", [""])[0], page, limit


def parse_search_html(html: str, *, page: int) -> list[SearchItem]:
    """Deterministic fallback parser for serialized result HTML."""
    items: list[SearchItem] = []
    seen: set[str] = set()
    for href, label in re.findall(r'<a[^>]+href=["\']([^"\']*/collection/[A-Fa-f0-9]{24,64}/?)["\'][^>]*>(.*?)</a>', html, re.I | re.S):
        match = re.search(r"/collection/([A-Fa-f0-9]{24,64})", href)
        if not match:
            continue
        item_id = match.group(1).upper()
        if item_id in seen:
            continue
        seen.add(item_id)
        title = re.sub(r"<[^>]+>", " ", label)
        items.append(SearchItem(item_id=item_id, detail_url="https://idp.bl.uk/collection/" + item_id + "/", title=" ".join(title.split()), source_index=len(items)))
    return items


def verify_search_state(url: str, *, expected_keyword: str, expected_page: int) -> None:
    keyword, page, limit = parse_search_url(url)
    if keyword != " ".join(expected_keyword.split()) or page != expected_page or limit != 50:
        raise RuntimeError(f"search settings not verified: {url}")
