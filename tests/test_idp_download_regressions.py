"""IDP repeats, alternate sizes, and search-configuration migration."""
import ast
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'core'))

from adapters.idp import IDPAdapter
from core.batch_download import select_new_image_urls

FULL = 'https://data.idp.bl.uk/image/iiif/3/6FA39984547448FB9DB69D9ACB5EE97D/full/max/0/default.jpg'
MID = 'https://data.idp.bl.uk/mediaLib/5/i/n/ezizrci1fal2zj09fmnxl6/mid_6FA39984547448FB9DB69D9ACB5EE97D.jpg'
OTHER = 'https://data.idp.bl.uk/image/iiif/3/52FE2DEA14AF4B8898F7387935DB9B32/full/max/0/default.jpg'


class IDPDownloadTests(unittest.TestCase):
    def test_search_url_keeps_page_size_when_paging(self):
        query = parse_qs(urlparse(IDPAdapter().build_search_url('temple', 2, 50)).query)
        self.assertEqual(query, {'term': ['temple'], 'limit': ['50'], 'page': ['2']})

    def test_original_and_mid_size_are_one_image(self):
        adapter = IDPAdapter()
        self.assertEqual(adapter.image_identity(FULL), adapter.image_identity(MID))
        self.assertEqual(adapter.unique_image_urls([MID, FULL, OTHER]), [FULL, OTHER])

    def test_repeat_does_not_select_next_variant_or_next_image(self):
        adapter = IDPAdapter()
        known = {adapter.image_identity(FULL)}
        self.assertEqual(select_new_image_urls(adapter, [FULL, MID, OTHER], 1, known, set()), [])
        self.assertEqual(select_new_image_urls(adapter, [FULL, MID, OTHER], 2, known, set()), [OTHER])

    def test_same_image_in_two_items_downloaded_once(self):
        adapter = IDPAdapter()
        queued = set()
        self.assertEqual(select_new_image_urls(adapter, [FULL], 1, set(), queued), [FULL])
        self.assertEqual(select_new_image_urls(adapter, [MID], 1, set(), queued), [])

    def test_legacy_24_item_checkpoint_is_backed_up_once(self):
        # Load the pure helper without registering global browser actions.
        tree = ast.parse((ROOT / 'tool_actions/download_current_idp_search_page_images.py').read_text(encoding='utf-8'))
        helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_prepare_search_checkpoint')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = {'pages': [{'page': 1, 'status': 'done', 'total_found': 24}], 'active': {'page': 2}}
            (root / 'idp_page_progress.json').write_text(json.dumps(old), encoding='utf-8')
            (root / 'image_record.jsonl').write_text('existing records', encoding='utf-8')
            ns = dict(tr=SimpleNamespace(AGENT_DATA_DIR=root), json=json, shutil=shutil, datetime=datetime, IDPAdapter=IDPAdapter)
            exec(compile(ast.Module(body=[helper], type_ignores=[]), '<checkpoint>', 'exec'), ns)
            with patch('builtins.print'):
                self.assertTrue(ns['_prepare_search_checkpoint']('temple'))
            state = json.loads((root / 'idp_page_progress.json').read_text(encoding='utf-8'))
            self.assertEqual(state['active'], {'page': 1, 'next_index': 0})
            backups = list(root.glob('*.bak'))
            self.assertEqual(json.loads(backups[0].read_text(encoding='utf-8')), old)
            self.assertFalse(ns['_prepare_search_checkpoint']('temple'))
            self.assertEqual(len(list(root.glob('*.bak'))), 1)
            self.assertEqual((root / 'image_record.jsonl').read_text(encoding='utf-8'), 'existing records')

if __name__ == '__main__':
    unittest.main()
