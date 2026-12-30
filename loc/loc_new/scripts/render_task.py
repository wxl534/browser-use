#!/usr/bin/env python
"""为 LOC 站点渲染 task.md.

用法:
  python scripts/render_task.py                           # 读取 task_config.json → task.md
  python scripts/render_task.py --keyword "temple art"    # 覆盖搜索词
  python scripts/render_task.py --target 200              # 覆盖目标数量
  python scripts/render_task.py --print                   # 打印到 stdout,不写文件
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent.parent
TASK_FILE = BASE_DIR / 'task.md'
TEMPLATE_FILE = BASE_DIR.parent.parent / 'configs/templates/task_template.md'
CONFIG_FILE = BASE_DIR / 'task_config.json'

DEFAULT_CONFIG: dict = {
    'keyword': 'china buddhist',
    'target_count': 100,
    'site_url': 'https://www.loc.gov/photos/',
    'site_label': 'LOC Photos',
    'site_id': 'loc',
    'allowed_hosts': ['loc.gov', 'tile.loc.gov', 'cdn.loc.gov'],
    'mode': 'idp_batch',
    'force_generic': False,
    'item_selector': '',
}


def _resolve_site_tools(site_url: str, site_id_cfg: str) -> tuple[str, str, str]:
    from urllib.parse import urlparse
    host = (urlparse(site_url).hostname or '').lower().lstrip('www.')
    _map = {
        'idp.bl.uk': ('idp', 'download_current_idp_search_page_images', 'navigate_idp_search_page'),
        'www.loc.gov': ('loc', 'download_current_loc_search_page_images', 'navigate_loc_search_page'),
        'loc.gov': ('loc', 'download_current_loc_search_page_images', 'navigate_loc_search_page'),
    }
    for key, val in _map.items():
        check = key.lstrip('www.')
        if host == check or host.endswith('.' + check):
            return val
    sid = site_id_cfg.lower().strip() if site_id_cfg else 'idp'
    return (sid, f'download_current_{sid}_search_page_images', f'navigate_{sid}_search_page')


def title_prefix_from_keyword(keyword: str) -> str:
    return re.sub(r'[^0-9A-Za-z]+', '_', (keyword or '').lower()).strip('_') or 'loc_image'


def site_label_from_url(site_url: str) -> str:
    host = (urlparse((site_url or '').strip()).hostname or '').strip()
    return host or '目标站点'


def load_config(path: Path = CONFIG_FILE) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except json.JSONDecodeError:
            data = {}
        if isinstance(data, dict):
            for key in DEFAULT_CONFIG:
                if key in data:
                    cfg[key] = data[key]
    return cfg


def save_config(cfg: dict, path: Path = CONFIG_FILE) -> None:
    persisted = {key: cfg[key] for key in DEFAULT_CONFIG}
    path.write_text(json.dumps(persisted, ensure_ascii=False, indent=2), encoding='utf-8')


def normalize_config(cfg: dict) -> dict:
    cfg = dict(cfg)
    cfg['keyword'] = re.sub(r'\s+', ' ', str(cfg.get('keyword', ''))).strip() or DEFAULT_CONFIG['keyword']
    try:
        cfg['target_count'] = max(1, int(cfg.get('target_count', DEFAULT_CONFIG['target_count'])))
    except (TypeError, ValueError):
        cfg['target_count'] = DEFAULT_CONFIG['target_count']
    cfg['site_url'] = str(cfg.get('site_url', '') or DEFAULT_CONFIG['site_url']).strip()
    if cfg.get('mode') not in ('idp_batch', 'generic_per_item'):
        cfg['mode'] = DEFAULT_CONFIG['mode']
    cfg['force_generic'] = bool(cfg.get('force_generic', False))
    hosts = cfg.get('allowed_hosts') or []
    if isinstance(hosts, str):
        hosts = [h.strip() for h in hosts.split(',')]
    cfg['allowed_hosts'] = [h.strip().lower() for h in hosts if h and h.strip()]
    cfg['item_selector'] = str(cfg.get('item_selector', '') or '').strip()
    cfg['site_label'] = str(cfg.get('site_label', '') or '').strip()
    cfg['site_id'] = str(cfg.get('site_id', '') or '').strip()
    return cfg


def build_context(cfg: dict) -> dict:
    cfg = normalize_config(cfg)
    ctx = dict(cfg)
    ctx['title_prefix'] = title_prefix_from_keyword(cfg['keyword'])
    ctx['site_label'] = cfg['site_label'] or site_label_from_url(cfg['site_url'])
    ctx['allowed_hosts_json'] = json.dumps(cfg['allowed_hosts'], ensure_ascii=False)
    ctx['is_batch'] = cfg['mode'] == 'idp_batch'
    ctx['is_generic'] = cfg['mode'] == 'generic_per_item'
    ctx['force_generic_value'] = 'true' if cfg['force_generic'] else 'false'
    sid, batch, navig = _resolve_site_tools(cfg['site_url'], cfg.get('site_id', ''))
    ctx['site_id'] = sid
    ctx.update(page_size=50, standard_search=True, is_huntington=False)
    ctx['batch_tool'] = batch
    ctx['navigate_tool'] = navig
    return ctx


_IF_BLOCK = re.compile(
    r'\{\{#if (\w+)\}\}\n?((?:(?!\{\{#if |\{\{/if\}\}).)*?)\{\{/if\}\}',
    re.DOTALL,
)
_VAR = re.compile(r'\{\{\s*(\w+)\s*\}\}')


def render(template: str, ctx: dict) -> str:
    def strip_blocks(text: str) -> str:
        def repl(match: re.Match) -> str:
            key, body = match.group(1), match.group(2)
            return body if ctx.get(key) else ''
        prev = None
        while prev != text:
            prev = text
            text = _IF_BLOCK.sub(repl, text)
        return text

    def sub_vars(match: re.Match) -> str:
        return str(ctx.get(match.group(1), ''))

    text = strip_blocks(template)
    text = _VAR.sub(sub_vars, text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text


def apply_overrides(cfg: dict, args: argparse.Namespace) -> dict:
    cfg = dict(cfg)
    if args.keyword is not None:
        cfg['keyword'] = args.keyword
    if args.target is not None:
        cfg['target_count'] = args.target
    if args.site is not None:
        cfg['site_url'] = args.site
    if args.allowed_hosts is not None:
        cfg['allowed_hosts'] = [h.strip() for h in args.allowed_hosts.split(',') if h.strip()]
    if args.mode is not None:
        cfg['mode'] = args.mode
    return normalize_config(cfg)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Render LOC task.md from task_template.md + task_config.json')
    parser.add_argument('--keyword', type=str, default=None, help='搜索关键词')
    parser.add_argument('--target', type=int, default=None, help='目标有效下载总数')
    parser.add_argument('--site', type=str, default=None, help='目标站点首页 URL')
    parser.add_argument('--allowed-hosts', type=str, default=None, help='允许域名后缀白名单,逗号分隔')
    parser.add_argument('--mode', choices=('idp_batch', 'generic_per_item'), default=None)
    parser.add_argument('--print', action='store_true', help='渲染到 stdout,不写文件')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cfg = apply_overrides(load_config(), args)
    template = TEMPLATE_FILE.read_text(encoding='utf-8')
    rendered = render(template, build_context(cfg))
    if args.print:
        print(rendered)
        return 0
    save_config(cfg)
    TASK_FILE.write_text(rendered, encoding='utf-8')
    print(json.dumps({
        'rendered': str(TASK_FILE),
        'config': str(CONFIG_FILE),
        'keyword': cfg['keyword'],
        'target_count': cfg['target_count'],
        'site_url': cfg['site_url'],
        'mode': cfg['mode'],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
