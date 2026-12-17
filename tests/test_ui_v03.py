"""New v0.3 workflows through actual Qt widgets and an isolated Anki collection."""
from contextlib import contextmanager
import importlib.util
import json
import os
import sys
import tempfile
import threading
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
import test_sync as fixture
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6 import QtCore, QtGui, QtWidgets
from anki.collection import Collection
from test_v03 import FakeVault


@contextmanager
def host():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        collection = Collection(str(root / 'collection.anki2'))
        window = QtWidgets.QMainWindow()
        window.col = collection
        window.pm = types.SimpleNamespace(profileFolder=lambda: str(root / 'profile'))
        window.form = types.SimpleNamespace(menuTools=window.menuBar().addMenu('工具'))
        window.reset = lambda: None
        aqt = types.ModuleType('aqt')
        aqt.mw = window
        aqt.gui_hooks = types.SimpleNamespace(profile_will_close=[], browser_menus_did_init=[])
        qt = types.ModuleType('aqt.qt')
        for source in (QtCore, QtGui, QtWidgets):
            for name in dir(source):
                if not name.startswith('_'):
                    setattr(qt, name, getattr(source, name))
        with patch.dict(sys.modules, {'aqt': aqt, 'aqt.qt': qt}):
            name = 'v03_ui_' + uuid.uuid4().hex
            spec = importlib.util.spec_from_file_location(name, fixture.ROOT / 'src/__init__.py',
                                                         submodule_search_locations=[str(fixture.ROOT / 'src')])
            entry = importlib.util.module_from_spec(spec)
            sys.modules[name] = entry
            spec.loader.exec_module(entry)
            entry.open_sync()
            ui = sys.modules[name + '.ui']
            dialog = ui._dialog
            folder = root / 'md'
            folder.mkdir()
            dialog.folder.setText(str(folder))
            model = collection.models.by_name('Basic')
            profiles = dialog.store.data.setdefault('profiles', {})
            uid = ui.save_profile(profiles, '基础文档', {'mid': model['id'], 'note_type': model['name'],
                                                       'deck': 'Test', 'tags': ''})
            dialog.refresh_profiles(uid)
            with patch.object(ui.QMessageBox, 'warning', side_effect=AssertionError('Unexpected warning')):
                yield types.SimpleNamespace(app=app, root=root, folder=folder, col=collection, window=window,
                                            aqt=aqt, dialog=dialog, package=name)
            entry.on_profile_close()
            window.close()
            app.processEvents()
            QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        collection.close()


def accept_review(review):
    review.confirm()
    if review.result() != QtWidgets.QDialog.DialogCode.Accepted:
        raise AssertionError(review.status.text())
    return review.result()


class WorkflowTests(unittest.TestCase):
    def test_unclaimed_qa_skip_survives_refresh_and_auto_sync(self):
        with host() as ctx:
            path = ctx.folder / 'new.md'
            path.write_text('``fastcm:start``\nFront: New Q\nBack: A\n``fastcm:end``', encoding='utf-8')
            ctx.dialog.scan()
            uid = ctx.dialog.rows[0].uid
            control = ctx.dialog.decisions[uid]
            control.setCurrentIndex(control.findData('skip'))
            ctx.dialog.scan()
            self.assertEqual(ctx.dialog.rows[0].uid, uid)
            self.assertEqual(ctx.dialog.decisions[uid].currentData(), 'skip')
            ctx.dialog.tick()
            self.assertEqual(ctx.col.note_count(), 0)

    def test_missing_file_groups_all_affected_notes_under_one_relative_path(self):
        with host() as ctx:
            path = ctx.folder / 'original.md'
            path.write_text('``fastcm:start``\nFront: First\nBack: A\n---\nFront: Second\nBack: B\n``fastcm:end``', 'utf8')
            ctx.dialog.scan()
            ctx.dialog.apply()
            original = path.read_bytes()
            path.unlink()
            ctx.dialog.scan()
            self.assertEqual(ctx.dialog.table.item(0, 0).text(), 'original.md')
            self.assertEqual(ctx.dialog.table.item(0, 2).text(), '2 篇关联笔记')
            self.assertTrue(ctx.dialog.table.isRowHidden(1))
            ctx.dialog.changes_only.setChecked(False)
            self.assertTrue(ctx.dialog.table.isRowHidden(1))
            ctx.dialog.table.selectRow(0)
            self.assertIn('Second', ctx.dialog.md_text.toPlainText())
            self.assertFalse(ctx.dialog.apply_button.isEnabled())
            (ctx.folder / 'moved.md').write_bytes(original)
            ctx.dialog.scan()
            self.assertFalse(ctx.dialog.table.isRowHidden(1))
            self.assertEqual(len(ctx.dialog.rows), 2)
            self.assertEqual(ctx.col.note_count(), 2)

    def test_review_keeps_per_field_choices_until_content_changes(self):
        with host() as ctx:
            source = ctx.folder / 'qa.md'
            source.write_text('``fastcm:start``\nFront: First\nBack: Initial\n``fastcm:end``', 'utf8')
            ctx.dialog.scan()
            ctx.dialog.apply()
            job = ctx.dialog.rows[0]
            source.write_text(source.read_text('utf8').replace('First', 'MD edit').replace('Initial', 'MD answer'), 'utf8')
            note = ctx.col.get_note(job.record['nid'])
            note['Front'], note['Back'] = 'Anki edit', 'Anki answer'
            ctx.col.update_note(note)
            ctx.dialog.scan()
            picker = ctx.dialog.field_controls[job.uid]['Front']
            picker.setCurrentIndex(picker.findData('md'))
            ctx.dialog.scan()
            self.assertEqual(ctx.dialog.review_choices()[job.uid], {'Front': 'md', 'Back': 'skip'})
            ctx.dialog.apply_button.click()
            self.assertEqual(ctx.dialog.rows[0].conflicts, ['Back'])
            source.write_text(source.read_text('utf8').replace('MD answer', 'A newer version'), 'utf8')
            picker = ctx.dialog.field_controls[job.uid]['Back']
            picker.setCurrentIndex(picker.findData('anki'))
            ctx.dialog.scan()
            self.assertEqual(ctx.dialog.review_choices()[job.uid], {'Back': 'skip'})

    def test_direct_material_filter_and_internal_browser_location(self):
        with host() as ctx:
            path = ctx.folder / 'source.md'
            path.write_text('#### 章节标题\n\n😀 测试材料内容。 #anki\n', encoding='utf-8')
            drafting = importlib.import_module(ctx.package + '.drafting_ui')
            material_dialog = drafting.MaterialsDialog(ctx.dialog)
            self.assertEqual(len(material_dialog.materials), 1)
            with patch.object(drafting.DraftReview, 'exec', accept_review):
                material_dialog.generate()
            self.assertEqual(ctx.col.note_count(), 0)
            self.assertIn('fastcm:source', path.read_text(encoding='utf-8'))
            ctx.dialog.scan()
            self.assertFalse(ctx.dialog.table.isRowHidden(0))
            ctx.dialog.apply()
            self.assertEqual(ctx.col.note_count(), 1)
            self.assertTrue(ctx.dialog.table.isRowHidden(0))
            combo = ctx.dialog.decisions[ctx.dialog.rows[0].uid]
            combo.setCurrentIndex(combo.findData('skip'))
            ctx.dialog.changes_only.setChecked(False)
            ctx.dialog.changes_only.setChecked(True)
            self.assertEqual(combo.currentData(), 'skip')
            ctx.dialog.scan()
            self.assertEqual(ctx.dialog.decisions[ctx.dialog.rows[0].uid].currentData(), 'skip')
            ctx.dialog.open_source(0, 0)
            source_view = sys.modules[ctx.package + '.source_view']
            viewer = source_view._windows[-1]
            self.assertIn('😀 测试材料内容。', viewer.text.textCursor().selectedText())
            viewer.open_material()
            self.assertIn('#anki', viewer.text.textCursor().selectedText())
            self.assertIn('章节标题', viewer.context.text())
            browser = QtWidgets.QMainWindow(ctx.window)
            browser.form = types.SimpleNamespace(menubar=browser.menuBar())
            nid = ctx.dialog.rows[0].current['nid']
            browser.selectedNotes = lambda: [nid]
            ctx.aqt.gui_hooks.browser_menus_did_init[0](browser)
            action = browser.menuBar().actions()[0].menu().actions()[0]
            self.assertEqual(action.text(), '定位 MD 来源')
            action.trigger()
            self.assertGreaterEqual(len(source_view._windows), 2)
            material_dialog.close()

    def test_ai_settings_background_multi_draft_and_fill_defaults(self):
        with host() as ctx:
            path = ctx.folder / 'source.md'
            path.write_text('Source material #anki\n', encoding='utf-8')
            ai_ui = importlib.import_module(ctx.package + '.ai_ui')
            drafting = importlib.import_module(ctx.package + '.drafting_ui')
            client = importlib.import_module(ctx.package + '.ai_client')
            vault = FakeVault()
            with patch.object(ai_ui, 'Vault', return_value=vault), patch.object(drafting, 'Vault', return_value=vault):
                settings = ai_ui.AISettingsDialog(ctx.dialog, ctx.dialog.store)
                settings.name.setText('模拟 AI')
                settings.address.setText('http://localhost/v1')
                settings.model.setText('test-model')
                settings.mode.setCurrentIndex(settings.mode.findData('chat'))
                settings.key.setText('dummy-private-test-key')
                settings.save()
                self.assertEqual(len(ctx.dialog.store.data['ai_profiles']), 1)
                self.assertNotIn('dummy-private-test-key', ctx.dialog.store.path.read_text(encoding='utf-8'))
                material_dialog = drafting.MaterialsDialog(ctx.dialog)
                material_dialog.mode.setCurrentIndex(1)
                material_dialog.count.setText('2')
                def generated(request, profile, key, material, fields, count, existing):
                    return [{'Front': 'AI question ' + str(index), 'Back': ''} for index in range(count)]
                with patch.object(client.Request, 'run', generated), patch.object(drafting.DraftReview, 'exec', accept_review):
                    material_dialog.generate()
                    worker = material_dialog.work
                    worker.thread.join(timeout=2)
                    self.assertFalse(worker.thread.is_alive())
                    worker.poll()
                ctx.dialog.scan()
                ctx.dialog.apply()
                self.assertEqual(ctx.col.note_count(), 2)
                job = ctx.dialog.rows[0]
                note_id = job.current['nid']
                original_question = ctx.col.get_note(note_id)['Front']
                fill_dialog = drafting.MaterialsDialog(ctx.dialog, job)
                def filled(request, *args):
                    return [{'Front': 'A replacement requiring consent', 'Back': 'Completed answer'}]
                with patch.object(client.Request, 'run', filled), patch.object(drafting.DraftReview, 'exec', accept_review):
                    fill_dialog.generate()
                    worker = fill_dialog.work
                    worker.thread.join(timeout=2)
                    worker.poll()
                ctx.dialog.scan()
                ctx.dialog.apply()
                note = ctx.col.get_note(note_id)
                self.assertEqual(note['Front'], original_question)
                self.assertIn('Completed answer', note['Back'])
                self.assertEqual(ctx.col.note_count(), 2)
                settings.close()
                material_dialog.close()
                fill_dialog.close()

    def test_finished_worker_releases_inputs_callbacks_and_qobject(self):
        with host() as ctx:
            module = importlib.import_module(ctx.package + '.ai_ui')
            received = []
            worker = module.AIWork(ctx.dialog, [({}, 'test-key', 'material', ['Front'], 1, None)], received.append, received.append)
            with patch.object(module.Request, 'run', return_value=[{'Front': 'Done'}]):
                worker.start()
                worker.thread.join(timeout=2)
            self.assertFalse(worker.thread.is_alive())
            worker.poll()
            self.assertEqual(received, [[[{'Front': 'Done'}]]])
            self.assertEqual(worker.tasks, [])
            self.assertIsNone(worker.done)
            self.assertIsNone(worker.failed)
            QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
            self.assertNotIn(worker, ctx.dialog.children())

    def test_cancellation_does_not_show_or_commit_partial_result(self):
        with host() as ctx:
            path = ctx.folder / 'source.md'
            original = 'Marked material #anki\n'
            path.write_text(original, encoding='utf-8')
            drafting = importlib.import_module(ctx.package + '.drafting_ui')
            client = importlib.import_module(ctx.package + '.ai_client')
            ctx.dialog.store.data['ai_profiles'] = [{'id': 'mock', 'name': 'AI', 'base_url': 'http://localhost/v1',
                                                     'model': 'test', 'mode': 'chat', 'parameters': {}}]
            release = threading.Event()
            started = threading.Event()
            def slow(request, *args):
                started.set()
                release.wait(2)
                return [{'Front': 'Late answer', 'Back': ''}]
            with patch.object(drafting, 'Vault', return_value=FakeVault()), patch.object(client.Request, 'run', slow):
                dialog = drafting.MaterialsDialog(ctx.dialog)
                dialog.mode.setCurrentIndex(1)
                dialog.generate()
                self.assertTrue(started.wait(1))
                worker = dialog.work
                dialog.cancel_work()
                release.set()
                worker.thread.join(timeout=2)
                self.assertEqual(worker.tasks, [])
                self.assertTrue(worker.queue.empty())
                self.assertIsNone(worker.done)
                with patch.object(dialog, 'review', side_effect=AssertionError('Cancelled result published')):
                    worker.poll()
                self.assertEqual(path.read_text(encoding='utf-8'), original)
                self.assertEqual(ctx.col.note_count(), 0)
                dialog.close()


if __name__ == '__main__':
    unittest.main()
