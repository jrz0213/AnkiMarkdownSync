"""Companion protocol, sidecar boundaries and source lookup after file changes."""
import json
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from urllib.parse import parse_qs, urlsplit

import test_sync
from mdsync.locations import locate
from mdsync.navigation import open_target, poll_browser_request, sidecar_boundary
from mdsync.parser import read_boundary, parse
from mdsync.storage import Store


class NavigationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault = self.root / '文 库'
        self.folder = self.vault / 'Chapter'
        self.folder.mkdir(parents=True)
        self.obs = self.vault / '.obsidian'
        self.obs.mkdir()
        self.path = self.folder / '笔记 #1.md'

    def mark(self, paragraph):
        Path(str(self.path) + '.fastcm-read.json').write_text(json.dumps({'paragraph': paragraph}), encoding='utf-8')

    def test_relocate_paragraph_and_exclude_fenced_text(self):
        self.mark('line one\nline two')
        text = 'long introduction\n\n~~~md\nline one\nline two\n~~~\n\nline one\nline two\n\nlater'
        self.assertEqual(read_boundary(text, path=self.path), text.index('\n\nlater'))
        for changed in [text.replace('\n\nline one\nline two', '\n\nchanged'), text + '\nline one\nline two']:
            with self.assertRaisesRegex(ValueError, '重新标记'):
                sidecar_boundary(self.path, changed)
        with self.assertRaisesRegex(ValueError, '重复'):
            read_boundary(text + '\n<!-- fastcm:read-until -->', path=self.path)

    def test_nearby_generated_entries_included_before_unread_text(self):
        anchor = 'last read'
        self.mark(anchor)
        note = json.dumps({'uuid': str(uuid4()), 'source_uuid': str(uuid4()), 'fields':['Front','Back']})
        generated = '\n\n<!-- fastcm:start -->\n#### QA\nFront: Q\nBack: A\n<!-- fastcm:note ' + note + ' -->\n<!-- fastcm:end -->\n'
        unread = '\nunread\n\n<!-- fastcm:start -->\nFront: Unread\nBack: No\n<!-- fastcm:end -->\n'
        text = anchor + generated + unread
        self.assertEqual(read_boundary(text, path=self.path), len(anchor + generated))
        self.assertEqual([n.fields['Front'] for n in parse(text,['Front','Back'],{},path=self.path)], ['Q'])

    def test_quoted_callout_location_and_boundary(self):
        self.mark('last read')
        note, source = str(uuid4()), str(uuid4())
        meta = json.dumps({'uuid': note, 'source_uuid': source, 'fields': ['Q', 'Notes', 'A'],
                           'callout_title': 'Q', 'callout_body': 'A'})
        card = '> [!md2anki：中文 类别]- Question\n> Answer\n> <!-- fastcm:note ' + meta + ' -->\n'
        region = '<!-- fastcm:start -->\n' + card + '<!-- fastcm:end -->\n'
        body = 'last read\n\n' + region
        self.path.write_text(body + 'unread', encoding='utf8')
        loc, = locate(self.folder, note)
        self.assertEqual((loc.field, loc.source_uuid, loc.text[loc.start:loc.end]), ('A', source, card))
        self.assertEqual(read_boundary(body + 'unread', path=self.path), len(body))
        self.mark('> Answer')
        with self.assertRaises(ValueError):
            sidecar_boundary(self.path, card)

    def test_chapter_location_survives_move_and_reorder(self):
        chapter, note = str(uuid4()), str(uuid4())
        body = ('### One\n<!-- fastcm:chapter {"uuid":"' + chapter + '"} -->\n\nText\n'
                '<!-- fastcm:start -->\n#### QA\nQuestion: What?\nAnswer: Test.\n'
                '<!-- fastcm:note ' + json.dumps({'uuid':note,'source_uuid':chapter, 'fields':['Question','Answer']}) +
                ' -->\n<!-- fastcm:end -->\n')
        self.path.write_text(body, encoding='utf-8')
        moved = self.folder / 'moved.md'
        self.path.rename(moved)
        moved.write_text('### Moved before One\n\nSomething\n\n' + body, encoding='utf-8')
        loc, = locate(self.folder,note)
        self.assertEqual((loc.path, loc.uid, loc.field), (moved,note,'Answer'))
        original, = locate(self.folder,loc.source_uuid,source=True)
        self.assertEqual(original.text[original.start:original.end].strip(),'### One')

    def test_open_companion_and_fallback(self):
        from PyQt6.QtCore import QUrl
        desktop = Mock()
        desktop.openUrl.return_value = True
        qt = types.SimpleNamespace(QDesktopServices=desktop, QUrl=QUrl)
        self.path.touch()
        with patch.dict(sys.modules, {'aqt.qt':qt}):
            self.assertTrue(open_target(self.path,3,'More','abc','回答'))
            self.assertEqual(desktop.openUrl.call_args.args[0].toLocalFile().replace('\\','/'), self.path.as_posix())
            (self.obs / 'community-plugins.json').write_text('["fastcm-reader"]', encoding='utf-8')
            self.assertTrue(open_target(self.path,3,'More','abc','回答'))
            url = urlsplit(bytes(desktop.openUrl.call_args.args[0].toEncoded()).decode())
            self.assertEqual(url.netloc, 'fastcm-jump')
            self.assertEqual(parse_qs(url.query)['file'], ['Chapter/笔记 #1.md'])
            self.assertEqual(parse_qs(url.query)['field'], ['回答'])

    def test_reverse_jump_respects_profile_folder_and_freshness(self):
        uid = str(uuid4())
        profile = self.root / 'profile'
        store = Store(profile)
        store.data['settings']['folder'] = str(self.folder)
        store.save()
        self.path.touch()
        companion = self.obs / 'plugins' / 'fastcm-reader'
        companion.mkdir(parents=True)
        request = companion / 'open-note.json'
        req = {'uuid':uid,'file':self.path.relative_to(self.vault).as_posix(),'time':time.time()*1000}
        col, browser = Mock(), Mock()
        col.find_notes.return_value = [123]
        mw = types.SimpleNamespace(col=col,pm=types.SimpleNamespace(profileFolder=lambda:str(profile)))
        fake = types.SimpleNamespace(mw=mw,dialogs=types.SimpleNamespace(open=lambda *_: browser))
        with patch.dict(sys.modules,{'aqt':fake}):
            for overrides in [{'file':'../sibling.md'},{'time':0},{}]:
                request.write_text(json.dumps({**req,**overrides}),encoding='utf-8')
                poll_browser_request()
                if overrides:
                    browser.search_for.assert_not_called()
            browser.search_for.assert_called_once_with('nid:123')
            self.assertFalse(request.exists())
            store.path.write_text('broken',encoding='utf-8')
            poll_browser_request()

