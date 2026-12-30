from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator


@asynccontextmanager
async def browser_session(*, headless: bool = True, proxy: str | None = None) -> AsyncIterator[Any]:
    """Create a Scrapling browser session only when a live run requests it."""
    try:
        from scrapling.fetchers import AsyncStealthySession
    except ImportError as exc:
        raise RuntimeError("Scrapling fetchers are not installed; install the project's dependencies") from exc
    kwargs: dict[str, Any] = {"headless": headless}
    if proxy:
        kwargs["proxy"] = proxy
    async with AsyncStealthySession(**kwargs) as session:
        yield session
