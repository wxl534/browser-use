from __future__ import annotations

import asyncio
import json
from pathlib import Path

import aiohttp

from .cf import cookie_header_for_url, ensure_state, user_agent
from .downloader import ImageDownloader
from .idp import build_search_url, parse_search_html, verify_search_state
from .iiif import parse_manifest
from .models import CrawlerConfig, RunSummary
from .storage import Store


async def _verify_controls(page: object) -> None:
    """Verify live controls in the browser DOM, including open shadow roots."""
    result = await page.evaluate("""() => {
      const roots = [document];
      for (let i = 0; i < roots.length; i++) {
        for (const node of roots[i].querySelectorAll('*')) if (node.shadowRoot) roots.push(node.shadowRoot);
      }
      const all = selector => roots.flatMap(root => [...root.querySelectorAll(selector)]);
      const label = node => [node.getAttribute('aria-label'), node.textContent, ...(node.labels ? [...node.labels].map(x => x.textContent) : [])].filter(Boolean).join(' ');
      const size = all('select').find(node => node.name === 'limit' || [...node.options].some(o => o.value === '50'));
      const valid = !!size && String(size.value) === '50';
      if (valid) document.documentElement.setAttribute('data-idp-search-verified', 'true');
      return {valid, size: size ? String(size.value) : null};
    }""")
    if not result or not result.get("valid"):
        raise RuntimeError(f"IDP live controls were not verified: {result}")


async def run(config: CrawlerConfig) -> RunSummary:
    """Run a bounded deterministic crawl; stop with an explicit status on page blockage."""
    run_dir = Path(config.output)
    store = Store(run_dir)
    run_id = store.create_or_resume(config)
    successes_before = store.count_successes(run_id)
    successes = successes_before
    failures = 0
    state_path = Path(config.cf_storage_state) if config.cf_storage_state else run_dir / "cf_storage.json"
    try:
        from scrapling.fetchers import StealthyFetcher

        async def setup(page: object) -> None:
            await _verify_controls(page)

        url = build_search_url(config.keyword, 1)
        state = await ensure_state(url=config.cf_url, output=state_path, enabled=config.cf_enabled,
                                   headless=config.headless, proxy=config.proxy,
                                   timeout_seconds=config.timeout_seconds,
                                   refresh_margin=config.cf_refresh_margin_seconds)
        fetch_kwargs = {"headless": config.headless, "proxy": config.proxy,
                        "page_action": setup, "timeout": int(config.timeout_seconds * 1000),
                        "solve_cloudflare": config.cf_enabled, "network_idle": True}
        if state:
            fetch_kwargs["cookies"] = state.get("cookies", [])
            if user_agent(state):
                fetch_kwargs["useragent"] = user_agent(state)
        response = await StealthyFetcher.async_fetch(url, **fetch_kwargs)
        if response.status in {403, 429} and config.cf_enabled and config.cf_refresh_retries:
            state = await ensure_state(url=config.cf_url, output=state_path, enabled=True,
                                       headless=config.headless, proxy=config.proxy,
                                       timeout_seconds=config.timeout_seconds,
                                       refresh_margin=config.cf_refresh_margin_seconds, force=True)
            fetch_kwargs["cookies"] = state.get("cookies", []) if state else []
            if user_agent(state):
                fetch_kwargs["useragent"] = user_agent(state)
            response = await StealthyFetcher.async_fetch(url, **fetch_kwargs)
        if response.status != 200:
            raise RuntimeError(f"IDP search HTTP {response.status}")
        verify_search_state(str(response.url), expected_keyword=config.keyword, expected_page=1)
        items = parse_search_html(response.body.decode("utf-8", errors="replace"), page=1)
        store.db.execute("INSERT OR REPLACE INTO pages(run_id,page,status,item_count) VALUES(?,1,'parsed',?)", (run_id, len(items)))
        store.db.commit()
        if not items:
            raise RuntimeError("verified page contained no parseable collection items")
        downloader = ImageDownloader(run_dir, concurrency=config.http_concurrency, timeout=config.timeout_seconds, delay=config.delay_seconds)
        headers = {"Referer": url}
        if user_agent(state):
            headers["User-Agent"] = user_agent(state)
        async with aiohttp.ClientSession(timeout=downloader.timeout, headers=headers) as http:
            for item in items:
                if store.count_successes(run_id) >= config.target_count:
                    break
                manifest_url = item.manifest_url or f"https://data.idp.bl.uk/iiif/3/manifest/{item.item_id}"
                request_headers = {}
                cookie_header = cookie_header_for_url(state, manifest_url)
                if cookie_header:
                    request_headers["Cookie"] = cookie_header
                manifest_response = await http.get(manifest_url, allow_redirects=False, headers=request_headers)
                if manifest_response.status != 200:
                    failures += 1
                    store.record_failure(run_id, "manifest", item.item_id, f"HTTP {manifest_response.status}")
                    continue
                try:
                    images = parse_manifest(json.loads(await manifest_response.text()), source_url=manifest_url)
                except Exception as exc:
                    failures += 1
                    store.record_failure(run_id, "manifest", item.item_id, str(exc))
                    continue
                for image in images[:config.images_per_item]:
                    if store.count_successes(run_id) >= config.target_count or not store.reserve_image(run_id, image.image_id, item.title, image.url, store.count_successes(run_id) + 1):
                        continue
                    result = await downloader.download(http, image.url, title=item.title, sequence=store.count_successes(run_id) + 1)
                    if result.status == "committed":
                        store.commit_image(run_id, image.image_id, result.file_name or "", result.file_path or "", result.file_size, result.sha256 or "")
                    else:
                        failures += 1
                        store.record_failure(run_id, "download", image.image_id, result.error or "download failed")
        status = "target_reached" if store.count_successes(run_id) >= config.target_count else "result_exhausted"
    except Exception as exc:
        failures += 1
        store.record_failure(run_id, "blocked", "search", str(exc))
        status = "blocked"
    finally:
        successes = store.count_successes(run_id)
        store.db.execute("UPDATE runs SET status=? WHERE run_id=?", (status, run_id))
        store.db.commit()
        store.close()
    return RunSummary(run_id=run_id, status=status, unique_successes=successes, target_count=config.target_count, failures=failures, remaining=max(0, config.target_count - successes))
