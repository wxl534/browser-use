#!/usr/bin/env python
"""使用 Scrapling StealthyFetcher 获取 Cloudflare cf_clearance。

只有成功取得非空的 ``cf_clearance`` 才会写入 storage_state 并退出。
网络异常、403/429、没有 cf_clearance 的响应都会持续重试；按 Ctrl+C 可停止。
"""

import json
import os
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_URL = 'https://www.loc.gov/photos/?q=temple'
DEFAULT_STORAGE = BASE_DIR.parent / 'cf_storage.json'
_VALID_SAMESITE = {'Strict', 'Lax', 'None'}


def _env(name: str, default: str = '') -> str:
    return os.environ.get(name, default).strip()


def _truthy(value: str) -> bool:
    return value.lower() in {'1', 'true', 'yes', 'on'}


def _build_proxy():
    """从 BROWSER_USE_PROXY_* 环境变量构造 Scrapling 的代理参数。"""
    server = _env('BROWSER_USE_PROXY_SERVER')
    if not server:
        return None
    username = _env('BROWSER_USE_PROXY_USERNAME')
    password = _env('BROWSER_USE_PROXY_PASSWORD')
    if username or password:
        return {'server': server, 'username': username, 'password': password}
    return server


def _normalize_cookies(raw_cookies) -> list:
    """把 Scrapling/Playwright cookies 规整成 storage_state 格式。"""
    cookies = []
    for raw_cookie in raw_cookies or ():
        cookie = dict(raw_cookie)
        same_site = cookie.get('sameSite', 'Lax')
        if same_site not in _VALID_SAMESITE:
            same_site = 'Lax'
        cookies.append(
            {
                'name': cookie.get('name', ''),
                'value': cookie.get('value', ''),
                'domain': cookie.get('domain', ''),
                'path': cookie.get('path', '/'),
                'expires': cookie.get('expires', -1),
                'httpOnly': bool(cookie.get('httpOnly', False)),
                'secure': bool(cookie.get('secure', False)),
                'sameSite': same_site,
            }
        )
    return cookies


def _cf_clearance_expiry(cookies) -> float | None:
    for cookie in cookies:
        if cookie['name'] == 'cf_clearance':
            expires = cookie.get('expires', -1)
            return expires if isinstance(expires, (int, float)) and expires > 0 else None
    return None


def _capture_once(fetcher, *, url: str, headless: bool, timeout_ms: int, proxy):
    """执行一次取证，返回 storage_state 和本次结果。"""
    started = time.time()
    response = fetcher.fetch(
        url,
        headless=headless,
        solve_cloudflare=True,
        network_idle=True,
        timeout=timeout_ms,
        proxy=proxy,
    )
    status = getattr(response, 'status', None)
    cookies = _normalize_cookies(getattr(response, 'cookies', ()))
    has_cf = any(cookie['name'] == 'cf_clearance' and cookie['value'] for cookie in cookies)
    expiry = _cf_clearance_expiry(cookies)
    request_headers = getattr(response, 'request_headers', None) or {}
    user_agent = request_headers.get('user-agent') or request_headers.get('User-Agent')
    storage_state = {
        'cookies': cookies,
        'origins': [],
        '_meta': {
            'source': 'scrapling.StealthyFetcher',
            'url': url,
            'status': status,
            'user_agent': user_agent,
            'fetched_at': int(started),
            'fetched_at_iso': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(started)),
            'cf_clearance_present': has_cf,
            'cf_clearance_expires': expiry,
            'proxy': (proxy if isinstance(proxy, str) else (proxy or {}).get('server')) if proxy else None,
        },
    }
    return storage_state, status, has_cf, expiry, user_agent, time.time() - started


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else (_env('BROWSER_USE_CF_URL') or DEFAULT_URL)
    out_path = Path(_env('BROWSER_USE_STORAGE_STATE') or DEFAULT_STORAGE)
    headless = _truthy(_env('BROWSER_USE_CF_HEADLESS', 'false'))
    timeout_ms = int(_env('BROWSER_USE_CF_TIMEOUT_MS', '60000') or '60000')
    retry_delay = max(0.0, float(_env('BROWSER_USE_CF_RETRY_DELAY_SECONDS', '10') or '10'))
    proxy = _build_proxy()

    try:
        from scrapling.fetchers import StealthyFetcher
    except ImportError as exc:
        print(
            '❌ 无法导入 scrapling。请用安装了 scrapling[fetchers] 的解释器运行本脚本，'
            f'当前解释器：{sys.executable}\n     原始错误：{exc}'
        )
        return 1

    print('🛡️  方案C 取证开始：用 Scrapling StealthyFetcher 通过 Cloudflare')
    print(f'     url={url}')
    print(f'     headless={headless}  timeout_ms={timeout_ms}')
    print(f'     retry_delay={retry_delay:g}s')
    if proxy:
        shown = proxy if isinstance(proxy, str) else proxy.get('server')
        print(f'     proxy={shown}（取证与 browser-use 必须同一出口 IP）')
    else:
        print('     proxy=(直连，未设 BROWSER_USE_PROXY_SERVER)')

    attempt = 0
    while True:
        attempt += 1
        print(f'\n🔁 第 {attempt} 次取证（失败后 {retry_delay:g}s 重试，Ctrl+C 可停止）')
        try:
            storage_state, status, has_cf, expiry, user_agent, elapsed = _capture_once(
                StealthyFetcher,
                url=url,
                headless=headless,
                timeout_ms=timeout_ms,
                proxy=proxy,
            )
        except KeyboardInterrupt:
            print('\n⏹️ 已手动停止，不写入失败结果。')
            return 130
        except Exception as exc:  # noqa: BLE001 - 网络/反爬失败都继续重试
            print(f'❌ 第 {attempt} 次取证异常：{type(exc).__name__}: {exc}')
            time.sleep(retry_delay)
            continue

        print(f'     HTTP status={status}  cookies={len(storage_state["cookies"])}  用时={elapsed:.1f}s')
        print(f'     User-Agent={user_agent or "(未捕获)"}')
        if has_cf:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(storage_state, indent=2, ensure_ascii=False), encoding='utf-8')
            print(f'     写入 storage_state → {out_path}')
            when = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(expiry)) if expiry else '未知'
            print(f'✅ 已取得 cf_clearance（过期约 {when}），取证成功。')
            return 0

        print(f'⚠️ 第 {attempt} 次未取得 cf_clearance（HTTP {status}），不写入失败结果。')
        if status in {403, 429}:
            print('   当前出口 IP 可能被 Cloudflare 信誉层拦截；如持续失败，请配置住宅代理。')
        time.sleep(retry_delay)


if __name__ == '__main__':
    raise SystemExit(main())
