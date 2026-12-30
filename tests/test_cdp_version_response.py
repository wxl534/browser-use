"""Local CDP requests bypass proxies and HTTP errors are not decoded as JSON."""
from unittest.mock import AsyncMock

import httpx
import pytest

from browser_use import Browser


@pytest.mark.asyncio
@pytest.mark.parametrize('url,trust_env', [
    ('http://127.0.0.1:9222', False),
    ('http://localhost:9222', False),
    ('http://[::1]:9222', False),
    ('https://remote.example.org', True),
])
async def test_version_http_failure(monkeypatch, url, trust_env):
    captured = {}
    response = httpx.Response(502, text='Bad Gateway', request=httpx.Request('GET', url + '/json/version'))
    client = AsyncMock()
    client.get.return_value = response
    client.__aenter__.return_value = client
    def factory(**kwargs):
        captured.update(kwargs)
        return client
    monkeypatch.setattr(httpx, 'AsyncClient', factory)
    browser = Browser(cdp_url=url)
    with pytest.raises(httpx.HTTPStatusError):
        await browser.connect()
    assert captured['trust_env'] is trust_env
