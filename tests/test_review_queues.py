import importlib
import json
import unittest
from unittest.mock import patch
from test_ui_v03 import host, accept_review, QtCore, QtWidgets

QA = "~~fastcm:start~~\nFront: One\nBack: Initial\n~~fastcm:end~~\n".replace("~~", chr(96)*2)
Check = QtCore.Qt.CheckState


class ReviewTests(unittest.TestCase):
    def test_import_skips_identical_neighbor_and_preserves_choice(self):
        with host() as ctx:
            path = ctx.folder / 'test.md'
            path.write_text(QA + '\n' + QA, 'utf8')
            d = ctx.dialog
            d.open_imports()
            d.check_visible(False)
            self.assertFalse(d.apply_button.isEnabled())
            d.table.item(0, 0).setCheckState(Check.Checked)
            self.assertIn('暂不导入 1', d.overview.text())
            d.scan()
            d.apply_button.click()
            self.assertEqual(ctx.col.note_count(), 1)
            self.assertEqual(path.read_text('utf8').count('fastcm:note'), 1)
            self.assertFalse(d.apply_button.isEnabled())
            self.assertIn('待导入 1', d.overview.text())

    def test_import_only_does_not_touch_hidden_changes(self):
        with host() as ctx:
            d = ctx.dialog
            path = ctx.folder / 'one.md'
            path.write_text(QA, 'utf8')
            d.scan()
            d.apply()
            note = ctx.col.get_note(d.rows[0].record['nid'])
            note['Back'] = 'Remote'
            ctx.col.update_note(note)
            (ctx.folder / 'two.md').write_text(QA.replace('One', 'Two'), 'utf8')
            d.open_imports()
            d.apply_button.click()
            self.assertEqual(ctx.col.note_count(), 2)
            self.assertNotIn('Remote', path.read_text('utf8'))
            d.queue.setCurrentIndex(2)
            d.apply_button.click()
            self.assertIn('Remote', path.read_text('utf8'))

    def test_cloud_three_way_review(self):
        with host() as ctx:
            d = ctx.dialog
            path = ctx.folder / 'one.md'
            path.write_text(QA, 'utf8')
            d.scan()
            d.apply()
            note = ctx.col.get_note(d.rows[0].record['nid'])
            path.write_text(path.read_text('utf8').replace('Initial','Local'), 'utf8')
            d.scan()
            d.cloud_state(True)
            self.assertFalse(d.apply_button.isEnabled())
            note['Back'] = 'Remote'
            ctx.col.update_note(note)
            d.apply()
            d.cloud_state(False)
            d.queue.setCurrentIndex(3)
            d.table.selectRow(0)
            self.assertIn('Initial', d.base_text.toPlainText())
            self.assertIn('Remote', d.anki_text.toPlainText())
            self.assertIn('Local', d.md_text.toPlainText())
            d.check_visible(True)
            self.assertFalse(d.apply_button.isEnabled())
            picker = d.field_controls[d.rows[0].uid]['Back']
            picker.setCurrentIndex(picker.findData('anki'))
            d.apply_button.click()
            self.assertIn('Remote', path.read_text('utf8'))
            self.assertEqual(d.rows[0].status, '已同步')

    def test_codex_checked_only_and_stale_chapter(self):
        with host() as ctx:
            ui = importlib.import_module(ctx.package + '.chapters_ui')
            path = ctx.folder / 'book.md'
            path.write_text('### A\nFirst\n### B\nSecret', 'utf8')
            window = ui.ChaptersDialog(ctx.dialog)
            self.assertIn('First', window.preview.toPlainText())
            window.rows[1][1].setChecked(False)
            window.copy_task.click()
            clip = QtWidgets.QApplication.clipboard()
            self.assertNotIn('Secret', clip.text())
            batch = json.loads(clip.text().partition('\n')[2])
            key = batch[0]['id']
            clip.setText(json.dumps({key:[{'Front':'Missing'}]}))
            window.paste_task.click()
            self.assertIn('全部字段',window.status.text())
            clip.setText(json.dumps({key:[{'Front':'Question','Back':'Answer'}]}))
            def review(dialog):
                dialog.select_all(False)
                self.assertFalse(dialog.save_button.isEnabled())
                dialog.select_all(True)
                return accept_review(dialog)
            with patch.object(ui.DraftReview, 'exec', review):
                window.paste_task.click()
            self.assertIn('Question',path.read_text('utf8'))
            self.assertEqual(ctx.col.note_count(), 0)
            window.select_pending(True)
            path.write_text(path.read_text('utf8').replace('Secret','Edited'), 'utf8')
            window.copy_task.click()
            self.assertFalse(window.scan_valid)
            self.assertIn('章节已变化', window.status.text())
            window.close()

    def test_codex_cli_synthetic_response(self):
        with host() as ctx:
            ui = importlib.import_module(ctx.package + '.chapters_ui')
            client = importlib.import_module(ctx.package + '.codex_client')
            path = ctx.folder / 'book.md'
            path.write_text('### A\nMaterial', 'utf8')
            window = ui.ChaptersDialog(ctx.dialog)
            def fake(work):
                task = json.loads(work.prompt.partition('\n')[2])[0]
                return json.dumps({task['id']:[{'Front':'Q','Back':'Generated'}]})
            with patch.object(client.CodexWork, 'execute', fake), patch.object(ui.DraftReview, 'exec', accept_review):
                window.run_codex.click()
                work = window.work
                work.thread.join(2)
                work.poll()
            self.assertIn('Generated', path.read_text('utf8'))
            window.close()

    def test_cli_process_with_local_standin(self):
        import subprocess
        import sys
        with host() as ctx:
            client = importlib.import_module(ctx.package + '.codex_client')
            popen = subprocess.Popen
            def substitute(args, **kwargs):
                self.assertIn('read-only', args)
                self.assertNotIn('正文', str(args))
                out = args[args.index('--output-last-message')+1]
                code = "import sys,time,pathlib; time.sleep(.35); pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())"
                return popen([sys.executable, '-c', code, out], **kwargs)
            with patch.object(client.shutil, 'which', return_value=sys.executable), patch.object(client.subprocess, 'Popen', substitute):
                worker = client.CodexWork(ctx.dialog, '正文', None, None)
                self.assertEqual(worker.execute(), '正文')
