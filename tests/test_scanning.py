import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import test_sync as fixture
from mdsync.scanning import markdown_files


class ScanTests(unittest.TestCase):
    def test_paths_and_hidden_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ['physics/ch1.MD', 'physics/draft.md', 'other.md', '.hidden.md', '.cache/private.md']:
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text('', encoding='utf-8')
            rules = {'include_regex': '^physics/', 'exclude_regex': 'draft'}
            self.assertEqual([p.relative_to(root).as_posix() for p in markdown_files(root, rules)], ['physics/ch1.MD'])
            self.assertEqual(len(list(markdown_files(root))), 3)

    def test_invalid_rule_and_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, '正则无效'):
                list(markdown_files(tmp, {'exclude_regex': '['}))
            with self.assertRaises(ValueError):
                list(markdown_files(Path(tmp) / 'absent'))

    def test_blank_root(self):
        with self.assertRaises(ValueError):
            list(markdown_files(''))

    def test_walk_permission_error(self):
        def walk(root, **kwargs):
            kwargs['onerror'](PermissionError(13, 'denied', str(root)))
            return iter(())
        with tempfile.TemporaryDirectory() as tmp, patch('mdsync.scanning.os.walk', side_effect=walk):
            with self.assertRaisesRegex(OSError, '扫描目录失败'):
                list(markdown_files(tmp))

    def test_filter_preserves_link_and_restores(self):
        case = fixture.SyncTests()
        case.setUp()
        try:
            case.sync()
            uid, note = case.live()
            case.store.data['settings']['exclude_regex'] = '材料'
            jobs = case.scan()
            self.assertEqual(jobs[0].uid, uid)
            self.assertFalse(jobs[0].in_scope)
            case.engine.apply({uid: 'delete_anki'})
            self.assertEqual(case.col.note_count(), 1)
            case.store.data['settings']['exclude_regex'] = ''
            self.assertEqual(case.scan()[0].uid, uid)
            self.assertTrue(case.scan()[0].in_scope)
        finally:
            case.tearDown()

    def test_folder_routes_and_exclusions_preserve_existing_notes(self):
        from mdsync.profiles import save_profile
        case = fixture.SyncTests()
        case.setUp()
        try:
            physics = case.folder / '课程' / '物理'
            physics.mkdir(parents=True)
            case.path = case.path.rename(physics / '章.md')
            case.path.write_text('>[!md2anki]- 前\n> 后\n', encoding='utf8')
            profiles = case.store.data.setdefault('profiles', {})
            save_profile(profiles, '物理', {**case.defaults, 'deck': '课程::物理',
                                           'callout_title': 'Back', 'callout_body': 'Front'})
            save_profile(profiles, '其他', {**case.defaults, 'deck': '其他'})
            draft = physics / '草稿一'
            draft.mkdir()
            (draft / 'broken.md').write_bytes(b'\xff')
            case.store.data['settings']['path_rules'] = '/课程/物理/ => 物理\n**/*.md => 其他\n草稿*/ => 忽略'
            jobs = case.sync()
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0].deck, '课程::物理')
            self.assertEqual(jobs[0].entry.fields, {'Front': '后', 'Back': '前'})
            uid, note = case.live()
            self.assertEqual(case.scan()[0].status, '已同步')
            case.store.data['settings']['path_rules'] += '\n/课程/物理/ => 忽略'
            jobs = case.scan()
            self.assertFalse(jobs[0].in_scope)
            case.engine.apply({uid: 'delete_anki'})
            self.assertEqual(case.col.note_count(), 1)
        finally:
            case.tearDown()
