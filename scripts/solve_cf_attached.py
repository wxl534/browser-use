#!/usr/bin/env python
"""使用 Scrapling solver 附着到已有 browser-use 浏览器处理当前 Cloudflare 页面。"""

import argparse
import time


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--cdp-url', required=True)
    parser.add_argument('--target-url', default='')
    args = parser.parse_args()

    try:
        from scrapling.engines._browsers._stealth import StealthySession
    except ImportError as exc:
        print(f'❌ 当前解释器无法导入 Scrapling：{exc}', flush=True)
        return 2

    solver = None
    try:
        solver = StealthySession(
            cdp_url=args.cdp_url,
            headless=False,
            solve_cloudflare=True,
            timeout=120000,
            network_idle=True,
        )
        solver.start()
        pages = [page for context in solver.browser.contexts for page in context.pages]
        if not pages:
            print('❌ Scrapling 已附着，但当前浏览器没有可操作页面。', flush=True)
            return 3

        page = None
        if args.target_url:
            page = next((item for item in pages if item.url == args.target_url), None)
            if page is None:
                page = next((item for item in pages if item.url.startswith(args.target_url)), None)
        page = page or pages[-1]
        print(f'🔗 已附着当前 browser-use 页面：{page.url}', flush=True)

        initial_challenge = solver._detect_cloudflare(page.content())
        if not initial_challenge:
            print('ℹ️ 当前页面没有 Scrapling 可识别的 Cloudflare challenge，不执行处理。', flush=True)
            return 6

        # 这里调用的是 Scrapling 自己的挑战识别、等待和鼠标流程。
        # browser-use 不计算坐标，也不派发自己的点击事件。
        # 上游 solver 对英文标题有硬编码；请求英文后重新加载当前挑战，
        # 避免中文“请稍候”被误判为已经通过。
        if initial_challenge and 'just a moment' not in page.title().lower():
            page.set_extra_http_headers({'Accept-Language': 'en-US,en;q=0.9'})
            page.reload(wait_until='domcontentloaded', timeout=60000)
        page.wait_for_timeout(2000)
        try:
            solver._cloudflare_solver(page)
        except Exception as exc:
            if not is_navigation_transition(exc) and not is_challenge_control_timeout(exc):
                raise
            print('ℹ️ 验证页面已变化或验证控件消失，重新检查实际页面是否放行。', flush=True)

        # Scrapling 内部的“captcha is solved”只是内部流程结束，不能当作
        # 网站已经放行。必须确认标题、可见文本和 challenge iframe 都恢复。
        for check_no in range(1, 21):
            page.wait_for_timeout(1000)
            try:
                title = page.title().strip().lower()
                body_text = page.locator('body').inner_text(timeout=3000).strip().lower()
                challenge_type = solver._detect_cloudflare(page.content())
                ready = page.evaluate('document.readyState') in ('interactive', 'complete')
            except Exception as exc:
                if is_navigation_transition(exc):
                    continue
                raise
            challenge_visible = False
            for frame_locator in (
                'iframe[src*="challenges.cloudflare.com"]',
                'iframe[src*="turnstile"]',
                'iframe[title*="challenge" i]',
            ):
                locator = page.locator(frame_locator)
                if awaitable_count := getattr(locator, 'count', None):
                    try:
                        for index in range(locator.count()):
                            if locator.nth(index).is_visible():
                                challenge_visible = True
                                break
                    except Exception:
                        pass
                if challenge_visible:
                    break

            still_waiting = (
                'just a moment' in title
                or 'verify you are human' in body_text
                or 'checking if the site connection is secure' in body_text
                or 'verification successful' in body_text
                or 'waiting for' in title
                or '请稍候' in title
                or not body_text
                or not ready
                or challenge_visible
            )
            print(
                f'🔎 验证结果检查 {check_no}/20: title={title[:80]!r} '
                f'challenge={challenge_type or "none"} visible_iframe={challenge_visible}',
                flush=True,
            )
            if not still_waiting and not challenge_type:
                print('✅ Scrapling 已确认当前 browser-use 页面恢复，可以继续。', flush=True)
                return 0

        print('❌ Scrapling 处理流程结束，但当前页面仍是 Cloudflare challenge。', flush=True)
        return 4
    except Exception as exc:  # noqa: BLE001 - 子进程结果传回主工具
        print(f'❌ Scrapling 附着式 solver 异常：{type(exc).__name__}: {exc}', flush=True)
        return 5
    finally:
        if solver is not None and getattr(solver, 'playwright', None) is not None:
            try:
                solver.playwright.stop()
            except Exception:
                pass


def is_navigation_transition(error: Exception) -> bool:
    """Recognize transient document replacement errors, not browser disconnects."""
    message = str(error).lower()
    return any(fragment in message for fragment in (
        'page is navigating', 'execution context was destroyed',
        'cannot find context with specified id',
        'waiting for locator("body")',
    ))


def is_challenge_control_timeout(error: Exception) -> bool:
    """An expired challenge locator requires page rechecking, not assumed failure/success."""
    message = str(error).lower()
    return 'locator.bounding_box: timeout' in message and '.main-content p+div>div>div' in message


if __name__ == '__main__':
    raise SystemExit(main())
