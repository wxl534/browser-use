from __future__ import annotations

import hashlib
import re
from urllib.parse import urlparse, urlunparse


def normalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", parsed.query, ""))


def image_identity(url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname and parsed.hostname.lower() == "data.idp.bl.uk":
        match = re.search(r"/image/iiif/\d/([A-Fa-f0-9]{24,64})(?:/|$)", parsed.path)
        if not match:
            match = re.search(r"(?:/|_)([A-Fa-f0-9]{24,64})\.[A-Za-z]+$", parsed.path)
        if match:
            return "idp-image:" + match.group(1).upper()
    return "url:" + normalize_url(url)


def source_hash(url: str) -> str:
    return hashlib.sha256(image_identity(url).encode()).hexdigest()


def unique_image_urls(urls: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for url in sorted(urls, key=lambda value: (0 if "/full/max/" in value else 1, value)):
        key = image_identity(url)
        if key not in seen:
            seen.add(key)
            result.append(url)
    return result
