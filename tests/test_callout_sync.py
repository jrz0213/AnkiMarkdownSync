"""Round trips through real Anki notes and the normal sync engine."""
import unittest

import test_sync as fixture
from mdsync.profiles import save_profile


class CalloutSyncTests(unittest.TestCase):
    setUp = fixture.SyncTests.setUp
    tearDown = fixture.SyncTests.tearDown
    scan = fixture.SyncTests.scan
    sync = fixture.SyncTests.sync
    live = fixture.SyncTests.live

    def test_category_route_and_bidirectional_identity(self):
        for name in ('Note', 'Explain'):
            self.col.models.add_field(self.model, self.col.models.new_field(name))
        self.col.models.save(self.model)
        save_profile(self.store.data.setdefault('profiles', {}), '物理', dict(
            self.defaults, deck='课程::物理', callout_title='Front', callout_body='Back'))
        self.path.write_text('Before\n>[!md2anki：物理]- 力是什么？\n> 第一行\n> 第二行\n> Note：备注\n> 继续备注\nAfter\n', 'utf8')
        self.sync()
        uid, note = self.live()
        nid = note.id
        card = note.cards()[0]
        self.assertEqual(self.col.decks.name(card.did), '课程::物理')
        self.assertIn('第一行', note['Back'])
        self.assertIn('第二行', note['Back'])
        self.assertIn('继续备注', note['Note'])
        self.assertFalse(note['Explain'])
        self.assertEqual(self.scan()[0].status, '已同步')
        note['Explain'] = '<p>来自 Anki</p>'
        self.col.update_note(note)
        self.sync()
        saved = self.path.read_text('utf8')
        self.assertIn('来自 Anki', saved)
        self.assertIn('[!md2anki：物理]-', saved)
        self.assertEqual(saved.count('fastcm:note'), 1)
        self.assertTrue(all(line.startswith('>') for line in saved.splitlines() if 'fastcm:note' in line))
        self.assertTrue(saved.startswith('Before\n'))
        self.assertTrue(saved.endswith('After\n'))
        self.path.write_text(saved.replace('力是什么？', '怎样测量力？'), 'utf8')
        self.sync()
        self.assertIn('怎样测量力', self.col.get_note(nid)['Front'])
        self.assertEqual(note.cards()[0].id, card.id)
        self.assertEqual(self.scan()[0].status, '已同步')
        self.assertEqual(self.col.note_count(), 1)

    def test_unrelated_callouts_code_and_broken_category(self):
        self.path.write_text('> [!note]- x\n> Text\n\n```md\n>[!md2anki：missing]- Demo\n> A\n```\n', 'utf8')
        self.assertEqual(self.scan(), [])
        self.path.write_text('>[!md2anki：未知]- Question\n> answer', 'utf8')
        with self.assertRaisesRegex(ValueError, '未知'):
            self.scan()
        self.assertEqual(self.col.note_count(), 0)

    def test_other_plugins_markers_remain_prose_and_conflict_keeps_card(self):
        before = '#flashcards/Physics\nText::Answer\n> [!tip] Example\n> note\n\n'
        self.path.write_text(before + '> [!md2anki]- Q\n> original\n', 'utf8')
        self.sync()
        _, note = self.live()
        card_id = note.cards()[0].id
        note['Back'] = 'Anki edit'
        self.col.update_note(note)
        self.path.write_text(self.path.read_text('utf8').replace('> original', '> MD edit'), 'utf8')
        job, = self.scan()
        self.assertIn('Back', job.conflicts)
        self.engine.apply({job.uid: {'Back':'anki'}})
        self.assertEqual(self.col.card_count(), 1)
        self.assertEqual(self.col.get_note(note.id).cards()[0].id, card_id)
        self.assertTrue(self.path.read_text('utf8').startswith(before))
        self.assertEqual(self.scan()[0].status, '已同步')

    def test_read_marker_cannot_split_linked_callout(self):
        self.path.write_text('>[!md2anki]- Q\n> first\n> second\n', 'utf8')
        self.sync()
        source = self.path.read_text('utf8').replace('> second', '<!-- fastcm:read-until -->\n> second')
        self.path.write_text(source, 'utf8')
        with self.assertRaisesRegex(ValueError, '完整'):
            self.scan()
        self.assertEqual(self.col.note_count(), 1)
        self.assertEqual(self.path.read_text('utf8'), source)

    def test_sync_preserves_list_item_indentation(self):
        self.path.write_text('- a list item\n  > [!md2anki]- Q\n  > response\n', 'utf8')
        self.sync()
        _, note = self.live()
        note['Back'] = 'updated'
        self.col.update_note(note)
        self.sync()
        lines = self.path.read_text('utf8').splitlines()
        self.assertEqual(lines[0], '- a list item')
        self.assertTrue(all(line.startswith('  >') for line in lines[1:]))
        self.assertEqual(self.scan()[0].status, '已同步')
