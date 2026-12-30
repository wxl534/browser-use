from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from .models import CrawlerConfig


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, config_json TEXT NOT NULL, config_fingerprint TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, target_count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pages (run_id TEXT NOT NULL, page INTEGER NOT NULL, status TEXT NOT NULL, item_count INTEGER NOT NULL DEFAULT 0, error TEXT, PRIMARY KEY(run_id,page));
CREATE TABLE IF NOT EXISTS items (run_id TEXT NOT NULL, item_id TEXT NOT NULL, source_page INTEGER NOT NULL, source_index INTEGER NOT NULL, detail_url TEXT NOT NULL, title TEXT NOT NULL, PRIMARY KEY(run_id,item_id));
CREATE TABLE IF NOT EXISTS images (run_id TEXT NOT NULL, image_id TEXT NOT NULL, file_name TEXT, file_path TEXT, file_size INTEGER NOT NULL DEFAULT 0, sha256 TEXT, status TEXT NOT NULL, sequence INTEGER, title TEXT NOT NULL DEFAULT '', page_url TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '', metadata_json TEXT NOT NULL DEFAULT '{}', PRIMARY KEY(run_id,image_id));
CREATE TABLE IF NOT EXISTS failures (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, error TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_images_sha ON images(run_id, sha256);
"""


class Store:
    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self.db_path = run_dir / "state.sqlite3"
        run_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.db_path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def create_or_resume(self, config: CrawlerConfig, run_id: str | None = None) -> str:
        fingerprint = config.fingerprint()
        existing = self.db.execute("SELECT run_id, config_fingerprint FROM runs ORDER BY created_at LIMIT 1").fetchone()
        if existing and existing["config_fingerprint"] != fingerprint:
            raise ValueError("run configuration fingerprint changed; create a new run")
        if existing:
            return str(existing["run_id"])
        import uuid
        run_id = run_id or uuid.uuid4().hex
        self.db.execute("INSERT INTO runs VALUES (?, ?, ?, 'running', datetime('now'), ?)", (run_id, json.dumps(config.model_dump(), ensure_ascii=False), fingerprint, config.target_count))
        self.db.commit()
        return run_id

    def count_successes(self, run_id: str) -> int:
        return int(self.db.execute("SELECT count(*) FROM images WHERE run_id=? AND status='committed'", (run_id,)).fetchone()[0])

    def reserve_image(self, run_id: str, image_id: str, title: str, url: str, sequence: int) -> bool:
        cur = self.db.execute("INSERT OR IGNORE INTO images(run_id,image_id,title,image_url,sequence,status) VALUES(?,?,?,?,?,'reserved')", (run_id, image_id, title, url, sequence))
        self.db.commit()
        return cur.rowcount == 1

    def commit_image(self, run_id: str, image_id: str, file_name: str, file_path: str, size: int, sha256: str) -> None:
        self.db.execute("UPDATE images SET file_name=?,file_path=?,file_size=?,sha256=?,status='committed' WHERE run_id=? AND image_id=?", (file_name, file_path, size, sha256, run_id, image_id))
        self.db.commit()

    def record_failure(self, run_id: str, kind: str, key: str, error: str) -> None:
        self.db.execute("INSERT INTO failures(run_id,kind,key,error,created_at) VALUES(?,?,?,?,?)", (run_id, kind, key, error, time.time()))
        self.db.commit()

    def validate(self, run_id: str) -> dict[str, Any]:
        missing = []
        for row in self.db.execute("SELECT image_id,file_path FROM images WHERE run_id=? AND status='committed'", (run_id,)):
            if not row["file_path"] or not Path(row["file_path"]).exists():
                missing.append(row["image_id"])
        failures = int(self.db.execute("SELECT count(*) FROM failures WHERE run_id=?", (run_id,)).fetchone()[0])
        return {"run_id": run_id, "unique_successes": self.count_successes(run_id), "missing_files": missing, "failures": failures, "ok": not missing}
