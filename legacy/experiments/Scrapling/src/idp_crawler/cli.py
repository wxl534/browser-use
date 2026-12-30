from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from .models import CrawlerConfig
from .storage import Store


def _config_from_args(args: argparse.Namespace) -> CrawlerConfig:
    if not args.keyword or args.target is None:
        raise SystemExit("non-interactive run requires --keyword and --target")
    return CrawlerConfig(keyword=args.keyword, target_count=args.target, output=args.output,
                         proxy=args.proxy, cf_url=args.cf_url,
                         cf_storage_state=args.cf_storage_state,
                         cf_enabled=not args.no_cf)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="idp-crawler")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--keyword")
    run.add_argument("--target", type=int)
    run.add_argument("--output", default="data/runs/idp")
    run.add_argument("--proxy")
    run.add_argument("--cf-url", default="https://idp.bl.uk/collection/?term=temple&limit=50")
    run.add_argument("--cf-storage-state")
    run.add_argument("--no-cf", action="store_true")
    validate = sub.add_parser("validate")
    validate.add_argument("--run-dir", required=True)
    args = parser.parse_args(argv)
    if args.command == "validate":
        store = Store(Path(args.run_dir))
        row = store.db.execute("SELECT run_id FROM runs ORDER BY created_at LIMIT 1").fetchone()
        if not row:
            print(json.dumps({"ok": False, "error": "no run found"}))
            return 4
        result = store.validate(row[0])
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 4
    config = _config_from_args(args)
    from .crawler import run as crawl
    summary = asyncio.run(crawl(config))
    print(summary.model_dump_json(ensure_ascii=False))
    return {"target_reached": 0, "result_exhausted": 2, "blocked": 3}.get(summary.status, 4)


if __name__ == "__main__":
    raise SystemExit(main())
