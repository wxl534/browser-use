"""Exercise relocation without touching the user's data or launching a browser."""
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

from core.paths import PROJECT, portable_name
from database import catalog, importer
from database.migrate import migrate
from webapp.backend import catalog as web


def fixture(folder):
    folder.mkdir(parents=True)
    photo = folder / '佛 像.jpg'
    Image.new('RGB', (16, 16)).save(photo)
    record = dict(status='downloaded', file_path=r'D:\old\佛 像.jpg',
                  page_url='https://www.loc.gov/item/abc/', sha256=importer.sha256_file(photo))
    (folder / catalog.RECORD).write_text(json.dumps(record), encoding='utf8')
    return photo


def test_relocate_library(tmp_path, monkeypatch):
    root = tmp_path / 'first'
    folder = root / 'loc' / 'old'
    photo = fixture(folder)
    catalog.build(next(catalog.scan(root)))
    with closing(catalog.read_db(folder / catalog.CATALOG)) as con:
        row = con.execute('SELECT * FROM images').fetchone()
        assert row['file_path'] == json.loads(row['metadata_json'])['file_path'] == photo.name
        assert con.execute('SELECT source_image_dir FROM import_runs').fetchone()[0] == '.'
    assert next(catalog.scan(root)).relocated == 0
    catalog.merge(root, list(catalog.scan(root)), True)
    dest = root.rename(tmp_path / 'linux')
    monkeypatch.chdir(tmp_path)
    with closing(catalog.read_db(dest / catalog.MASTER)) as con:
        row = con.execute('SELECT * FROM image_sources').fetchone()
        assert row['file_path'] == 'loc/old/佛 像.jpg'
        assert (dest / row['source_db']).is_file()
        assert (dest / row['file_path']).is_file()
        assert json.loads(row['original_row'])['file_path'] == row['file_path']
    monkeypatch.setattr(web.paths, 'CACHE_DIR', dest / 'loc/old')
    monkeypatch.setattr(web.paths, 'SQLITE_FILE', dest / 'loc/old' / catalog.CATALOG)
    assert web.resolve_image_path(web.list_images()['items'][0]['id']) == dest / row['file_path']


def test_path_conversion(tmp_path):
    folder = tmp_path / 'collection'
    photo = fixture(folder)
    catalog.build(next(catalog.scan(folder)))
    with closing(sqlite3.connect(folder / catalog.CATALOG)) as db, db:
        db.execute('UPDATE images SET file_path=?', (r'C:\legacy\佛 像.jpg',))
    item = next(catalog.scan(folder))
    assert migrate(item) == 2
    assert not (folder / '.path-backups').exists()
    assert migrate(item, apply=True) == 2
    assert migrate(item) == 0
    assert json.loads((folder / catalog.RECORD).read_text(encoding='utf8'))['file_path'] == photo.name
    assert len(list((folder / '.path-backups').glob('*/image_catalog.sqlite3'))) == 1


def test_import_never_follows_external_file(tmp_path):
    image = fixture(tmp_path / 'foreign')
    assert importer.resolve_image_path({'file_path': str(image)}, tmp_path) is None
    assert portable_name(r'C:\old\中文.png') == '中文.png'


def test_cli_external_root_and_render(tmp_path):
    data = tmp_path / 'data'
    runtime = tmp_path / 'runtime'
    env = dict(os.environ, IMAGE_DATA_ROOT=str(data), IMAGE_RUNTIME_ROOT=str(runtime),
               BROWSER_USE_HEADLESS='1', PYTHONUTF8='1')
    code = """
import direct_runner as direct
import loc_runner, runner, worker
from core.paths import COLLECTIONS, TASK_DIR
from scripts import render_task
from webapp.backend import paths
assert paths.CACHE_DIR == runner.SITE_CONFIGS['idp']['cache_dir'] == COLLECTIONS/'idp/agent/current'
assert loc_runner.Options(keyword='x').cache_dir == COLLECTIONS/'loc/direct/current'
assert loc_runner.Options(keyword='x').headless
args = direct.parse_options(['--site','idp','--keyword','x'])
assert args.cache_dir == COLLECTIONS/'idp/direct/current' and args.headless
for site, cfg in runner.SITE_CONFIGS.items():
    assert cfg['site_id'] == site
    render_task.render_to_task(cfg)
    assert (TASK_DIR / 'task.md').exists()
"""
    subprocess.run([sys.executable, '-c', code], cwd=PROJECT, check=True, env=env)
    folder = data / 'collections' / 'loc' / 'direct' / 'current'
    fixture(folder)
    subprocess.run([sys.executable, str(PROJECT / 'scripts/prefix_images_and_import.py'),
                    '--folder', str(folder), '--site', 'loc'], env=env, cwd=tmp_path, check=True)
    row = json.loads((folder / catalog.RECORD).read_text(encoding='utf8'))
    assert row['file_path'] == row['file_name'] == 'loc_佛 像.jpg'
    subprocess.run([sys.executable, str(PROJECT / 'catalog_manager.py'), '--merge', '--verify'],
                   env=env, cwd=tmp_path, check=True)
    assert (data / 'collections' / catalog.MASTER).exists()

