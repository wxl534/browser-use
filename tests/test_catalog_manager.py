import json
import sqlite3
from contextlib import closing

import pytest
from PIL import Image

import catalog_manager as cm


def make(folder, sites=('idp.bl.uk',)):
    folder.mkdir()
    rows = []
    for i, site in enumerate(sites):
        name = f'photo{i}.jpg'
        Image.new('RGB', (16, 16), (100*i, 0, 0)).save(folder / name)
        rows.append(json.dumps(dict(file_name=name, file_path=str(folder.parent / 'old' / name),
                                    page_url=f'https://{site}/item/{i}/', status='downloaded')))
    (folder / cm.RECORD).write_text('\n'.join(rows))
    return next(cm.scan(folder))


def test_thresholds(tmp_path):
    item = cm.Folder(tmp_path, 500, 0, False)
    assert item.action(15, 500) == '无库'
    item.count = 501
    assert item.action(15, 500) == '待建库'
    item.count = 15
    assert item.action(15, 500) == '无库'


def test_mixed(tmp_path):
    item = make(tmp_path / 'mix', ('www.loc.gov', 'idp.bl.uk'))
    assert item.mixed
    with pytest.raises(ValueError):
        cm.build(item)
    with pytest.raises(ValueError):
        cm.discard(tmp_path, item, 15, delete=True)
    cm.discard(tmp_path, item, 15)
    assert not list(cm.scan(tmp_path))
    assert len(list(tmp_path.rglob('*.jpg'))) == 2


def test_dedup_relocated_and_excluded(tmp_path):
    for name in ('one', 'two', 'three'):
        cm.build(make(tmp_path / name))
    (tmp_path / 'two').rename(tmp_path / 'renamed')
    (tmp_path / 'three' / cm.RECORD).write_text(json.dumps(dict(
        file_name='photo0.jpg', page_url='https://loc.gov/item/2/', status='downloaded')))
    assert cm.merge(tmp_path, list(cm.scan(tmp_path)), True) == [1, 0, 2, 1]
    with closing(sqlite3.connect(tmp_path / cm.MASTER)) as con:
        paths = [r[0] for r in con.execute('SELECT file_path FROM image_sources')]
        assert any('renamed' in path for path in paths)
        assert not any('three' in path for path in paths)


def test_delete_only_marked_small(tmp_path):
    a = make(tmp_path / 'a')
    with pytest.raises(ValueError):
        cm.discard(tmp_path, a, 1, delete=True)
    cm.discard(tmp_path, a, 15, delete=True)
    assert not a.path.exists()
    b = make(tmp_path / 'b')
    (b.path / cm.RECORD).unlink()
    with pytest.raises(ValueError):
        cm.discard(tmp_path, b, 15, delete=True)


def test_pdf(tmp_path):
    (tmp_path / 'info.txt').write_text('Section: photos\nMain Page: https://abc.org/\nPDF URL: https://abc.org/file.pdf\n  page_001.jpg\n')
    Image.new('RGB', (16, 16)).save(tmp_path / 'page_001.jpg')
    item = next(cm.scan(tmp_path))
    cm.build(item)
    assert next(cm.scan(tmp_path)).rows == 1

