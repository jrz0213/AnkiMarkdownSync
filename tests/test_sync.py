"""Integration tests use a real, isolated Anki collection, never a user profile."""
import importlib
import json
import sys
import tempfile
from pathlib import Path
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('mdsync')
package.__path__ = [str(ROOT / 'src')]
sys.modules['mdsync'] = package
from mdsync.parser import parse, FormatError
from mdsync.storage import Store
from mdsync.engine import Engine, SchemaChanged
from mdsync.anki_adapter import AnkiAdapter
from mdsync.formatting import to_html, to_markdown
from anki.collection import Collection


class ParserTests(unittest.TestCase):
    def parse(self, body):
        return parse(body, ['Front', 'Back'], {'note_type': 'Basic', 'deck': 'Test', 'tags': ''})

    def test_chinese_and_ascii_colons_multiline_and_code(self):
        body = '<!-- fastcm:start -->\n##### 问答\nFront：Q\nBack: A\n\n```md\nFront: example\n---\n<!-- fastcm:end -->\n```\n<!-- fastcm:end -->'
        entries = self.parse(body)
        self.assertEqual(len(entries), 1)
        self.assertIn('Front: example', entries[0].fields['Back'])
        self.assertEqual(entries[0].prefix, '##### 问答')

    def test_material_and_fenced_examples_ignored(self):
        body = 'Front: material\n---\n```md\n<!-- fastcm:start -->\nFront: sample\n<!-- fastcm:end -->\n```'
        self.assertEqual(self.parse(body), [])

    def test_details_config_and_multiple_notes(self):
        body = '<details>\n<summary>配置</summary>\n\n```fastcm\ndeck=物理::力学\nnote_type=Basic\ntags=物理 力学\n```\n\n</details>\n<!-- fastcm:start -->\nFront: one\nBack: first\n---\nFront：two\nBack：second\n<!-- fastcm:end -->'
        result = self.parse(body)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].config['deck'], '物理::力学')

    def test_missing_end_rejected(self):
        with self.assertRaises(FormatError):
            self.parse('<!-- fastcm:start -->\nFront: Q\nBack: A')

    def test_local_config_applies_only_to_following_region(self):
        body = ('```fastcm\ndeck=Local\n```\n<!-- fastcm:start -->\nFront: Q\nBack: A\n<!-- fastcm:end -->\n'
                '#### Another\n<!-- fastcm:start -->\nFront: Q2\nBack: A2\n<!-- fastcm:end -->')
        entries = self.parse(body)
        self.assertEqual(entries[0].config['deck'], 'Local')
        self.assertEqual(entries[1].config['deck'], 'Test')

    def test_unknown_fields_rejected(self):
        with self.assertRaises(FormatError):
            self.parse('<!-- fastcm:start -->\nUnrelated: Q\n<!-- fastcm:end -->')

    def test_marker_in_code_not_an_identifier(self):
        body = '<!-- fastcm:start -->\nFront: Q\nBack: A\n```html\n<!-- fastcm:note {"uuid":"fake"} -->\n```\n<!-- fastcm:end -->'
        result = self.parse(body)
        self.assertIn('"fake"', result[0].fields['Back'])
        self.assertEqual(result[0].metadata, {})

    def test_math_and_formatting(self):
        html = to_html('**bold**\n\n$F=ma$\n\n$$x^2$$\n\n- one\n- two')
        self.assertIn('<strong>bold</strong>', html)
        self.assertIn(r'\(F=ma\)', html)
        self.assertIn('$F=ma$', to_markdown(html))

    def test_math_inside_code_stays_literal(self):
        html = to_html('```sh\n$PATH$\n```\n\n`$HOME$`')
        self.assertIn('$PATH$', html)
        self.assertIn('$HOME$', html)
        self.assertNotIn(r'\(PATH\)', html)


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.folder = self.root / 'md'
        self.folder.mkdir()
        self.col = Collection(str(self.root / 'collection.anki2'))
        self.adapter = AnkiAdapter(self.col)
        self.model = self.col.models.by_name('Basic')
        self.defaults = {'note_type': 'Basic', 'deck': 'Test::Sync', 'tags': 'physics'}
        self.store = Store(self.root / 'profile')
        self.engine = Engine(self.adapter, self.store)
        self.path = self.folder / '材料.md'
        self.path.write_text('#### 材料\n原始材料不检查。\n\n<!-- fastcm:start -->\n\n##### 问答\n\nFront：Question\n\nBack: **Answer**\n\n<!-- fastcm:end -->\n\n结尾保持原样。\n', encoding='utf-8')

    def tearDown(self):
        self.col.close()
        self.temp.cleanup()

    def scan(self):
        return self.engine.scan(self.folder, self.defaults)

    def sync(self, choice='auto'):
        jobs = self.scan()
        self.engine.apply({job.uid: choice for job in jobs})
        return jobs

    def live(self):
        uid, record = next(iter(self.store.data['notes'].items()))
        return uid, self.col.get_note(record['nid'])

    def test_create_no_duplicates_preserve_material_and_heading(self):
        self.sync()
        self.assertEqual(self.col.note_count(), 1)
        source = self.path.read_text(encoding='utf-8')
        self.assertIn('原始材料不检查。', source)
        self.assertIn('##### 问答', source)
        self.assertIn('结尾保持原样。', source)
        self.assertIn('fastcm:note', source)
        self.assertEqual(self.scan()[0].status, '已同步')
        self.sync()
        self.assertEqual(self.col.note_count(), 1)
        self.assertTrue(list((self.store.root / 'backups').glob('*.md')))

    def test_markdown_edit_preserves_card_scheduling(self):
        self.sync()
        _, note = self.live()
        card = note.cards()[0]
        card.due = 237
        self.col.update_card(card)
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('Question', 'Changed question'), encoding='utf-8')
        self.assertEqual(self.scan()[0].status, 'MD → Anki')
        self.sync()
        self.assertIn('Changed question', self.col.get_note(note.id)['Front'])
        self.assertEqual(self.col.get_card(card.id).due, 237)

    def test_anki_edit_back_to_markdown_and_no_loop(self):
        self.sync()
        _, note = self.live()
        note['Back'] = '<p>New <strong>answer</strong></p>'
        self.col.update_note(note)
        self.assertEqual(self.scan()[0].status, 'Anki → MD')
        self.sync()
        self.assertIn('New **answer**', self.path.read_text(encoding='utf-8'))
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_merge_separate_fields(self):
        self.sync()
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('Question', 'Edited question'), encoding='utf-8')
        _, note = self.live()
        note['Back'] = 'Edited answer'
        self.col.update_note(note)
        self.assertFalse(self.scan()[0].conflicts)
        self.sync()
        self.assertIn('Edited question', self.col.get_note(note.id)['Front'])
        self.assertIn('Edited answer', self.path.read_text(encoding='utf-8'))

    def test_conflict_waits_then_md_choice(self):
        self.sync()
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('Question', 'MD edit'), encoding='utf-8')
        _, note = self.live()
        note['Front'] = 'Anki edit'
        self.col.update_note(note)
        self.assertIn('Front', self.scan()[0].conflicts)
        self.sync()
        self.assertEqual(self.col.get_note(note.id)['Front'], 'Anki edit')
        self.sync('md')
        self.assertIn('MD edit', self.col.get_note(note.id)['Front'])

    def test_conflict_anki_choice(self):
        self.sync()
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('Question', 'MD edit'), encoding='utf-8')
        _, note = self.live()
        note['Front'] = '<b>Anki edit</b>'
        self.col.update_note(note)
        self.sync('anki')
        self.assertIn('Anki edit', self.path.read_text(encoding='utf-8'))

    def test_defer_one_conflict_and_commit_another(self):
        self.sync()
        uid, note = self.live()
        old = self.store.data['notes'][uid]['md']['Back']
        note['Front'] = 'Anki front'
        note['Back'] = 'Anki back'
        self.col.update_note(note)
        self.path.write_text(self.path.read_text('utf8').replace('Question', 'MD front').replace('**Answer**', 'MD back'), 'utf8')
        self.scan()
        self.engine.apply({uid: {'Front': 'md', 'Back': 'skip'}})
        self.assertEqual(self.scan()[0].conflicts, ['Back'])
        self.assertEqual(self.store.data['notes'][uid]['md']['Back'], old)
        self.assertIn('MD back', self.path.read_text('utf8'))
        self.assertEqual(self.col.get_note(note.id)['Back'], 'Anki back')
        self.engine.apply({uid: {'Back': 'anki'}})
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_conflict_choice_preserves_unrelated_anki_edit_after_write_failure(self):
        self.sync()
        uid, note = self.live()
        note['Front'] = 'Anki front'
        note['Back'] = 'Independent edit'
        self.col.update_note(note)
        self.path.write_text(self.path.read_text('utf8').replace('Question', 'MD version'), 'utf8')
        self.scan()
        with patch.object(self.store, 'write_markdown', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.engine.apply({uid: {'Front': 'md'}})
        self.sync()
        self.assertIn('Independent edit', self.path.read_text('utf8'))
        self.assertIn('MD version', self.col.get_note(note.id)['Front'])
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_missing_file_relocated_or_restored_before_deletion(self):
        self.sync()
        uid, note = self.live()
        original = self.path.read_bytes()
        self.path.unlink()
        self.assertTrue(self.scan()[0].missing_file)
        with self.assertRaises(ValueError):
            self.engine.apply({uid: 'delete_anki'})
        self.path.write_text('Original file with QA removed.', encoding='utf8')
        self.assertFalse(self.scan()[0].missing_file)
        (self.folder / 'moved.md').write_bytes(original)
        with self.assertRaises(ValueError):
            self.engine.apply({uid: 'delete_anki'})
        self.assertEqual(self.col.note_count(), 1)
        self.assertEqual(self.scan()[0].current['nid'], note.id)

    def test_move_file_keeps_association(self):
        self.sync()
        uid, note = self.live()
        moved = self.folder / 'renamed.md'
        self.path.rename(moved)
        jobs = self.scan()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].uid, uid)
        self.assertEqual(self.col.note_count(), 1)

    def test_duplicate_uuid_rejected(self):
        self.sync()
        (self.folder / 'copy.md').write_bytes(self.path.read_bytes())
        with self.assertRaisesRegex(ValueError, '重复 UUID'):
            self.scan()

    def test_remove_from_md_needs_explicit_decision(self):
        self.sync()
        self.path.write_text('材料仍然保留。', encoding='utf-8')
        jobs = self.scan()
        self.assertIsNone(jobs[0].entry)
        self.engine.apply({})
        self.assertEqual(self.col.note_count(), 1)
        self.engine.apply({jobs[0].uid: 'delete_anki'})
        self.assertEqual(self.col.note_count(), 0)
        self.assertEqual(self.path.read_text(encoding='utf-8'), '材料仍然保留。')

    def test_deleted_in_anki_can_recreate(self):
        self.sync()
        _, note = self.live()
        self.col.remove_notes([note.id])
        self.assertTrue(self.scan()[0].conflicts)
        self.sync('md')
        self.assertEqual(self.col.note_count(), 1)

    def test_deleted_in_anki_can_remove_md(self):
        self.sync()
        _, note = self.live()
        self.col.remove_notes([note.id])
        self.sync('remove_md')
        self.assertNotIn('Question', self.path.read_text(encoding='utf-8'))
        self.assertIn('原始材料', self.path.read_text(encoding='utf-8'))

    def test_file_changed_after_preview_rejected(self):
        self.scan()
        self.path.write_text('changed outside', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '文件发生变化'):
            self.engine.apply({})
        self.assertEqual(self.col.note_count(), 0)

    def test_anki_changed_after_preview_rejected(self):
        self.sync()
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('Question', 'New question'), encoding='utf-8')
        self.scan()
        _, note = self.live()
        note['Back'] = 'Changed during preview'
        self.col.update_note(note)
        with self.assertRaisesRegex(ValueError, '核对后发生变化'):
            self.engine.apply({})

    def test_new_note_write_failure_retry_does_not_duplicate(self):
        self.scan()
        writer = self.store.write_markdown
        calls = []
        def fail_after_claim(*args):
            calls.append(args)
            if len(calls) > 1:
                raise OSError('disk busy')
            return writer(*args)
        with patch.object(self.store, 'write_markdown', side_effect=fail_after_claim):
            with self.assertRaises(OSError):
                self.engine.apply({})
        self.assertEqual(self.col.note_count(), 1)
        self.assertFalse(self.store.data['notes'])
        self.store = Store(self.root / 'profile')
        self.engine = Engine(self.adapter, self.store)
        self.sync()
        self.assertEqual(self.col.note_count(), 1)
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_pull_write_failure_does_not_lose_anki_edit(self):
        self.sync()
        _, note = self.live()
        note['Back'] = 'Do not lose this'
        self.col.update_note(note)
        self.scan()
        with patch.object(self.store, 'write_markdown', side_effect=OSError('disk busy')):
            with self.assertRaises(OSError):
                self.engine.apply({})
        self.sync()
        self.assertEqual(self.col.get_note(note.id)['Back'], 'Do not lose this')
        self.assertIn('Do not lose this', self.path.read_text(encoding='utf-8'))

    def test_renamed_notetype_uses_id(self):
        self.sync()
        model = self.col.models.get(self.model['id'])
        model['name'] = 'Renamed Basic'
        self.col.models.save(model)
        self.sync()
        self.assertIn('Renamed Basic', self.path.read_text(encoding='utf-8'))
        self.assertEqual(self.col.note_count(), 1)

    def test_renamed_field_requires_mapping(self):
        self.sync()
        model = self.col.models.get(self.model['id'])
        self.col.models.rename_field(model, model['flds'][0], 'Question')
        self.col.models.save(model)
        with self.assertRaises(SchemaChanged):
            self.scan()
        self.store.data['mappings'][str(model['id'])] = {'Front': 'Question'}
        self.sync()
        self.assertIn('Question：', self.path.read_text(encoding='utf-8'))
        self.assertNotIn('Front：', self.path.read_text(encoding='utf-8'))

    def test_tags_and_deck_edit_in_anki_written_to_hidden_metadata(self):
        self.sync()
        _, note = self.live()
        note.tags.append('added_in_anki')
        self.col.update_note(note)
        did = self.col.decks.id('Other')
        self.col.set_deck([card.id for card in note.cards()], did)
        self.sync()
        self.assertIn('added_in_anki', self.path.read_text(encoding='utf-8'))
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_config_change_overrides_prior_per_note_deck(self):
        self.sync()
        self.defaults['deck'] = 'New::Deck'
        self.sync()
        uid, note = self.live()
        self.assertEqual(self.adapter.read(note.id)['deck'], 'New::Deck')

    def test_crlf_and_bom_preserved(self):
        self.path.write_bytes(self.path.read_text(encoding='utf-8').replace('\n', '\r\n').encode('utf-8-sig'))
        self.sync()
        payload = self.path.read_bytes()
        self.assertTrue(payload.startswith(b'\xef\xbb\xbf'))
        self.assertIn(b'\r\n', payload)
        self.assertNotIn(b'\n', payload.replace(b'\r\n', b''))

    def test_images_import_and_export(self):
        image = self.folder / 'diagram.png'
        image.write_bytes(b'png-test-content')
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('**Answer**', '![diagram](diagram.png)'), encoding='utf-8')
        self.sync()
        _, note = self.live()
        self.assertIn('<img', note['Back'])
        note['Back'] = '<p>New text</p>' + note['Back']
        self.col.update_note(note)
        self.sync()
        self.assertIn('.fastcm-assets/', self.path.read_text(encoding='utf-8'))
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_reordered_fields_keep_content(self):
        self.sync()
        model = self.col.models.get(self.model['id'])
        self.col.models.reposition_field(model, model['flds'][1], 0)
        self.col.models.save(model)
        self.sync()
        _, note = self.live()
        self.assertIn('Question', note['Front'])
        self.assertIn('Answer', note['Back'])

    def test_multiple_notes_in_one_file(self):
        source = self.path.read_text(encoding='utf-8').replace('<!-- fastcm:end -->',
                       '---\nFront: Second\nBack: Another\n<!-- fastcm:end -->')
        self.path.write_text(source, encoding='utf-8')
        self.sync()
        self.assertEqual(self.col.note_count(), 2)
        self.sync()
        self.assertEqual(self.col.note_count(), 2)
        self.assertEqual(len(self.scan()), 2)

    def test_unlink_removes_internal_association_tag(self):
        self.sync()
        uid, note = self.live()
        self.path.write_text('Material only.', encoding='utf-8')
        self.sync('unlink')
        self.assertEqual(self.col.note_count(), 1)
        self.assertFalse(self.adapter.find(uid))

    def test_conflict_md_choice_respects_per_note_deck_override(self):
        self.sync()
        source = self.path.read_text(encoding='utf-8')
        source = source.replace('"deck":"Test::Sync"', '"deck":"FromMD"')
        self.path.write_text(source, encoding='utf-8')
        _, note = self.live()
        self.col.set_deck([card.id for card in note.cards()], self.col.decks.id('FromAnki'))
        self.assertIn('deck', self.scan()[0].conflicts)
        self.sync('md')
        self.assertEqual(self.adapter.read(note.id)['deck'], 'FromMD')

    def test_missing_image_reports_error_before_note_creation(self):
        source = self.path.read_text(encoding='utf-8').replace('**Answer**', '![](missing.png)')
        self.path.write_text(source, encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '找不到图片资源'):
            self.scan()
        self.assertEqual(self.col.note_count(), 0)

    def test_non_basic_note_type_and_chinese_fields(self):
        model = self.col.models.get(self.model['id'])
        self.col.models.rename_field(model, model['flds'][0], '问题')
        self.col.models.rename_field(model, model['flds'][1], '答案')
        self.col.models.save(model)
        source = self.path.read_text(encoding='utf-8').replace('Front：', '问题：').replace('Back:', '答案:')
        self.path.write_text(source, encoding='utf-8')
        self.sync()
        _, note = self.live()
        self.assertIn('Question', note['问题'])
        self.assertIn('Answer', note['答案'])

    def test_unchanged_anki_html_preserved_when_other_field_changes(self):
        self.sync()
        _, note = self.live()
        original_html = '<div style="color:red"><b>Styled question</b></div>'
        note['Front'] = original_html
        self.col.update_note(note)
        self.sync()
        source = self.path.read_text(encoding='utf-8').replace('**Answer**', 'New answer')
        self.path.write_text(source, encoding='utf-8')
        self.sync()
        self.assertEqual(self.col.get_note(note.id)['Front'], original_html)


if __name__ == '__main__':
    unittest.main()
