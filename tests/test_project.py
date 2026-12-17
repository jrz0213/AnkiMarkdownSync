import json
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import test_sync
from mdsync.storage import Store
from mdsync.materials import scan_materials
from mdsync.ai_client import connection_choices, resolve_connection


class ProjectTests(unittest.TestCase):
    def test_move_and_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'physics'
            folder.mkdir()
            local = Path(tmp) / 'profile'
            store = Store(local)
            store.data['notes']['sample'] = {'root': str(folder), 'path': str(folder / 'chapters' / '01.md')}
            store.save()
            saved = json.loads(store.path.read_text(encoding='utf8'))
            self.assertEqual(saved['notes']['sample']['path'], 'chapters/01.md')
            copied = Path(tmp) / 'copy'
            shutil.copytree(folder, copied)
            with self.assertRaisesRegex(ValueError, '副本'):
                store.prepare_project(copied)
            moved = folder.rename(Path(tmp) / 'moved')
            store = Store(local)
            store.prepare_project(moved)
            store.save()
            record = Store(local).data['notes']['sample']
            self.assertEqual(Path(record['path']), moved / 'chapters' / '01.md')

    def test_marked_cloze_scope(self):
        body = "==ignore==\n\n==answer== #gap\n\n```md\n==example== #gap\n```\n\n``fastcm:read-until``\n\n==later== #gap"
        found = scan_materials(Path('article.md'), {'cloze_paragraph': '#gap'}, body)
        self.assertEqual([(item.kind, item.text) for item in found], [('cloze', '==answer==')])

    def test_live_connection_reads_key_only_for_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            calls = []
            def read(include_keys):
                calls.append(include_keys)
                return {'profiles': [dict(id='abc', name='中文模型', base_url='http://localhost/v1', model='x', mode='chat')],
                        'keys': {'abc': 'fake'} if include_keys else {}}
            with patch.dict(sys.modules, {'962326418.service.ai_support.store': types.SimpleNamespace(read_settings=read)}):
                self.assertEqual(connection_choices(store)[0][0], 'fastcm:abc')
                profile, key = resolve_connection(store, None, 'fastcm:abc')
            self.assertEqual((profile['id'], key, calls), ('fastcm:abc', 'fake', [False, True]))
            self.assertFalse(store.path.exists())
