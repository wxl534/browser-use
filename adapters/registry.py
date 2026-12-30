"""适配器解析:根据当前结果页 URL 选用合适的 SiteAdapter.

优先级:
1. 内置 IDPAdapter(idp.bl.uk).
2. site_profiles/*.json 里每个 profile 生成的 ConfigIIIFAdapter,按 is_results_url 命中.
3. 兜底仍返回 IDPAdapter,保证既有行为不变.

profile 目录用相对路径(相对本文件),不硬编码绝对地址.
"""
from __future__ import annotations

import json
import os
from typing import Any

from adapters.base import SiteAdapter
from adapters.generic_config import ConfigIIIFAdapter
from adapters.idp import IDPAdapter
from adapters.huntington import HuntingtonAdapter

try:
    from adapters.loc import LOCAdapter
except ImportError:
    LOCAdapter = None  # type: ignore[misc,assignment]

try:
    from kyohaku.go.adapters.kyohaku import KyohakuAdapter
except ImportError:
    try:
        from adapters.kyohaku import KyohakuAdapter
    except ImportError:
        KyohakuAdapter = None  # type: ignore[misc,assignment]

try:
    from adapters.cadai import CADAIAdapter
except ImportError:
    CADAIAdapter = None  # type: ignore[misc,assignment]

try:
    from adapters.lzp360 import Lzp360Adapter
except ImportError:
    Lzp360Adapter = None  # type: ignore[misc,assignment]


try:
    from adapters.nlc_rubbings import NlcRubbingsAdapter
except ImportError:
    NlcRubbingsAdapter = None  # type: ignore[misc,assignment]


_PROFILE_DIR = os.path.join(os.path.dirname(__file__), 'site_profiles')


def load_config_adapters() -> list[ConfigIIIFAdapter]:
    """读取 site_profiles/*.json,构造全部 ConfigIIIFAdapter.坏 profile 跳过."""
    adapters: list[ConfigIIIFAdapter] = []
    if not os.path.isdir(_PROFILE_DIR):
        return adapters
    for name in sorted(os.listdir(_PROFILE_DIR)):
        if not name.endswith('.json'):
            continue
        path = os.path.join(_PROFILE_DIR, name)
        try:
            with open(path, 'r', encoding='utf-8') as fh:
                profile = json.load(fh)
            adapters.append(ConfigIIIFAdapter(profile))
        except (OSError, ValueError):
            continue
    return adapters


def resolve_configured_adapter(site_id: str, site_url: str) -> SiteAdapter:
    """Resolve a configured site without requiring a search-results URL or falling back to IDP."""
    from urllib.parse import urlparse

    host = (urlparse(site_url).hostname or '').lower()
    classes = (IDPAdapter, LOCAdapter, KyohakuAdapter, CADAIAdapter, HuntingtonAdapter,
               Lzp360Adapter, NlcRubbingsAdapter, CommonsWikimediaOrgAdapter)
    candidates = [cls() for cls in classes if cls is not None] + load_config_adapters()
    for adapter in candidates:
        if adapter.site_id != site_id:
            continue
        if any(host == suffix or host.endswith('.' + suffix)
               for suffix in adapter.default_host_suffixes()):
            return adapter
        raise ValueError(f'Configured site {site_id!r} does not own host {host!r}')
    raise ValueError(f'Unknown configured site: {site_id!r}')


def resolve_adapter(current_url: str) -> SiteAdapter:
    """按当前 URL 选 adapter;命中配置站点用 ConfigIIIFAdapter,否则回退 IDP."""
    huntington = HuntingtonAdapter()
    if current_url and huntington.is_results_url(current_url):
        return huntington
    idp = IDPAdapter()
    if current_url and idp.is_results_url(current_url):
        return idp
    if LOCAdapter is not None:
        loc = LOCAdapter()
        if current_url and loc.is_results_url(current_url):
            return loc
    if KyohakuAdapter is not None:
        kyohaku = KyohakuAdapter()
        if current_url and kyohaku.is_results_url(current_url):
            return kyohaku
    if CADAIAdapter is not None:
        cadai = CADAIAdapter()
        if current_url and cadai.is_results_url(current_url):
            return cadai
    if Lzp360Adapter is not None:
        generated = Lzp360Adapter()
        if current_url and generated.is_results_url(current_url):
            return generated
    if NlcRubbingsAdapter is not None:
        generated = NlcRubbingsAdapter()
        if current_url and generated.is_results_url(current_url):
            return generated
    if CommonsWikimediaOrgAdapter is not None:
        generated = CommonsWikimediaOrgAdapter()
        if current_url and generated.is_results_url(current_url):
            return generated
    for adapter in load_config_adapters():
        if current_url and adapter.is_results_url(current_url):
            return adapter
    return idp


async def resolve_adapter_for_session(browser_session: Any) -> SiteAdapter:
    """从浏览器会话读当前 URL 再解析 adapter."""
    from tools_registry import _current_browser_url
    try:
        current_url = await _current_browser_url(browser_session)
    except Exception:
        current_url = ''
    return resolve_adapter(current_url)

try:
    from adapters.commons_wikimedia_org import CommonsWikimediaOrgAdapter
except ImportError:
    CommonsWikimediaOrgAdapter = None
