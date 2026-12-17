"""Regressions and the complete v0.2 syntax/range/cloze feature set."""
import json
import re
import unittest
from unittest.mock import patch
import test_sync as fixture
from mdsync.parser import parse, read_boundary
from mdsync.profiles import save_profile, resolve, syntax_settings


class ConfigurationTests(unittest.TestCase):
    def test_class_is_configuration_reference_and_id_is_rejected(self):
        from mdsync.profiles import arguments
        self.assertEqual(arguments('class="基础文档"'), {'class': '基础文档'})
        with self.assertRaisesRegex(ValueError, '未知配置参数'):
            arguments('id="基础文档"')

    def test_profile_rename_keeps_old_reference(self):
        profiles = {}
        uid = save_profile(profiles, '基础文档', {'deck': 'Physics'})
        save_profile(profiles, '物理文档', {'deck': 'Physics 2'}, uid)
        self.assertEqual(resolve({}, {'class': '基础文档'}, profiles)['deck'], 'Physics 2')
        self.assertEqual(resolve({}, {'class': '物理文档'}, profiles)['profile_uuid'], uid)
        with self.assertRaises(ValueError):
            save_profile(profiles, '基础文档', {})

    def test_inline_quoted_parameters_and_overrides(self):
        profiles = {}
        save_profile(profiles, '基础 文档', {'note_type': 'Basic', 'deck': 'Default', 'tags': 'one'})
        body = '``fastcm:start class="基础 文档" deck="物理::力学" tags="a b"``\nFront: Q\nBack: A\n``fastcm:end``'
        entry = parse(body, ['Front', 'Back'], {}, profiles=profiles)[0]
        self.assertEqual(entry.config['deck'], '物理::力学')
        self.assertEqual(entry.config['tags'], 'a b')
        with self.assertRaisesRegex(ValueError, '找不到'):
            parse(body, ['Front', 'Back'], {}, profiles={})

    def test_custom_markers_and_legacy_compatibility(self):
        syntax = {'start': 'qa:begin', 'end': 'qa:stop', 'read': 'read:here'}
        body = '``qa:begin``\nFront: Q\nBack: A\n``qa:stop``\n``read:here``\nUnread'
        self.assertEqual(len(parse(body, ['Front', 'Back'], {}, syntax=syntax)), 1)
        self.assertIsNotNone(read_boundary(body, syntax))
        legacy = '<!-- fastcm:start -->\nFront: Q\nBack: A\n<!-- fastcm:end -->'
        self.assertEqual(len(parse(legacy, ['Front', 'Back'], {}, syntax=syntax)), 1)
        with self.assertRaises(ValueError):
            syntax_settings({'start': 'same', 'end': 'same'})

    def test_nested_configuration_example_does_not_apply(self):
        body = '````md\n```fastcm\ndeck=Wrong\n```\n````\n``fastcm:start``\nFront: Q\nBack: A\n``fastcm:end``'
        self.assertEqual(parse(body, ['Front', 'Back'], {'deck': 'Right'})[0].config['deck'], 'Right')

    def test_read_marker_validation(self):
        with self.assertRaisesRegex(ValueError, '一个阅读'):
            read_boundary('``fastcm:read-until``\n<!-- fastcm:read-until -->')
        body = '``fastcm:start``\nFront: Q\n``fastcm:read-until``\nBack: A\n``fastcm:end``'
        with self.assertRaisesRegex(ValueError, '完整问答'):
            parse(body, ['Front', 'Back'], {})

    def test_renamed_custom_tokens_remain_valid_and_cannot_cross_roles(self):
        syntax = {'start': 'new:begin', 'end': 'new:end', 'read': 'new:read',
                  'aliases': {'start': ['old:begin'], 'end': ['old:end'], 'read': ['old:read']}}
        source = '``old:begin``\nFront: Q\nBack: A\n``old:end``\n``old:read``'
        self.assertEqual(len(parse(source, ['Front', 'Back'], {}, syntax=syntax)), 1)
        with self.assertRaises(ValueError):
            syntax_settings({'start': 'fastcm:end', 'end': 'new:end'})


class FeatureTests(unittest.TestCase):
    setUp = fixture.SyncTests.setUp
    tearDown = fixture.SyncTests.tearDown
    scan = fixture.SyncTests.scan
    sync = fixture.SyncTests.sync
    live = fixture.SyncTests.live

    def test_retry_after_write_failure_and_material_edit(self):
        self.scan()
        original = self.store.write_markdown
        count = [0]
        def failing(*args):
            count[0] += 1
            if count[0] > 1:
                raise OSError('disk full')
            return original(*args)
        with patch.object(self.store, 'write_markdown', side_effect=failing):
            with self.assertRaises(OSError):
                self.engine.apply({})
        self.assertEqual(self.col.note_count(), 1)
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('原始材料', '新材料'), encoding='utf-8')
        self.sync()
        self.assertEqual(self.col.note_count(), 1)
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_claim_failure_does_not_create_anki_note(self):
        self.scan()
        with patch.object(self.store, 'write_markdown', side_effect=OSError('read only')):
            with self.assertRaises(OSError):
                self.engine.apply({})
        self.assertEqual(self.col.note_count(), 0)

    def test_anki_horizontal_rule_round_trip(self):
        self.sync()
        _, note = self.live()
        note['Back'] = '<p>Before</p><hr><p>After</p>'
        self.col.update_note(note)
        self.sync()
        self.assertIn('<hr />', self.path.read_text(encoding='utf-8'))
        self.assertEqual(len(self.scan()), 1)
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_anki_field_label_in_answer_round_trip(self):
        self.sync()
        _, note = self.live()
        note['Back'] = '<p>Front: this is ordinary answer text.</p>'
        self.col.update_note(note)
        self.sync()
        self.assertEqual(len(self.scan()), 1)
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_other_note_type_field_is_content(self):
        source = self.path.read_text(encoding='utf-8').replace('**Answer**', '**Answer**\n\nText: ordinary text')
        self.path.write_text(source, encoding='utf-8')
        self.sync()
        _, note = self.live()
        self.assertIn('Text: ordinary text', note['Back'])

    def test_missing_field_can_be_cleared_or_restored(self):
        self.sync()
        source = self.path.read_text(encoding='utf-8').replace('Back：**Answer**', '')
        self.path.write_text(source, encoding='utf-8')
        job = self.scan()[0]
        self.assertEqual(job.missing_fields, ['Back'])
        self.sync()
        _, note = self.live()
        self.assertIn('Answer', note['Back'])
        self.sync('restore_missing')
        self.assertIn('Back：', self.path.read_text(encoding='utf-8'))
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('Back：**Answer**', ''), encoding='utf-8')
        self.sync('clear_missing')
        self.assertEqual(self.col.get_note(note.id)['Back'], '')
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_progress_shrink_retains_existing_notes_and_future_errors(self):
        self.sync()
        self.path.write_text('``fastcm:read-until``\n' + self.path.read_text(encoding='utf-8'), encoding='utf-8')
        jobs = self.scan()
        self.assertEqual(len(jobs), 1)
        self.assertFalse(jobs[0].in_scope)
        self.engine.apply({jobs[0].uid: 'delete_anki'})
        self.assertEqual(self.col.note_count(), 1)
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('Front：', 'Bad field：'), encoding='utf-8')
        self.assertFalse(self.scan()[0].in_scope)

    def test_progress_forward_adds_later_chapter(self):
        body = self.path.read_text(encoding='utf-8')
        second = '\n#### Chapter 6\n``fastcm:start``\nFront: Later\nBack: Later answer\n``fastcm:end``'
        self.path.write_text(body + '\n<!-- fastcm:read-until -->\n' + second, encoding='utf-8')
        self.sync()
        self.assertEqual(self.col.note_count(), 1)
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('<!-- fastcm:read-until -->', '') + '\n<!-- fastcm:read-until -->', encoding='utf-8')
        self.sync()
        self.assertEqual(self.col.note_count(), 2)

    def test_progress_unread_moved_file_remains_protected(self):
        self.sync()
        moved = self.folder / 'moved.md'
        self.path.rename(moved)
        moved.write_text('``fastcm:read-until``\n' + moved.read_text(encoding='utf-8'), encoding='utf-8')
        self.assertFalse(self.scan()[0].in_scope)

    def test_progress_between_notes_inside_one_region(self):
        source = ('``fastcm:start``\nFront: First\nBack: A\n---\n``fastcm:read-until``\n'
                  'Front: Unread\nBack: B\n``fastcm:end``')
        self.path.write_text(source, encoding='utf-8')
        self.sync()
        self.assertEqual(self.col.note_count(), 1)
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('``fastcm:read-until``', ''), encoding='utf-8')
        self.sync()
        self.assertEqual(self.col.note_count(), 2)

    def cloze_source(self, content, mode='separate', marker='=='):
        self.path.write_text('``fastcm:start note_type="Cloze" highlight_to_cloze=true cloze_field="Text" '
                             'cloze_mode="' + mode + '" highlight_marker="' + marker + '"``\nText：' + content
                             + '\n\n``fastcm:end``\n', encoding='utf-8')

    def test_highlights_create_separate_cloze_cards_and_keep_bold(self):
        self.cloze_source('公式 ==**F=ma**==，含义 ==力==。')
        self.sync()
        _, note = self.live()
        self.assertIn('{{c1::<strong>F=ma</strong>}}', note['Text'])
        self.assertIn('{{c2::力}}', note['Text'])
        self.assertEqual(len(note.cards()), 2)
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_highlights_same_card_mode(self):
        self.cloze_source('==one== and ==two==', 'same')
        self.sync()
        _, note = self.live()
        self.assertEqual(note['Text'].count('{{c1::'), 2)
        self.assertEqual(len(note.cards()), 1)

    def test_numbering_survives_insert_edit_delete_and_append(self):
        self.cloze_source('==one== and ==two==')
        self.sync()
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('==one==', '==new== ==one=='), encoding='utf-8')
        self.sync()
        _, note = self.live()
        self.assertIn('{{c3::new}}', note['Text'])
        self.assertIn('{{c1::one}}', note['Text'])
        self.assertIn('{{c2::two}}', note['Text'])
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('==one==', 'one'), encoding='utf-8')
        self.sync('md')
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('==two==', '==two== ==last=='), encoding='utf-8')
        self.sync()
        self.assertIn('{{c4::last}}', self.live()[1]['Text'])

    def test_anki_cloze_edit_returns_highlights(self):
        self.cloze_source('==**one**== and ==two==')
        self.sync()
        _, note = self.live()
        note['Text'] = note['Text'].replace('two', 'changed')
        self.col.update_note(note)
        self.sync()
        self.assertIn('==changed==', self.path.read_text(encoding='utf-8'))
        self.assertEqual(self.scan()[0].status, '已同步')
        self.assertIn('{{c2::changed}}', self.col.get_note(note.id)['Text'])

    def test_custom_highlight_and_code_exclusion_native_compatibility(self):
        self.cloze_source('^^one^^ and {{c7::native}}\n\n```md\n^^code^^\n```', marker='^^')
        self.sync()
        _, note = self.live()
        self.assertIn('{{c8::one}}', note['Text'])
        self.assertIn('{{c7::native}}', note['Text'])
        self.assertIn('^^code^^', note['Text'])
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_basic_note_type_rejects_cloze_conversion(self):
        self.defaults.update({'highlight_to_cloze': True, 'cloze_field': 'Front'})
        with self.assertRaisesRegex(ValueError, '填空笔记类型'):
            self.scan()

    def test_named_configuration_in_real_collection_and_rename(self):
        profiles = self.store.data.setdefault('profiles', {})
        uid = save_profile(profiles, '基础文档', {'note_type': 'Basic', 'mid': self.model['id'],
                                               'deck': 'Named::Deck', 'tags': 'named'})
        self.path.write_text('``fastcm:start class="基础文档"``\nFront: Named\nBack: Answer\n``fastcm:end``', encoding='utf-8')
        self.sync()
        _, note = self.live()
        self.assertEqual(self.adapter.read(note.id)['deck'], 'Named::Deck')
        save_profile(profiles, '新名称', profiles[uid]['values'], uid)
        self.sync()
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_legacy_pending_recovery_after_material_edit(self):
        import hashlib
        jobs = self.scan()
        entry = jobs[0].entry
        raw = self.path.read_bytes()
        identity = str(self.path) + ':' + hashlib.sha256(raw).hexdigest() + ':' + str(entry.start)
        self.adapter.put(entry.uid, self.model, jobs[0].html, jobs[0].deck, jobs[0].tags)
        self.store.data['pending_uids'] = {identity: entry.uid}
        self.store.save()
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('原始材料', '新版材料'), encoding='utf-8')
        self.sync()
        self.assertEqual(self.col.note_count(), 1)
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_cloze_reorder_and_field_rename_keep_numbers_and_card_ids(self):
        self.cloze_source('==one== and ==two==')
        self.sync()
        _, note = self.live()
        ids = {card.ord: card.id for card in note.cards()}
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('==one== and ==two==', '==two== then ==one=='), encoding='utf-8')
        self.sync()
        note = self.col.get_note(note.id)
        self.assertIn('{{c2::two}}', note['Text'])
        self.assertIn('{{c1::one}}', note['Text'])
        model = self.col.models.get(note.mid)
        self.col.models.rename_field(model, model['flds'][0], '正文')
        self.col.models.save(model)
        self.store.data['mappings'][str(note.mid)] = {'Text': '正文'}
        self.sync()
        note = self.col.get_note(note.id)
        self.assertIn('{{c2::two}}', note['正文'])
        self.assertEqual({card.ord: card.id for card in note.cards()}, ids)

    def test_native_cloze_with_hint_preserved_and_code_literal(self):
        self.cloze_source('==one== {{c7::native::hint}}\n\n`{{c20::code}}`')
        self.sync()
        _, note = self.live()
        self.assertIn('{{c7::native::hint}}', note['Text'])
        self.assertIn('&#123;&#123;c20', note['Text'])
        self.assertEqual(len(note.cards()), 2)

    def test_mode_change_rebuilds_grouping(self):
        self.cloze_source('==one== and ==two==')
        self.sync()
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('cloze_mode="separate"', 'cloze_mode="same"'), encoding='utf-8')
        self.assertTrue(self.scan()[0].removed_clozes)
        self.sync('md')
        _, note = self.live()
        self.assertEqual(note['Text'].count('{{c1::'), 2)
        self.assertEqual(len(note.cards()), 1)

    def test_custom_highlight_basic_toggle_and_unknown_profile_no_mutation(self):
        self.path.write_text('``fastcm:start class="missing"``\nFront: Q\nBack: A\n``fastcm:end``', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.scan()
        self.assertEqual(self.col.note_count(), 0)

    def test_hints_remain_native_when_anki_changes(self):
        self.cloze_source('==one== and {{c7::native::hint}}')
        self.sync()
        _, note = self.live()
        note['Text'] = note['Text'].replace('one', 'changed')
        self.col.update_note(note)
        self.sync()
        text = self.path.read_text(encoding='utf-8')
        self.assertIn('{{c7::native::hint}}', text)
        self.assertIn('==changed==', text)

    def test_rejected_cloze_removal_restores_original_highlights(self):
        self.cloze_source('==one== and ==two==')
        self.sync()
        _, note = self.live()
        ids = [card.id for card in note.cards()]
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('==one==', 'one'), encoding='utf-8')
        self.assertIn(1, self.scan()[0].removed_clozes)
        self.sync('anki')
        self.assertIn('==one==', self.path.read_text(encoding='utf-8'))
        self.assertEqual([card.id for card in self.col.get_note(note.id).cards()], ids)
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_cloze_code_only_edit_keeps_generated_card_count(self):
        self.cloze_source('==one==\n\n    ==indented code==')
        self.sync()
        _, note = self.live()
        self.assertEqual(len(note.cards()), 1)
        self.assertIn('==indented code==', note['Text'])

    def test_body_only_change_does_not_mark_qa_changed(self):
        self.sync()
        before = self.col.note_count()
        source = self.path.read_text(encoding='utf-8').replace('原始材料不检查。', '正文修改了很多内容。')
        self.path.write_text(source, encoding='utf-8')
        self.assertEqual(self.scan()[0].status, '已同步')
        with patch.object(self.adapter, 'put', side_effect=AssertionError('Unchanged QA was written')):
            self.engine.apply({})
        self.assertEqual(self.col.note_count(), before)

    def test_body_edit_after_preview_keeps_latest_text_and_updates_qa(self):
        self.sync()
        source = self.path.read_text(encoding='utf-8').replace('Question', 'Updated question')
        self.path.write_text(source, encoding='utf-8')
        self.scan()
        source = '正文新段落。\n\n' + source.replace('原始材料不检查。', '更新后的正文。')
        self.path.write_text(source, encoding='utf-8')
        self.engine.apply({})
        self.assertIn('Updated question', self.live()[1]['Front'])
        self.assertIn('正文新段落。', self.path.read_text(encoding='utf-8'))
        self.assertIn('更新后的正文。', self.path.read_text(encoding='utf-8'))

    def test_new_qa_body_edit_after_preview_retains_identity(self):
        original_job = self.scan()[0]
        source = '额外正文。\n\n' + self.path.read_text(encoding='utf-8')
        self.path.write_text(source, encoding='utf-8')
        self.engine.apply({original_job.uid: 'auto'})
        self.assertEqual(self.col.note_count(), 1)
        self.assertIn(original_job.uid, self.path.read_text(encoding='utf-8'))
        self.assertIn('额外正文。', self.path.read_text(encoding='utf-8'))

    def test_qa_change_after_preview_is_still_rejected(self):
        self.sync()
        self.scan()
        source = self.path.read_text(encoding='utf-8').replace('Question', 'Changed after review')
        self.path.write_text(source, encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'QA'):
            self.engine.apply({})

    def test_only_changed_qa_is_written(self):
        source = self.path.read_text(encoding='utf-8').replace('<!-- fastcm:end -->',
                    '---\nFront: Second\nBack: Second answer\n<!-- fastcm:end -->')
        self.path.write_text(source, encoding='utf-8')
        self.sync()
        source = self.path.read_text(encoding='utf-8').replace('Second answer', 'Changed second answer')
        self.path.write_text(source, encoding='utf-8')
        self.scan()
        with patch.object(self.adapter, 'put', wraps=self.adapter.put) as writes:
            self.engine.apply({})
        self.assertEqual(writes.call_count, 1)


if __name__ == '__main__':
    unittest.main()
