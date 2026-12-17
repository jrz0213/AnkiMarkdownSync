"""Real Qt widgets and a real Anki collection with an isolated main-window host."""
import importlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6 import QtCore, QtGui, QtWidgets
from anki.collection import Collection


class UITests(unittest.TestCase):
    def test_menu_scan_review_sync_and_automatic_change_detection(self):
        from test_sync import ROOT
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            col = Collection(str(root / 'collection.anki2'))
            window = QtWidgets.QMainWindow()
            window.col = col
            window.pm = types.SimpleNamespace(profileFolder=lambda: str(root / 'profile'))
            window.form = types.SimpleNamespace(menuTools=window.menuBar().addMenu('工具'))
            window.reset = lambda: None
            aqt = types.ModuleType('aqt')
            aqt.mw = window
            aqt.gui_hooks = types.SimpleNamespace(profile_will_close=[])
            qt = types.ModuleType('aqt.qt')
            for source in (QtCore, QtGui, QtWidgets):
                for name in dir(source):
                    if not name.startswith('_'):
                        setattr(qt, name, getattr(source, name))
            with patch.dict(sys.modules, {'aqt': aqt, 'aqt.qt': qt}):
                spec = importlib.util.spec_from_file_location('entry_test', ROOT / 'src/__init__.py',
                                                              submodule_search_locations=[str(ROOT / 'src')])
                entry = importlib.util.module_from_spec(spec)
                sys.modules['entry_test'] = entry
                spec.loader.exec_module(entry)
                self.assertEqual(window.form.menuTools.actions()[0].text(), 'Markdown ↔ Anki 同步')
                window.form.menuTools.actions()[0].trigger()
                ui = sys.modules['entry_test.ui']
                dialog = ui._dialog
                self.assertTrue(dialog.isVisible())
                folder = root / 'md'
                folder.mkdir()
                model = col.models.by_name('Basic')
                sample = ui.sample(model, 'Test', 'tag')
                sample = sample.replace('Front：', 'Front：Question').replace('Back：', 'Back：Answer')
                path = folder / 'test.md'
                path.write_text(sample, encoding='utf-8')
                dialog.folder.setText(str(folder))
                with patch.object(ui.QMessageBox, 'warning', side_effect=AssertionError('Unexpected dialog error')):
                    self.assertTrue(dialog.scan())
                    self.assertEqual(dialog.table.rowCount(), 1)
                    dialog.apply_button.click()
                    self.assertEqual(col.note_count(), 1)
                    nid = next(iter(dialog.store.data['notes'].values()))['nid']
                    note = col.get_note(nid)
                    note['Back'] = '<p>Edited in Anki</p>'
                    col.update_note(note)
                    dialog.tick()
                    self.assertNotIn('Edited in Anki', path.read_text(encoding='utf-8'))
                    self.assertEqual(dialog.rows[0].status, 'Anki → MD')
                    dialog.apply_button.click()
                    self.assertIn('Edited in Anki', path.read_text(encoding='utf-8'))
                    dialog.tick()
                    self.assertEqual(dialog.rows[0].status, '已同步')
                    def save_named(configuration):
                        configuration.name.setText('基础文档')
                        configuration.deck.setCurrentText('Named::Deck')
                        configuration.validate()
                        return configuration.result()
                    with patch.object(ui.ConfigurationDialog, 'exec', save_named):
                        dialog.edit_profile(True)
                    profile_uid = dialog.profile.currentData()
                    self.assertTrue(profile_uid)
                    profiles = dialog.store.data['profiles']
                    self.assertEqual(profiles[profile_uid]['name'], '基础文档')
                    named_path = folder / 'named.md'
                    named_path.write_text(ui.sample(model, 'Ignored', '', '基础文档')
                                           .replace('Front：', 'Front：Named Q').replace('Back：', 'Back：Named A'), encoding='utf-8')
                    self.assertTrue(dialog.scan())
                    dialog.apply()
                    self.assertEqual(col.note_count(), 2)
                    def rename(configuration):
                        configuration.name.setText('重命名配置')
                        configuration.validate()
                        return configuration.result()
                    with patch.object(ui.ConfigurationDialog, 'exec', rename):
                        dialog.edit_profile(False)
                    self.assertIn('基础文档', profiles[profile_uid]['aliases'])
                    self.assertTrue(dialog.scan())
                    def customize(configuration):
                        configuration.markers['start'].setText('qa:begin')
                        configuration.markers['end'].setText('qa:stop')
                        configuration.markers['read'].setText('read:here')
                        configuration.validate()
                        return configuration.result()
                    with patch.object(ui.ConfigurationDialog, 'exec', customize):
                        dialog.edit_behavior()
                    self.assertEqual(dialog.store.data['syntax']['read'], 'read:here')
                    # Default inline syntax still works after changing custom syntax.
                    self.assertTrue(dialog.scan())
                    def save_cloze(configuration):
                        configuration.name.setText('填空配置')
                        configuration.model.setCurrentIndex(configuration.model.findData(col.models.by_name('Cloze')['id']))
                        configuration.highlight.setChecked(True)
                        configuration.field.setCurrentText('Text')
                        configuration.mode.setCurrentIndex(configuration.mode.findData('same'))
                        configuration.validate()
                        return configuration.result()
                    with patch.object(ui.ConfigurationDialog, 'exec', save_cloze):
                        dialog.edit_profile(True)
                    cloze_path = folder / 'cloze.md'
                    cloze_model = col.models.by_name('Cloze')
                    cloze_path.write_text(ui.sample(cloze_model, 'Ignored', '', '填空配置', dialog.store.data['syntax'])
                                           .replace('Text：', 'Text：==one== and ==two=='), encoding='utf-8')
                    self.assertTrue(dialog.scan())
                    dialog.apply()
                    self.assertEqual(col.note_count(), 3)
                    cloze_job = next(job for job in dialog.rows if job.path == cloze_path)
                    cloze_note = col.get_note(cloze_job.current['nid'])
                    self.assertEqual(len(cloze_note.cards()), 1)
                    self.assertEqual(cloze_note['Text'].count('{{c1::'), 2)
                aqt.gui_hooks.profile_will_close[0]()
                app.processEvents()
                QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
                self.assertIsNone(ui._dialog)
            window.close()
            col.close()


if __name__ == '__main__':
    unittest.main()
