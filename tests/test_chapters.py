import importlib
import json
import unittest
from unittest.mock import patch

import test_sync as fixture
from mdsync.chapters import scan_chapters, commit_chapters
from mdsync.materials import Draft
from mdsync.profiles import save_profile
from test_ui_v03 import host, accept_review


class ChapterTests(unittest.TestCase):
    setUp = fixture.SyncTests.setUp
    tearDown = fixture.SyncTests.tearDown

    def scan(self):
        return scan_chapters(self.folder, 3, self.defaults, self.store.data.get('profiles', {}), self.engine.field_names)

    def commit(self, drafts):
        return commit_chapters(drafts, self.folder, 3, {'class': 'word'}, self.model, self.store, self.defaults,
                               self.engine.field_names, lambda fields, path: None)

    def test_scoped_headings_progress_and_manual_qa(self):
        self.path.write_text('# Book\n## A\n### Speed\nhello\n\n```md\n### code\n```\n'
                             '<!--\n### comment\n-->\n<!-- fastcm:start -->\n#### QA\nFront: Q\nBack: A\n'
                             '---\nFront: Q2\nBack: A2\n<!-- fastcm:end -->\n## B\nMomentum\n'
                             '<!-- fastcm:read-until -->\n## C\nunread\n', encoding='utf-8')
        sections = self.scan()
        self.assertEqual([s.heading for s in sections], ['Book › A › Speed', 'Book › B'])
        self.assertEqual([len(s.existing) for s in sections], [2, 0])
        self.assertNotIn('Back: A', sections[0].text)
        self.assertEqual(sections[1].text, 'Momentum')

    def test_append_retry_change_and_sync(self):
        save_profile(self.store.data.setdefault('profiles', {}), 'word', self.defaults)
        self.path.write_text('## One\n### A\nMaterial\n## Two\nOther\n', encoding='utf-8')
        source = self.scan()[0]
        drafts = [Draft(source, {'Front': f'Q{i}', 'Back': 'A'}) for i in range(2)]
        self.assertEqual(self.commit(drafts), 1)
        self.assertEqual(self.commit(drafts), 0)
        self.assertIn('#### QA', self.path.read_text(encoding='utf-8'))
        source = self.scan()[0]
        self.assertEqual(len(source.existing), 2)
        extra = Draft(source, {'Front': 'extra', 'Back': 'A'})
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('Other', 'Edited elsewhere'), encoding='utf-8')
        self.assertEqual(self.commit([extra]), 1)
        source = self.scan()[0]
        self.assertEqual(len(source.existing), 3)
        self.assertEqual(self.path.read_text(encoding='utf-8').count('#### QA'), 1)
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('Material', 'Changed'), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '已改变'):
            self.commit([Draft(source, {'Front': 'new', 'Back': 'A'})])
        jobs = self.engine.scan(self.folder, self.defaults)
        self.engine.apply({j.uid: 'auto' for j in jobs})
        self.assertEqual(self.col.note_count(), 3)


    def test_sidecar_keeps_generated_qa_visible_without_reading_ahead(self):
        save_profile(self.store.data.setdefault('profiles', {}), 'word', self.defaults)
        self.path.write_text('## A\nFirst paragraph\n\nUnread paragraph\n## B\nUnread chapter', encoding='utf-8')
        self.path.with_name(self.path.name + '.fastcm-read.json').write_text(
            json.dumps({'paragraph': 'First paragraph'}), encoding='utf-8')
        section, = self.scan()
        self.assertEqual(section.text, 'First paragraph')
        self.commit([Draft(section, {'Front': 'Q', 'Back': 'Answer'})])
        section, = self.scan()
        self.assertEqual(section.text, 'First paragraph')
        self.assertEqual(len(section.existing), 1)
        self.assertEqual(len(self.engine.scan(self.folder, self.defaults)), 1)


class ChapterWindowTests(unittest.TestCase):
    def test_tree_defaults_open_and_confirm_review(self):
        with host() as ctx:
            path = ctx.folder / 'Book.md'
            path.write_text('## Intro\n### A\nMaterial\n## B\nMore\n<!-- fastcm:start -->\nFront: Q\nBack: A\n<!-- fastcm:end -->\n', encoding='utf-8')
            ui = importlib.import_module(ctx.package + '.chapters_ui')
            window = ui.ChaptersDialog(ctx.dialog)
            self.assertEqual(window.tree.topLevelItemCount(), 1, window.status.text())
            group = window.tree.topLevelItem(0)
            self.assertEqual(group.childCount(), 2)
            self.assertEqual(group.child(1).childCount(), 0)
            self.assertEqual([(c.isChecked(), n.value()) for _, c, n in window.rows], [(True, 1), (False, 0)])
            with patch.object(ui, 'open_target', return_value=True) as target:
                window.tree.itemWidget(group.child(1), 2).click()
                self.assertEqual(target.call_args.args[0], path)
                self.assertEqual(target.call_args.kwargs['needle'], 'Front: Q')
            window.ai.addItem('Test', 'fixture')
            window.ai.setCurrentIndex(window.ai.findData('fixture'))
            class Work:
                def __init__(self, owner, tasks, done, fail):
                    self.done, self.tasks = done, tasks
                def start(self):
                    assert self.tasks[0][3] == ['Front', 'Back']
                    self.done([[{'Front': 'New', 'Back': 'Answer'}]])
            with patch.object(ui, 'AIWork', Work), patch.object(ui, 'resolve_connection', return_value=({}, '')), patch.object(ui.DraftReview, 'exec', accept_review):
                window.generate()
            self.assertEqual(len(window.rows[0][0].existing), 1, window.status.text())
            self.assertEqual(window.rows[0][2].value(), 0)
            window.close()


    def test_edit_refresh_failure_and_retry(self):
        with host() as ctx:
            path = ctx.folder / 'Book.md'
            path.write_text('### A\nMaterial\n### B\n<!-- fastcm:start -->\nFront: Q\nBack: A\n<!-- fastcm:end -->', 'utf8')
            ui = importlib.import_module(ctx.package + '.chapters_ui')
            with patch.object(ui, 'connection_choices', return_value=[('a','AI')]):
                window = ui.ChaptersDialog(ctx.dialog)
            _, check, count = window.rows[0]
            count.setValue(0)
            self.assertFalse(check.isChecked())
            self.assertFalse(window.generate_button.isEnabled())
            check.setChecked(True)
            self.assertEqual(count.value(), 1)
            count.setValue(5)
            check.setChecked(False)
            self.assertEqual(count.value(), 5)
            count.setValue(3)
            self.assertTrue(check.isChecked())
            self.assertIn('3 篇笔记', window.summary.text())
            self.assertFalse(window.rows[1][2].isEnabled())
            group = window.tree.topLevelItem(0)
            window.tree.setCurrentItem(group.child(0))
            group.setExpanded(False)
            invalid = ctx.folder / 'bad.md'
            invalid.write_bytes(b'\xff')
            window.scan()
            self.assertIn('bad.md', window.status.text())
            self.assertIs(window.rows[0][1], check)
            self.assertFalse(window.generate_button.isEnabled())
            invalid.write_text('### Bad\n<!-- fastcm:chapter {"uuid":123} -->\nBody', 'utf8')
            window.scan()
            self.assertIn('bad.md', window.status.text())
            self.assertFalse(window.generate_button.isEnabled())
            invalid.unlink()
            window.scan()
            self.assertEqual(window.rows[0][2].value(), 3)
            self.assertFalse(window.tree.topLevelItem(0).isExpanded())
            self.assertTrue(window.generate_button.isEnabled())
            group = window.tree.topLevelItem(0)
            self.assertIs(window.tree.currentItem(), group.child(0))
            with patch.object(ui, 'open_target', return_value=True) as opened:
                window.tree.itemWidget(group.child(1), 2).click()
                self.assertEqual(opened.call_args.args[0], path)
            window.close()

    def test_restore_settings_and_require_replacement_ai(self):
        with host() as ctx:
            ui = importlib.import_module(ctx.package + '.chapters_ui')
            (ctx.folder / 'A.md').write_text('## Chapter\nMaterial', 'utf8')
            with patch.object(ui, 'connection_choices', return_value=[('a','One'), ('b','Two')]):
                window = ui.ChaptersDialog(ctx.dialog)
                window.ai.setCurrentIndex(window.ai.findData('b'))
                window.level.setCurrentIndex(window.level.findData(2))
                window.close()
                store = ctx.dialog.store
                ctx.dialog.store = type(store)(store.root.parent)
                window = ui.ChaptersDialog(ctx.dialog)
                self.assertEqual((window.level.currentData(), window.ai.currentData()), (2, 'b'))
                window.close()
            with patch.object(ui, 'connection_choices', return_value=[('a','One')]):
                window = ui.ChaptersDialog(ctx.dialog)
                self.assertEqual(window.ai.currentText(), '请选择 AI 配置')
                self.assertFalse(window.generate_button.isEnabled())
                window.ai.setCurrentIndex(window.ai.findData('a'))
                self.assertTrue(window.generate_button.isEnabled())
                window.close()

    def test_mixed_route_ai_preview_requires_confirmation(self):
        with host() as ctx:
            first = ctx.folder / 'Physics'
            second = ctx.folder / 'English'
            first.mkdir()
            second.mkdir()
            paths = [first / 'chapter.md', second / 'chapter.md']
            for path in paths:
                path.write_text('### Chapter\nMaterial', 'utf8')
            profiles = ctx.dialog.store.data['profiles']
            base = dict(next(iter(profiles.values()))['values'])
            save_profile(profiles, 'Physics', {**base, 'deck': 'Physics', 'qa_format': 'callout'})
            save_profile(profiles, 'English', {**base, 'deck': 'English'})
            ctx.dialog.path_rules = '/Physics/ => Physics\n/English/ => English'
            ctx.dialog.save_settings()
            ui = importlib.import_module(ctx.package + '.chapters_ui')
            with patch.object(ui, 'connection_choices', return_value=[('fixture', 'Test')]):
                window = ui.ChaptersDialog(ctx.dialog)

            class Work:
                def __init__(self, owner, tasks, done, fail):
                    self.tasks, self.done = tasks, done

                def start(self):
                    self.done([[{'Front': 'New question', 'Back': 'New answer'}] for _ in self.tasks])

            def confirm(review):
                for idx, deck in enumerate(['English', 'Physics']):
                    row = review.listing.item(idx).text()
                    self.assertIn(deck, row)
                    self.assertIn('Basic', row)
                    self.assertIn('New question', row)
                    self.assertIn('New answer', row)
                self.assertEqual(ctx.col.note_count(), 0)
                self.assertTrue(all(path.read_text('utf8') == '### Chapter\nMaterial' for path in paths))
                return accept_review(review)

            with patch.object(ui, 'AIWork', Work), patch.object(ui, 'resolve_connection', return_value=({}, '')), patch.object(ui.DraftReview, 'exec', confirm):
                window.generate()
            self.assertIn('[!md2anki：Physics]-', paths[0].read_text('utf8'))
            self.assertIn('Front：New question', paths[1].read_text('utf8'))
            self.assertEqual(ctx.col.note_count(), 0)
            window.close()
