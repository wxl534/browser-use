"""Update changed catalogs in a single SQLite transaction. Restore surviving duplicates."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from core.cache_layout import cache_is_locked
from database import catalog as cat


def fingerprint(item):
    """Include local image names and sizes so missing files invalidate the folder."""
    digest = hashlib.sha256()
    with os.scandir(item.path) as entries:
        for entry in sorted(entries, key=lambda e: e.name):
            if Path(entry.name).suffix.lower() in cat.db.IMAGE_EXTENSIONS or entry.name in (
                cat.CATALOG,
                cat.CATALOG + '-wal',
                cat.RECORD,
            ):
                stat = entry.stat(follow_symlinks=False)
                digest.update(
                    json.dumps([entry.name, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]).encode()
                )
    return digest.hexdigest()


def restore_duplicates(con):
    """Re-elect a primary image when the source that previously provided it disappeared."""
    for table in ('images', 'orphan_images'):
        columns = [r[1] for r in con.execute(f'PRAGMA table_info({table})')]
        placeholders = ','.join(':' + c for c in columns)
        sql = f'INSERT INTO {table} ({",".join(columns)}) VALUES ({placeholders})'
        for (digest,) in con.execute('SELECT sha256 FROM affected'):
            row = con.execute(
                """SELECT s.original_row,r.id FROM image_sources s
                JOIN import_runs r ON r.source_record_file=s.source_db
                WHERE s.sha256=? AND s.source_table=? ORDER BY s.source_db LIMIT 1""",
                (digest, table),
            ).fetchone()
            if not row or (
                table == 'orphan_images'
                and con.execute('SELECT 1 FROM images WHERE sha256=?', (digest,)).fetchone()
            ):
                continue
            data = json.loads(row[0])
            data['import_run_id'] = row[1]
            con.execute(sql, data)


def update(root, items):
    target = root / cat.MASTER
    if cat.linked(target) or any(i.busy or i.problem or cache_is_locked(i.path) for i in items):
        raise ValueError('总库为链接或目录忙碌、异常，未更新总库')
    if not target.exists():
        return cat.merge(root, items)
    sources = {
        i.catalog.relative_to(root).as_posix(): i
        for i in items
        if i.catalog.exists() and i.count and not i.mixed
    }
    if not sources:
        raise ValueError('无可用分库，保留总库')
    stamps = {key: fingerprint(item) for key, item in sources.items()}
    with closing(sqlite3.connect(target.as_uri() + '?mode=rw', uri=True)) as con, con:
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('PRAGMA trusted_schema=OFF')
        con.execute('BEGIN IMMEDIATE')
        if not con.execute('SELECT 1 FROM catalog_info WHERE version=1').fetchone():
            raise ValueError('未知总库版本')
        con.execute(
            'CREATE TABLE IF NOT EXISTS source_state(source_db TEXT PRIMARY KEY, stamp TEXT NOT NULL)'
        )
        previous = dict(con.execute('SELECT source_db,stamp FROM source_state'))
        known = {r[0] for r in con.execute('SELECT source_record_file FROM import_runs')}
        changed = {key for key in sources if key not in known or previous.get(key) != stamps[key]}
        removed = known - sources.keys()
        if not changed and not removed:
            print('分库未变化，跳过合并')
            return 0
        con.execute('CREATE INDEX IF NOT EXISTS sources_db ON image_sources(source_db)')
        con.execute('CREATE INDEX IF NOT EXISTS runs_source ON import_runs(source_record_file)')
        con.execute('CREATE TEMP TABLE affected(sha256 TEXT PRIMARY KEY)')
        for key in sorted((changed & known) | removed):
            con.execute(
                'INSERT OR IGNORE INTO affected SELECT sha256 FROM image_sources WHERE source_db=?', (key,)
            )
            con.execute('DELETE FROM image_sources WHERE source_db=?', (key,))
            con.execute('DELETE FROM source_state WHERE source_db=?', (key,))
        for table in ('images', 'orphan_images'):
            con.execute(f'DELETE FROM {table} WHERE sha256 IN (SELECT sha256 FROM affected)')
        con.executemany(
            'DELETE FROM import_runs WHERE source_record_file=?',
            [(key,) for key in sorted((changed & known) | removed)],
        )
        restore_duplicates(con)
        for key in sorted(changed):
            item = sources[key]
            cat.merge_folder(con, item, False, root)
            if cache_is_locked(item.path) or fingerprint(item) != stamps[key]:
                raise RuntimeError(f'分库更新期间发生变化 {key}')
            con.execute('INSERT OR REPLACE INTO source_state VALUES(?,?)', (key, stamps[key]))
        if not con.execute('SELECT 1 FROM image_sources LIMIT 1').fetchone():
            raise ValueError('更新后总库为空，已回滚')
        con.execute('UPDATE catalog_info SET created_at=?', (cat.db.utc_now(),))
        print(
            f'更新 {len(changed)} 个分库，移除 {len(removed)} 个旧来源，跳过 {len(sources) - len(changed)} 个未变分库'
        )
        return len(changed) + len(removed)
