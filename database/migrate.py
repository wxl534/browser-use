"""Convert old collection-local paths without renaming or copying any images."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from shutil import copy2

from core.cache_layout import cache_is_locked
from core.paths import portable_name
from database.catalog import RECORD, Folder, linked, read_db


def migrate(item: Folder, *, apply: bool = False) -> int:
    """Plan first. Refuse missing images and inconsistent rows before any write."""
    folder = item.path
    if item.mixed or item.problem or item.busy or cache_is_locked(folder):
        raise ValueError(f'不可迁移 {folder}')

    def image_name(row):
        name = portable_name(row.get('file_name') or row.get('file_path'))
        path = folder / name
        if not name or not path.is_file() or linked(path):
            raise ValueError(f'找不到本地图片 {path}')
        if row.get('file_size') and path.stat().st_size != int(row['file_size']):
            raise ValueError(f'文件大小不一致 {name}')
        return name

    record = folder / RECORD
    changed = 0
    records = []
    if record.exists():
        for line in record.read_text(encoding='utf-8-sig').splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get('status') == 'downloaded':
                name = image_name(row)
                if row.get('file_path') != name or row.get('file_name') != name:
                    row.update(file_name=name, file_path=name)
                    changed += 1
            records.append(row)

    sql = []
    if item.catalog.exists():
        with closing(read_db(item.catalog)) as src:
            for table in ('images', 'orphan_images'):
                for original in src.execute(f'SELECT * FROM {table}'):
                    row = dict(original)
                    name = image_name(row)
                    if table == 'images':
                        meta = json.loads(row['metadata_json'])
                        if row['file_path'] != name or meta.get('file_path') != name:
                            meta.update(file_path=name, file_name=name)
                            sql.append(('UPDATE images SET file_path=?, metadata_json=? WHERE id=?',
                                        (name, json.dumps(meta, ensure_ascii=False), row['id'])))
                    elif row['file_path'] != name:
                        sql.append(('UPDATE orphan_images SET file_path=? WHERE id=?', (name, row['id'])))
    total = changed + len(sql)
    if not apply or not total:
        return total

    backup = folder / '.path-backups' / uuid.uuid4().hex
    if linked(backup.parent):
        raise ValueError('备份目录不能为链接')
    backup.mkdir(parents=True)
    print(f'迁移前备份 {backup}')
    if changed:
        copy2(record, backup / RECORD)
    if sql:
        with closing(read_db(item.catalog)) as src, closing(sqlite3.connect(backup / item.catalog.name)) as dst:
            src.backup(dst)
    if cache_is_locked(folder):
        raise RuntimeError('任务已启动，停止迁移')
    if sql:
        with closing(sqlite3.connect(item.catalog)) as con, con:
            for statement, params in sql:
                if con.execute(statement, params).rowcount != 1:
                    raise RuntimeError('分库在迁移期间发生变化')
    if changed:
        temp = backup / 'new.jsonl'
        temp.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in records), encoding='utf-8')
        temp.replace(record)
    return total

