"""让 Agent 调用 Scrapling 处理当前浏览器中的 Cloudflare 挑战。"""

import tools_registry as tr
from tools_registry import (
    ActionResult,
    _detect_human_verification,
    _run_scrapling_cloudflare_solver,
    tools,
)


class HandleCloudflareParams(tr.BaseModel):
    attempts: int = tr.Field(default=1, ge=1, le=5, description='附着式 Scrapling solver 的尝试次数')


@tools.action(
    description=(
        '检测当前页面是否有 Cloudflare/Turnstile 人机验证；有的话，'
        '让 Scrapling/Patchright 附着到当前 browser-use 浏览器和当前页面，'
        '使用 Scrapling 自己的 solver 完成人机验证。不要导出或注入 Cookie。'
    ),
    param_model=HandleCloudflareParams,
)
async def handle_cloudflare(params: HandleCloudflareParams, browser_session):
    state = await _detect_human_verification(browser_session)
    if not state.get('is_challenge'):
        return ActionResult(extracted_content='当前页面未检测到 Cloudflare 挑战，可以继续。', include_in_memory=True)

    solved = await _run_scrapling_cloudflare_solver(browser_session, attempts=params.attempts)
    if solved:
        return ActionResult(
            extracted_content='✅ Scrapling 已附着到当前 browser-use 页面并完成 Cloudflare 处理，可以继续任务。',
            include_in_memory=True,
            long_term_memory='Cloudflare 已由附着式 Scrapling solver 在当前浏览器页面处理完成。',
        )
    return ActionResult(error='Scrapling 附着式 solver 未能通过当前 Cloudflare 挑战，请检查代理或人工处理。')
