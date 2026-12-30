#!/usr/bin/env python
"""LOC (Library of Congress) 爬虫启动脚本.

用法:
  # 渲染 task.md 并启动爬虫
  python scripts/run_loc_scraper.py

  # 仅渲染 task.md (不改配置)
  python scripts/run_loc_scraper.py --render-only

  # 自定义关键词和目标数量
  python scripts/run_loc_scraper.py --keyword "temple art" --target 200

  # 仅渲染,打印到 stdout
  python scripts/render_task.py --print
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BASE_DIR.parent.parent
sys.path.insert(0, str(PROJECT_DIR))
from core.paths import TASK_DIR
from scripts.render_task import load_config, normalize_config, render_to_task

CONFIG_FILE = BASE_DIR / 'task_config.json'
TASK_FILE = TASK_DIR / 'loc_preview.md'


def render_task(keyword=None, target=None):
    cfg = load_config(CONFIG_FILE)
    if keyword is not None:
        cfg['keyword'] = keyword
    if target is not None:
        cfg['target_count'] = target
    cfg.update(site_id='loc', site_url='https://www.loc.gov/photos/')
    cfg = normalize_config(cfg)
    render_to_task(cfg, output=TASK_FILE)
    return cfg


def run_scraper(cfg, *, resume=False):
    return subprocess.call(
        [
            sys.executable,
            str(PROJECT_DIR / 'runner.py'),
            '--operation',
            'crawl',
            '--site',
            cfg['site_url'],
            '--keyword',
            cfg['keyword'],
            '--target',
            str(cfg['target_count']),
            '--resume' if resume else '--new-run',
        ],
        cwd=PROJECT_DIR,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='LOC (Library of Congress) 爬虫启动脚本')
    parser.add_argument('--keyword', type=str, default=None, help='搜索关键词')
    parser.add_argument('--target', type=int, default=None, help='目标下载数量')
    parser.add_argument('--resume', action='store_true', help='从 LOC 断点续跑')
    parser.add_argument('--render-only', action='store_true', help='仅渲染 task.md,不启动爬虫')
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    # 渲染 task.md
    cfg = render_task(keyword=args.keyword, target=args.target)
    print(
        json.dumps(
            {
                'task_file': str(TASK_FILE),
                'keyword': cfg['keyword'],
                'target_count': cfg['target_count'],
                'site_url': cfg['site_url'],
                'mode': cfg['mode'],
            },
            ensure_ascii=False,
            indent=2,
        )
    )

    if args.render_only:
        print('[OK] task.md rendered, skipping scraper (--render-only)')
        return 0

    return run_scraper(cfg, resume=args.resume)


if __name__ == '__main__':
    raise SystemExit(main())
