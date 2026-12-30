from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

VALID_SAMESITE = {"Strict", "Lax", "None"}


def normalize_cookies(raw: Any) -> list[dict[str, Any]]:
    result = []
    for value in raw or ():
        cookie = dict(value)
        if not cookie.get("name") or not cookie.get("domain"):
            continue
        result.append({
            "name": str(cookie["name"]), "value": str(cookie.get("value", "")),
            "domain": str(cookie["domain"]), "path": str(cookie.get("path", "/")),
            "expires": cookie.get("expires", -1), "httpOnly": bool(cookie.get("httpOnly", False)),
            "secure": bool(cookie.get("secure", False)),
            "sameSite": cookie.get("sameSite") if cookie.get("sameSite") in VALID_SAMESITE else "Lax",
        })
    return result


def cf_expiry(state: dict[str, Any]) -> float | None:
    for cookie in state.get("cookies", []):
        if cookie.get("name") == "cf_clearance" and isinstance(cookie.get("expires"), (int, float)) and cookie["expires"] > 0:
            return float(cookie["expires"])
    value = state.get("_meta", {}).get("cf_clearance_expires")
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def load_valid_state(path: Path, *, refresh_margin: int = 180) -> dict[str, Any] | None:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict) or not any(c.get("name") == "cf_clearance" for c in state.get("cookies", [])):
        return None
    expiry = cf_expiry(state)
    if expiry is not None and expiry <= time.time() + refresh_margin:
        return None
    return state


def user_agent(state: dict[str, Any] | None) -> str | None:
    value = (state or {}).get("_meta", {}).get("user_agent")
    return str(value) if value else None


async def acquire_state(*, url: str, output: Path, headless: bool, proxy: str | None, timeout_seconds: float) -> dict[str, Any]:
    from scrapling.fetchers import StealthyFetcher

    started = time.time()
    response = await StealthyFetcher.async_fetch(url, headless=headless, solve_cloudflare=True,
                                                  network_idle=True, timeout=int(timeout_seconds * 1000), proxy=proxy)
    cookies = normalize_cookies(getattr(response, "cookies", ()))
    expiry = next((float(c["expires"]) for c in cookies if c["name"] == "cf_clearance" and isinstance(c.get("expires"), (int, float)) and c["expires"] > 0), None)
    headers = getattr(response, "request_headers", {}) or {}
    state = {"cookies": cookies, "origins": [], "_meta": {
        "source": "scrapling.StealthyFetcher", "url": url, "status": getattr(response, "status", None),
        "user_agent": headers.get("user-agent") or headers.get("User-Agent"), "fetched_at": int(started),
        "cf_clearance_present": any(c["name"] == "cf_clearance" for c in cookies),
        "cf_clearance_expires": expiry, "proxy": proxy,
    }}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    if not state["_meta"]["cf_clearance_present"]:
        raise RuntimeError(f"Scrapling returned HTTP {getattr(response, 'status', None)} without cf_clearance")
    return state


async def ensure_state(*, url: str, output: Path, enabled: bool, headless: bool, proxy: str | None,
                       timeout_seconds: float, refresh_margin: int, force: bool = False) -> dict[str, Any] | None:
    if not enabled:
        return None
    if not force:
        state = load_valid_state(output, refresh_margin=refresh_margin)
        if state:
            return state
    return await acquire_state(url=url, output=output, headless=headless, proxy=proxy, timeout_seconds=timeout_seconds)


def cookie_header_for_url(state: dict[str, Any] | None, url: str) -> str:
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()
    pairs = []
    for cookie in (state or {}).get("cookies", []):
        domain = str(cookie.get("domain", "")).lstrip(".").lower()
        if domain and (host == domain or host.endswith("." + domain)):
            pairs.append(f"{cookie['name']}={cookie['value']}")
    return "; ".join(pairs)
