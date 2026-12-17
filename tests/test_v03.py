"""v0.3 material, location, AI protocol and credential regressions."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import test_sync as fixture
from mdsync.materials import (scan_materials, scan_folder, direct_drafts, commit_drafts, commit_fills, Draft)
from mdsync.locations import locate
from mdsync.profiles import save_profile
from mdsync.ai_client import (Request, AIError, Cancelled, request_spec, validate_notes, validate_profile,
                              fastcard_settings, import_connection, save_connection)
from mdsync.credentials import Vault


class MaterialTests(unittest.TestCase):
    setUp = fixture.SyncTests.setUp
    tearDown = fixture.SyncTests.tearDown
    scan = fixture.SyncTests.scan
    sync = fixture.SyncTests.sync
    live = fixture.SyncTests.live

    def setup_source(self, text='First line\nSecond line #anki\n'):
        self.path.write_text('#### Chapter 5\n\n' + text, encoding='utf-8')
        save_profile(self.store.data.setdefault('profiles', {}), 'Basic config',
                     {'note_type': 'Basic', 'mid': self.model['id'], 'deck': 'Test', 'tags': 'source'})
        self.material = scan_materials(self.path)[0]
        self.drafts = direct_drafts([self.material], ['Front', 'Back'], 'Front')

    def commit(self):
        return commit_drafts(self.drafts, 'Basic config', self.model, self.store)

    def test_marked_paragraph_boundaries_and_exclusions(self):
        self.path.write_text('''# Heading #anki

Paragraph one
continues here #anki

`inline #anki`

```md
Code #anki
```

    Indented #anki

> Quoted #anki

- List #anki

<!--
Comment #anki
-->

``fastcm:start``
Front: Question #anki
Back: Answer
``fastcm:end``

<!-- fastcm:read-until -->

Unread #anki
''', encoding='utf-8')
        items = scan_materials(self.path)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].text, 'Paragraph one\ncontinues here')

    def test_multi_drafts_and_empty_fields_sync_to_anki(self):
        self.setup_source()
        self.drafts.append(Draft(self.material, {'Front': 'Second question', 'Back': ''}))
        self.commit()
        self.sync()
        self.assertEqual(self.col.note_count(), 2)
        self.assertEqual(len(scan_materials(self.path)[0].generated), 2)
        self.assertEqual(self.commit(), 0)
        self.sync()
        self.assertEqual(self.col.note_count(), 2)
        self.assertEqual(scan_materials(self.path)[0].uid, self.material.uid)

    def test_body_edit_after_generation_is_preserved(self):
        self.setup_source()
        self.path.write_text('Unrelated new paragraph\n\n' + self.path.read_text(encoding='utf-8'), encoding='utf-8')
        self.commit()
        self.assertIn('Unrelated new paragraph', self.path.read_text(encoding='utf-8'))

    def test_changed_target_and_progress_require_new_preview(self):
        self.setup_source()
        original = self.path.read_text(encoding='utf-8')
        self.path.write_text(original.replace('Second line', 'Changed target'), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '材料'):
            self.commit()
        self.path.write_text('``fastcm:read-until``\n' + original, encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '阅读范围'):
            self.commit()
        self.assertNotIn('fastcm:note', self.path.read_text(encoding='utf-8'))

    def test_failed_write_retry_is_idempotent(self):
        self.setup_source()
        with patch.object(self.store, 'write_markdown', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.commit()
        self.assertNotIn('fastcm:note', self.path.read_text(encoding='utf-8'))
        self.commit()
        self.assertEqual(self.commit(), 0)

    def test_multi_file_partial_commit_retry_only_writes_remaining_file(self):
        self.setup_source()
        second = self.folder / 'second.md'
        second.write_text('Another material #anki\n', encoding='utf-8')
        second_material = scan_materials(second)[0]
        self.drafts.extend(direct_drafts([second_material], ['Front', 'Back'], 'Front'))
        original_writer = self.store.write_markdown
        count = [0]
        def fail_second(*args):
            count[0] += 1
            if count[0] == 2:
                raise OSError('busy')
            original_writer(*args)
        with patch.object(self.store, 'write_markdown', side_effect=fail_second):
            with self.assertRaises(OSError):
                self.commit()
        self.assertEqual(self.commit(), 1)
        self.sync()
        self.assertEqual(self.col.note_count(), 2)

    def test_location_moved_file_and_original_source(self):
        self.setup_source('Emoji 😀 source #anki\n')
        self.commit()
        self.sync()
        uid = self.drafts[0].uid
        self.assertEqual(locate(self.folder, uid)[0].source_uuid, self.material.uid)
        moved = self.folder / 'Moved.md'
        self.path.rename(moved)
        result = locate(self.folder, uid)
        self.assertEqual(result[0].path, moved)
        self.assertIn('Front', result[0].text[result[0].start:result[0].end])
        source = locate(self.folder, self.material.uid, source=True)
        self.assertEqual(source[0].path, moved)
        self.assertIn('Emoji 😀', source[0].text[source[0].start:source[0].end])
        self.assertEqual(source[0].heading, 'Chapter 5')
        self.assertEqual(locate(self.folder, 'missing'), [])

    def test_duplicates_remain_visible_for_location(self):
        self.setup_source()
        self.commit()
        copied = self.folder / 'copy.md'
        copied.write_bytes(self.path.read_bytes())
        self.assertEqual(len(locate(self.folder, self.drafts[0].uid)), 2)
        self.assertEqual(len(locate(self.folder, self.material.uid, source=True)), 2)

    def test_existing_fill_preserves_identity_and_rejects_concurrent_qa_edit(self):
        self.setup_source()
        self.commit()
        self.sync()
        job = self.scan()[0]
        draft = Draft(self.material, {'Front': job.entry.fields['Front'], 'Back': 'Completed answer'},
                      note_uid=job.uid, original_fields=dict(job.entry.fields))
        commit_fills([draft], self.engine)
        self.sync()
        self.assertEqual(self.col.note_count(), 1)
        self.assertIn('Completed answer', self.live()[1]['Back'])
        self.assertEqual(commit_fills([draft], self.engine), 0)
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('Completed answer', 'Changed after review'), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'QA'):
            commit_fills([draft], self.engine)

    def test_location_finds_qa_after_reordering(self):
        self.setup_source()
        self.drafts.append(Draft(self.material, {'Front': 'Other question', 'Back': 'Other answer'}))
        self.commit()
        self.sync()
        matches = locate(self.folder, self.drafts[1].uid)
        self.assertEqual(len(matches), 1)
        self.assertIn('Other question', matches[0].text[matches[0].start:matches[0].end])

    def test_new_identical_paragraph_before_processed_material_gets_new_identity(self):
        self.setup_source('Repeated material #anki\n')
        self.commit()
        self.path.write_text('Repeated material #anki\n\n' + self.path.read_text(encoding='utf-8'), encoding='utf-8')
        sources = scan_materials(self.path)
        self.assertEqual(len(sources), 2)
        self.assertNotEqual(sources[0].uid, sources[1].uid)
        self.assertEqual(sources[1].uid, self.material.uid)

    def test_anki_required_field_validation_allows_other_empty_fields(self):
        self.adapter.validate_fields(self.model, {'Front': '<p>Question</p>', 'Back': ''})
        with self.assertRaisesRegex(ValueError, '首字段'):
            self.adapter.validate_fields(self.model, {'Front': '', 'Back': '<p>Answer</p>'})

    def test_material_and_qa_in_separate_files_still_link_and_do_not_regenerate(self):
        self.setup_source()
        self.commit()
        source_text = self.path.read_text(encoding='utf-8')
        position = source_text.index('``fastcm:start')
        qa_file = self.folder / 'qa.md'
        qa_file.write_text(source_text[position:], encoding='utf-8')
        self.path.write_text(source_text[:position], encoding='utf-8')
        materials, _ = scan_folder(self.folder)
        self.assertEqual(materials[0].generated, [self.drafts[0].uid])
        self.assertEqual(commit_drafts(self.drafts, 'Basic config', self.model, self.store, root=self.folder), 0)
        self.sync()
        self.assertEqual(self.col.note_count(), 1)

    def test_fill_rejects_changed_original_material_in_another_file(self):
        self.setup_source()
        self.commit()
        source_text = self.path.read_text(encoding='utf-8')
        position = source_text.index('``fastcm:start')
        qa_file = self.folder / 'qa.md'
        qa_file.write_text(source_text[position:], encoding='utf-8')
        self.path.write_text(source_text[:position], encoding='utf-8')
        self.sync()
        job = self.scan()[0]
        original_source = scan_folder(self.folder)[0][0]
        draft = Draft(original_source, {**job.entry.fields, 'Back': 'Fill'}, note_uid=job.uid,
                      original_fields=dict(job.entry.fields))
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('First line', 'Changed source'), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '原始标记材料'):
            commit_fills([draft], self.engine)


def profile(mode='chat', address='http://localhost/v1'):
    return {'id': 'test', 'name': 'Test AI', 'mode': mode, 'base_url': address, 'model': 'test-model', 'parameters': {}}


class FakeVault:
    def __init__(self):
        self.keys = {}

    def read(self, item):
        return self.keys.get(item['id'], '')

    def write(self, item, value):
        self.keys[item['id']] = value


class AIConfigTests(unittest.TestCase):
    def test_all_protocol_request_shapes(self):
        for mode in ('chat', 'responses', 'messages', 'interactions'):
            with self.subTest(mode=mode):
                address, headers, body = request_spec(profile(mode), 'dummy-test-key', 'material', ['Front', 'Back'], 2)
                self.assertIn(mode if mode != 'chat' else 'chat/completions', address)
                self.assertEqual(body['model'], 'test-model')
                self.assertNotIn('dummy-test-key', json.dumps(body))
                self.assertTrue(any('dummy-test-key' in value for value in headers.values()))

    def test_rejects_unknown_fields_counts_and_partial_json(self):
        for result in ('{"notes":[{"Wrong":"x"}]}', '{"notes":[]}', '{"notes":['):
            with self.assertRaises(AIError):
                validate_notes(result, ['Front', 'Back'], 1)
        result = validate_notes('{"notes":[{"Front":"Q","Back":""}]}', ['Front', 'Back'], 1)
        self.assertEqual(result[0]['Back'], '')

    def test_credentials_and_auth_cannot_be_saved_in_parameters(self):
        for parameters in ({'api_key': 'secret'}, {'extra': {'headers': {'Authorization': 'secret'}}}):
            item = profile()
            item['parameters'] = parameters
            with self.assertRaises(AIError):
                validate_profile(item)

    def test_fastcard_import_is_independent_and_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = fixture.Store(Path(temporary))
            vault = FakeVault()
            data = {'profiles': [profile()], 'keys': {'test': 'dummy-test-key'}}
            original = copy.deepcopy(data)
            module = types.SimpleNamespace(read_settings=lambda include_keys: data)
            with patch.dict(sys.modules, {'962326418.service.ai_support.store': module}):
                loaded = fastcard_settings()
                imported = import_connection(store, vault, loaded, 'test')
            self.assertNotEqual(imported['id'], 'test')
            self.assertEqual(vault.read(imported), 'dummy-test-key')
            self.assertEqual(data, original)
            self.assertNotIn('dummy-test-key', store.path.read_text(encoding='utf-8'))
            with patch.dict(sys.modules, {'962326418.service.ai_support.store': None}):
                with self.assertRaises(AIError):
                    fastcard_settings()

    def test_failed_configuration_write_rolls_back_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = fixture.Store(Path(temporary))
            vault = FakeVault()
            with patch.object(store, 'save', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    save_connection(store, vault, profile(), 'dummy-test-key')
            self.assertEqual(vault.read(profile()), '')
            self.assertFalse(store.data.get('ai_profiles'))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows credential integration')
    def test_os_vault_round_trip_and_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            vault = Vault(Path(temporary))
            item = profile()
            try:
                vault.write(item, 'test-only-random-key')
                self.assertEqual(vault.read(item), 'test-only-random-key')
            finally:
                vault.write(item, '')
            self.assertEqual(vault.read(item), '')


class HTTPHandler(BaseHTTPRequestHandler):
    responses = []
    requests = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.__class__.requests.append((self.path, dict(self.headers), body))
        status, payload, content_type = self.__class__.responses.pop(0)
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class AIHTTPTests(unittest.TestCase):
    def setUp(self):
        HTTPHandler.requests, HTTPHandler.responses = [], []
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), HTTPHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.address = 'http://127.0.0.1:' + str(self.server.server_port) + '/v1'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def result(self, mode):
        text = json.dumps({'notes': [{'Front': 'Question', 'Back': ''}]})
        if mode == 'chat':
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': text}}]}
        if mode == 'responses':
            return {'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': text}]}]}
        if mode == 'messages':
            return {'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': text}]}
        return {'status': 'completed', 'outputs': [{'type': 'text', 'text': text}]}

    def test_four_protocols_through_local_http_service(self):
        for mode in ('chat', 'responses', 'messages', 'interactions'):
            with self.subTest(mode=mode):
                HTTPHandler.responses.append((200, json.dumps(self.result(mode)).encode(), 'application/json'))
                self.assertEqual(Request().run(profile(mode, self.address), 'dummy-test-key', 'source', ['Front', 'Back'])[0]['Front'], 'Question')

    def test_transient_retry_and_cancel(self):
        HTTPHandler.responses = [(503, b'{}', 'application/json'),
                                 (200, json.dumps(self.result('chat')).encode(), 'application/json')]
        Request().run(profile(address=self.address), '', 'source', ['Front', 'Back'])
        self.assertEqual(len(HTTPHandler.requests), 2)
        request = Request()
        request.cancel()
        with self.assertRaises(Cancelled):
            request.run(profile(address=self.address), '', 'source', ['Front', 'Back'])

    def test_streaming_completion_and_truncation(self):
        text = json.dumps({'notes': [{'Front': 'Q', 'Back': 'A'}]})
        events = [{'choices': [{'delta': {'content': text}, 'finish_reason': None}]},
                  {'choices': [{'delta': {}, 'finish_reason': 'stop'}]}]
        payload = ''.join('data: ' + json.dumps(event) + '\n\n' for event in events).encode()
        HTTPHandler.responses = [(200, payload, 'text/event-stream')]
        self.assertEqual(Request().run(profile(address=self.address), '', 'source', ['Front', 'Back'])[0]['Front'], 'Q')
        HTTPHandler.responses = [(200, ('data: ' + json.dumps(events[0]) + '\n\n').encode(), 'text/event-stream')]
        with self.assertRaisesRegex(AIError, '中断'):
            Request().run(profile(address=self.address), '', 'source', ['Front', 'Back'])

    def test_idle_timeout_is_600_seconds(self):
        import requests
        with patch('mdsync.ai_client.requests.post', side_effect=requests.Timeout('sensitive-url-dummy-test-key')) as send:
            with self.assertRaises(AIError) as raised:
                Request().run(profile(address=self.address), '', 'source', ['Front', 'Back'])
        self.assertEqual(send.call_args.kwargs['timeout'], (10, 600))
        self.assertNotIn('sensitive-url', str(raised.exception))

    def test_other_streaming_protocols(self):
        text = json.dumps({'notes': [{'Front': 'Q', 'Back': 'A'}]})
        scenarios = {
            'responses': [{'type': 'response.output_text.delta', 'delta': text},
                          {'type': 'response.completed', 'response': {'status': 'completed'}}],
            'messages': [{'type': 'content_block_start', 'content_block': {'type': 'text', 'text': text}},
                         {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}}, {'type': 'message_stop'}],
            'interactions': [{'event_type': 'content.delta', 'delta': {'type': 'text', 'text': text}},
                             {'event_type': 'interaction.completed', 'interaction': {'status': 'completed'}}],
        }
        for mode, events in scenarios.items():
            with self.subTest(mode=mode):
                payload = ''.join('data: ' + json.dumps(event) + '\n\n' for event in events).encode()
                HTTPHandler.responses = [(200, payload, 'text/event-stream')]
                self.assertEqual(Request().run(profile(mode, self.address), '', 'source', ['Front', 'Back'])[0]['Back'], 'A')


if __name__ == '__main__':
    unittest.main()
