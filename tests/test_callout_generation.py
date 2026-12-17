"""Callout generation through templates, marked material and chapter drafts."""
import importlib
import unittest

import test_sync as fixture
from test_ui_v03 import host
from mdsync.chapters import scan_chapters, commit_chapters
from mdsync.materials import Draft, scan_folder, commit_drafts
from mdsync.profiles import save_profile


class GeneratedCallouts(unittest.TestCase):
    setUp = fixture.SyncTests.setUp
    tearDown = fixture.SyncTests.tearDown

    def test_material_retry_and_chapter_scan(self):
        name = '分类 一'
        settings = {**self.defaults, 'mid': self.model['id'], 'qa_format': 'callout',
                    'callout_title': 'Back', 'callout_body': 'Front'}
        profiles = self.store.data.setdefault('profiles', {})
        save_profile(profiles, name, settings)
        self.path.write_text('# Chapter\nSource #anki\n\n>[!md2anki：分类 一]- Prior\n> Old answer\n', encoding='utf8')
        material, = scan_folder(self.folder)[0]
        draft = Draft(material, {'Front': 'Body', 'Back': 'Title'})
        self.assertEqual(commit_drafts([draft], name, self.model, self.store), 1)
        self.assertEqual(commit_drafts([draft], name, self.model, self.store), 0)
        self.assertEqual(scan_folder(self.folder)[0][0].generated, [draft.uid])

        def scan():
            return scan_chapters(self.folder, 3, self.defaults, profiles, self.engine.field_names)[0]

        chapter = scan()
        self.assertNotIn('Old answer', chapter.text)
        self.assertCountEqual([entry.fields['Back'] for entry in chapter.existing], ['Prior', 'Title'])
        new = Draft(chapter, {'Front': 'New answer', 'Back': 'New title'})
        commit_chapters([new], self.folder, 3, {**settings, 'class': name}, self.model, self.store,
                        self.defaults, self.engine.field_names, lambda *args: None)
        self.assertEqual(scan().existing[-1].fields, new.fields)
        self.assertEqual(scan().existing[-1].format, 'callout')
        self.assertIn('md2anki：分类 一', self.path.read_text(encoding='utf8'))


class CalloutConfiguration(unittest.TestCase):
    def test_widget_mapping_and_reusable_template(self):
        with host() as ctx:
            ui = importlib.import_module(ctx.package + '.ui')
            profile = next(iter(ctx.dialog.store.data['profiles'].values()))
            dialog = ui.ConfigurationDialog(ctx.dialog, profile['values'], profile)
            self.assertEqual(dialog.qa_format.currentData(), 'fields')
            dialog.qa_format.setCurrentIndex(dialog.qa_format.findData('callout'))
            dialog.callout_title.setCurrentText('Back')
            dialog.callout_body.setCurrentText('Front')
            values = dialog.values()
            profile['values'] = values
            model = ctx.dialog.adapter.model(model_id=values['mid'])
            for name in (profile['name'], ''):
                template = ui.sample(model, 'Test', '', name, values=values)
                self.assertNotIn('fastcm:note', template)
                if name:
                    self.assertIn('md2anki：' + name, template)
                path = ctx.folder / 'template.md'
                path.write_text(template, encoding='utf8')
                job, = ctx.dialog.engine.scan(ctx.folder, ctx.dialog.defaults())
                self.assertEqual(job.entry.fields, {'Back': '在这里填写问题。', 'Front': '在这里填写答案。'})
            dialog.deleteLater()
