import unittest
from unittest.mock import patch
import test_sync as fixture
from mdsync.ai_client import Request, AIError


class LifecycleTests(unittest.TestCase):
    def test_unclaimed_cache_only_tracks_current_scan(self):
        case = fixture.SyncTests()
        case.setUp()
        try:
            for index in range(25):
                case.path.write_text('``fastcm:start``\nFront: Q' + str(index) + '\nBack: A\n``fastcm:end``', encoding='utf-8')
                job = case.scan()[0]
                self.assertEqual(len(case.engine.unclaimed_ids), 1)
                self.assertEqual(case.scan()[0].uid, job.uid)
            case.sync()
            case.scan()
            self.assertEqual(case.engine.unclaimed_ids, {})
        finally:
            case.tearDown()

    def test_unmanaged_prose_is_not_retained(self):
        case = fixture.SyncTests()
        case.setUp()
        try:
            (case.folder / 'long-article.md').write_text('prose ' * 100000, encoding='utf-8')
            case.scan()
            self.assertEqual(set(case.engine.documents), {case.path})
        finally:
            case.tearDown()

    def test_stream_boundaries_and_no_newline_limit(self):
        class Response:
            def iter_content(self, chunk_size):
                yield b'data: one\r'
                yield b'\ndata: two'
                yield b'\nlast'
        self.assertEqual(list(Request().stream_lines(Response())), [b'data: one', b'data: two', b'last'])
        class Large:
            def iter_content(self, chunk_size):
                for _ in range(4097):
                    yield b'x' * 4096
        with self.assertRaises(AIError):
            list(Request().stream_lines(Large()))

    def test_cancel_during_stream(self):
        request = Request()
        class Response:
            def iter_content(self, chunk_size):
                request.cancel()
                yield b'late'
        with self.assertRaises(AIError):
            list(request.stream_lines(Response()))
