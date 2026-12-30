"""Manage local image catalogs. Running without arguments only inventories folders."""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import closing
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from core.paths import COLLECTIONS, portable_name
from core.cache_layout import cache_is_locked
from database import importer as db

ROOT = COLLECTIONS
CATALOG = 'image_catalog.sqlite3'
RECORD = 'image_record.jsonl'
MASTER = 'image_master.sqlite3'
SKIP = {'node_modules', '__pycache__', 'browser_profile', 'venv', 'site-packages', 'runtime'}
PENDING = re.compile(r'(?:^|_)pending_\d+', re.I)


@dataclass
class Folder:
    path: Path
    count: int
    pending: int
    busy: bool
    rows: int = 0
    orphans: int = 0
    missing: int = 0
    relocated: int = 0
    problem: str = ''
    sites: str = ''
    mixed: bool = False
    unknown: int = 0

    @property
    def catalog(self):
        return self.path / CATALOG

    @property
    def marked(self):
        return (self.path / RECORD).is_file() or self.catalog.is_file()

    def action(self, small, large):
        if self.busy:
            return '运行中'
        if self.mixed:
            return '混站排除'
        if self.problem:
            return self.problem
        if self.count > large and not self.catalog.exists():
            return '待建库'
        if 0 < self.count < small:
            return '小目录' if self.marked else '小目录（无标记）'
        if not self.catalog.exists():
            return '无库'
        return '已有库'


def linked(path):
    return path.is_symlink() or path.is_junction()


def read_db(path):
    con = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA trusted_schema=OFF')
    return con


def pdf_records(folder):
    """Recognize YDZT extracted pages only when explicitly listed in info.txt."""
    info = folder / 'info.txt'
    if not info.is_file() or linked(info):
        return []
    text = info.read_text(encoding='utf-8-sig', errors='replace')
    fields = dict(re.findall(r'^([^:\r\n]+): (.+)$', text, re.M))
    if not all(fields.get(k) for k in ('Section', 'Main Page', 'PDF URL')):
        return []
    return [dict(status='downloaded', sequence=int(number), file_name=name,
                 title=f"{fields['Section']} {number}", collection_title=fields['Section'],
                 page_url=fields['Main Page'], image_url=fields['PDF URL'] + '#page=' + str(int(number)),
                 metadata=text.partition('--- Extracted Images')[0].strip(), source_item_id=name)
            for name, number in re.findall(r'^[ \t]*(page_(\d+)\.jpg)[ \t]*$', text, re.M)
            if (folder / name).is_file()]


def inspect(folder, names):
    photos = {n for n in names if Path(n).suffix.lower() in db.IMAGE_EXTENSIONS}
    pending = {n for n in photos if PENDING.search(n)}
    item = Folder(folder, len(photos - pending), len(pending), cache_is_locked(folder))
    final = photos - pending
    evidence = {}
    def note(name, site):
        if name in final and site and site != 'unknown':
            evidence.setdefault(name, set()).add(site)

    if any(linked(folder / n) for n in photos | {CATALOG, RECORD}):
        item.problem = '含链接'
        return item
    if item.busy:
        return item
    if (folder / RECORD).is_file():
        rows, errors = db.read_jsonl(folder / RECORD)
        if errors:
            item.problem = f'记录损坏 {len(errors)} 行'
        for row in rows:
            if row.get('status') != 'downloaded':
                continue
            for key in ('final_file_name', 'file_name', 'file_path', 'original_file_name'):
                name = portable_name(row.get(key))
                if name in final:
                    note(name, db.detect_site(row))
                    break
    else:
        for row in pdf_records(folder):
            note(row['file_name'], db.detect_site(row))
    if item.catalog.exists():
        try:
            with closing(read_db(item.catalog)) as con:
                for table, key in [('images', 'rows'), ('orphan_images', 'orphans')]:
                    for row in con.execute(f'SELECT * FROM {table}'):
                        name, old = row['file_name'], row['file_path']
                        if table == 'images':
                            note(name, db.detect_site(dict(row)))
                        setattr(item, key, getattr(item, key) + 1)
                        if name not in photos:
                            item.missing += 1
                        elif folder / name != folder / old:
                            item.relocated += 1
        except (sqlite3.Error, TypeError, IndexError, ValueError) as exc:
            item.problem = f'库异常 {exc}'
    for name in final - evidence.keys():
        prefix = name.partition('_')[0].lower()
        if prefix in {'kyohaku', 'huntington', 'loc', 'idp', 'cadai'}:
            note(name, prefix)
    counts = Counter(s for choices in evidence.values() for s in choices)
    item.sites = ' '.join(f'{s}={n}' for s, n in sorted(counts.items()))
    item.unknown = len(final) - len(evidence)
    item.mixed = len(counts) > 1
    return item


def scan(root):
    def fail(exc):
        raise exc

    for path, dirs, files in os.walk(root, onerror=fail):
        folder = Path(path)
        dirs[:] = sorted(n for n in dirs if not n.startswith('.') and n not in SKIP
                         and not linked(folder / n))
        if CATALOG in files or RECORD in files or any(Path(n).suffix.lower() in db.IMAGE_EXTENSIONS for n in files):
            yield inspect(folder, files)


def build(item):
    folder = item.path
    if item.mixed or item.problem or item.busy or cache_is_locked(folder) or item.catalog.exists():
        raise ValueError(f'目录不可建库 {folder}')
    with tempfile.TemporaryDirectory(dir=folder, prefix='.catalog-') as tmp:
        target = Path(tmp) / CATALOG
        source = folder / RECORD
        supplied = None
        if not source.exists():
            supplied = pdf_records(folder)
            if supplied:
                source = folder / 'info.txt'
        report = db.import_records(source, folder, target, 'auto', local_only=True, supplied_records=supplied, published_dir=folder)
        if report['error_count']:
            raise ValueError(f"记录异常 {report['error_count']} 条，未发布新库 {report['errors'][:2]}")
        if cache_is_locked(folder) or item.catalog.exists():
            raise RuntimeError('目录状态发生变化')
        # Atomic create without replacing a concurrently created catalog.
        os.link(target, item.catalog)
        print(f"建库 {folder}  记录 {report['imported_count']}  未关联 {report['orphan_count']}")


def create_master(con):
    db.initialize_schema(con)
    con.executescript("""
        CREATE TABLE source_state(source_db TEXT PRIMARY KEY, stamp TEXT NOT NULL);
        CREATE TABLE catalog_info(version INTEGER NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE image_sources(
            sha256 TEXT NOT NULL, source_db TEXT NOT NULL, source_table TEXT NOT NULL,
            file_path TEXT NOT NULL, source_site TEXT, source_item_id TEXT,
            original_row TEXT NOT NULL,
            PRIMARY KEY(sha256,source_db,source_table)
        );
        CREATE INDEX sources_site ON image_sources(source_site);
        CREATE VIEW duplicates AS
            SELECT sha256,count(*) AS copies FROM image_sources GROUP BY sha256 HAVING count(*)>1;
    """)
    con.execute('INSERT INTO catalog_info VALUES(1,?)', (db.utc_now(),))


def merge_folder(out, item, verify, root):
    folder = item.path.relative_to(root)
    source_db = (folder / CATALOG).as_posix()
    run = uuid.uuid4().hex
    now = db.utc_now()
    out.execute("""INSERT INTO import_runs
        (id,started_at,source_record_file,source_image_dir,status)
        VALUES (?,?,?,?,'running')""", (run, now, source_db, folder.as_posix()))
    counts = [0, 0]
    skipped = 0
    with closing(read_db(item.catalog)) as src:
        src.execute('BEGIN')
        for index, table in enumerate(('images', 'orphan_images')):
            columns = [r[1] for r in out.execute(f'PRAGMA table_info({table})')]
            sql = f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join(':'+c for c in columns)}) ON CONFLICT(sha256) DO NOTHING"
            for row in src.execute(f'SELECT * FROM {table}'):
                name = row['file_name']
                local = item.path / name
                if (not name or Path(name).name != name or PENDING.search(name)
                        or local.suffix.lower() not in db.IMAGE_EXTENSIONS or not local.is_file()
                        or linked(local) or local.stat().st_size != row['file_size']):
                    skipped += 1
                    continue
                digest = row['sha256'].lower()
                if not re.fullmatch('[a-f0-9]{64}', digest) or (verify and db.sha256_file(local) != digest):
                    raise ValueError(f'哈希不符 {local}')
                data = dict(row)
                relative = (folder / name).as_posix()
                data.update(file_path=relative, import_run_id=run, sha256=digest)
                if table == 'images':
                    meta = json.loads(data['metadata_json'])
                    meta.update(file_path=relative, file_name=name)
                    data['metadata_json'] = json.dumps(meta, ensure_ascii=False)
                    data['source_site'] = db.detect_site(data, data['source_site'])
                    data['source_item_id'] = db.extract_source_item_id(data)
                    out.execute('DELETE FROM orphan_images WHERE sha256=?', (digest,))
                out.execute('INSERT INTO image_sources VALUES(?,?,?,?,?,?,?)',
                            (digest, source_db, table, relative, data.get('source_site'),
                             data.get('source_item_id'), json.dumps(dict(data, import_run_id=row['import_run_id']), ensure_ascii=False)))
                if index and out.execute('SELECT 1 FROM images WHERE sha256=?', (digest,)).fetchone():
                    continue
                counts[index] += out.execute(sql, data).rowcount
    out.execute("""UPDATE import_runs SET completed_at=?,status='completed',imported_count=?,
                orphan_count=?,skipped_count=?,total_records=? WHERE id=?""",
                (db.utc_now(), *counts, skipped, item.rows + item.orphans, run))
    if skipped:
        print(f'跳过缺失、临时或大小异常记录 {skipped} 条  {item.path}')


def merge(root, items, verify=False):
    target = root / MASTER
    sources = [i for i in items if i.catalog.exists() and not i.mixed and (i.count or i.busy or i.problem)]
    if not sources or any(i.busy or i.problem or cache_is_locked(i.path) for i in sources):
        raise ValueError('无分库或存在忙碌、异常分库，未更新总库')
    if linked(target):
        raise ValueError('总库不能是链接')
    if target.exists():
        with closing(read_db(target)) as old:
            if not old.execute('SELECT 1 FROM catalog_info WHERE version=1').fetchone():
                raise ValueError('不覆盖未知数据库')
    with tempfile.TemporaryDirectory(dir=root, prefix='.master-') as tmp:
        temp = Path(tmp) / MASTER
        with closing(sqlite3.connect(temp)) as con, con:
            con.execute('PRAGMA foreign_keys=ON')
            create_master(con)
            from database.incremental import fingerprint
            for item in sources:
                stamp = fingerprint(item)
                merge_folder(con, item, verify, root)
                if fingerprint(item) != stamp or cache_is_locked(item.path):
                    raise RuntimeError(f'合并期间分库发生变化 {item.path}')
                con.execute('INSERT INTO source_state VALUES(?,?)', (item.catalog.relative_to(root).as_posix(), stamp))
            stats = [con.execute(f'SELECT count(*) FROM {t}').fetchone()[0]
                     for t in ('images', 'orphan_images', 'image_sources', 'duplicates')]
            if not stats[2] or con.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('总库为空或校验失败')
        if any(Path(str(target) + ext).exists() for ext in ('-wal', '-shm', '-journal')):
            raise RuntimeError('请关闭总库后重试')
        temp.replace(target)
    print(f'总库 {target}  分库 {len(sources)}  唯一图片（有元数据） {stats[0]}  未关联 {stats[1]}  来源 {stats[2]}  重复组 {stats[3]}')
    return stats


def discard(root, item, small, *, delete=False):
    folder = item.path
    if folder == root or not folder.is_relative_to(root) or folder.resolve() != folder or linked(folder):
        raise ValueError('禁止处理扫描根目录或链接')
    files = []
    for entry in folder.iterdir():
        if linked(entry) or (entry.is_dir() and entry.name != 'browser_profile'):
            raise ValueError('目录内含子目录或链接，请人工核对')
        if entry.is_file():
            files.append(entry.name)
    current = inspect(folder, files)
    if (current.busy or current.problem or current.pending or (delete and not current.marked)
            or current.count != item.count or current.sites != item.sites
            or any(n.endswith(('.part', '.crdownload', '-wal', '-journal')) for n in files)):
        raise ValueError('目录忙碌、未标记、未完成或已变化')
    if delete:
        if current.mixed or not 0 < current.count < small:
            raise ValueError('只允许删除非混站小目录')
        shutil.rmtree(folder)
        print(f'已永久删除 {folder}')
    else:
        if not current.mixed:
            raise ValueError('只允许隔离混站目录')
        quarantine = root / '.catalog_quarantine'
        if linked(quarantine):
            raise ValueError('隔离目录不能为链接')
        target = quarantine / uuid.uuid4().hex / folder.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=False)
        folder.rename(target)
        print(f'已隔离 {folder} -> {target}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--small', type=int, default=15, help='严格小于此数量')
    parser.add_argument('--large', type=int, default=500, help='严格大于此数量')
    parser.add_argument('--migrate-paths', action='store_true', help='预览旧 JSONL 和分库的相对路径转换')
    parser.add_argument('--apply', action='store_true', help='备份后应用 --migrate-paths')
    parser.add_argument('--build', action='store_true', help='自动补建缺失的大目录分库')
    parser.add_argument('--incremental', action='store_true', help='按分库变化增量更新总库，首次运行创建总库')
    parser.add_argument('--merge', action='store_true', help='更新总库，排除混站')
    parser.add_argument('--verify', action='store_true', help='合并时重算每张图片的 SHA-256')
    parser.add_argument('--csv', type=Path, help='导出盘点表')
    parser.add_argument('--delete-small', action='store_true', help='逐个确认并永久删除小目录')
    parser.add_argument('--quarantine-mixed', action='store_true', help='逐个确认并隔离混站目录')
    args = parser.parse_args(argv)
    if args.incremental and (args.merge or args.verify or args.migrate_paths or args.delete_small or args.quarantine_mixed):
        parser.error('--incremental 可搭配 --build，不能与全量核验、迁移或清理同时运行')
    if args.apply and not args.migrate_paths:
        parser.error('--apply 仅用于 --migrate-paths')
    if args.migrate_paths and (args.build or args.merge or args.delete_small or args.quarantine_mixed or args.csv):
        parser.error('路径迁移需要单独运行，完成后用 --merge 更新总库')
    if not args.root.is_dir():
        parser.error(f'图库目录不存在 {args.root}，请检查 IMAGE_DATA_ROOT 或 --root')
    root = args.root.resolve(strict=True)
    if not root.is_dir() or root == root.parent or args.small < 1 or args.large < 0:
        parser.error('请检查根目录和数量阈值')
    if args.verify and not args.merge:
        parser.error('--verify 需要 --merge')
    if args.csv and args.csv.suffix.lower() != '.csv':
        parser.error('盘点表须为 .csv 文件')
    items = list(scan(root))
    failures = 0
    for item in items[:]:
        action = item.action(args.small, args.large)
        print(f'{action}  {item.count} 张  {item.sites or "未知"}  {item.path.relative_to(root)}')
        try:
            if args.migrate_paths:
                from database.migrate import migrate
                if item.marked and item.count and not item.mixed:
                    count = migrate(item, apply=args.apply)
                    print(f'  {"已转换" if args.apply else "待转换"} {count} 条路径')
                continue
            delete = action == '小目录' and args.delete_small
            isolate = action == '混站排除' and args.quarantine_mixed
            if delete or isolate:
                word = 'DELETE' if delete else 'MOVE'
                operation = '永久删除整个文件夹及全部内容' if delete else '移至隔离区'
                if input(f'{operation} {item.path}，输入 {word} 确认，回车跳过 ').strip() == word:
                    discard(root, item, args.small, delete=delete)
                    items.remove(item)
            elif action == '待建库' and args.build:
                build(item)
                items[items.index(item)] = inspect(item.path, [p.name for p in item.path.iterdir() if p.is_file()])
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            failures += 1
            print(f'处理失败 {item.path}  {exc}')
    print(f'共 {len(items)} 个目录，{sum(i.count for i in items)} 张，混站 {sum(i.mixed for i in items)} 个')
    if args.csv:
        with args.csv.open('w', newline='', encoding='utf-8-sig') as stream:
            writer = csv.writer(stream)
            writer.writerow(['目录', '状态', '图片', '来源', '来源未知', '临时图片', '库记录', '未关联记录', '缺失文件', '旧路径'])
            for i in items:
                writer.writerow([str(i.path), i.action(args.small, args.large), i.count, i.sites,
                                 i.unknown, i.pending, i.rows, i.orphans, i.missing, i.relocated])
    if args.merge or args.incremental:
        if failures:
            print('存在处理失败，保留旧总库')
        elif args.incremental:
            from database.incremental import update
            update(root, items)
        else:
            merge(root, items, args.verify)
    return 2 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
