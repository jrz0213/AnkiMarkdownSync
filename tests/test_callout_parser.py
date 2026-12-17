"""Coverage for Obsidian callout source spans, parsing and serialization."""
import sys
import types
import unittest
from pathlib import Path

package = types.ModuleType('mdsync')
package.__path__ = [str(Path(__file__).resolve().parents[1] / 'src')]
sys.modules.setdefault('mdsync', package)
from mdsync.parser import callout_marker_rows, callout_ranges, parse, render_entry


class CalloutTests(unittest.TestCase):
    names = ['Question', 'Answer', 'Extra']

    def parse(self, text, **kwargs):
        return parse(text, self.names, {}, **kwargs)

    def test_spans_skip_examples(self):
        examples = ('````md\n> [!md2anki] code\n````\n'
                    '<!--\n> [!md2anki] hidden\n-->\n'
                    '> quoted example\n> [!md2anki] quoted\n\n')
        text = examples + '> [!md2anki]- first\r\n> answer\r\n>[!md2anki]+ second\r\n'
        entries = self.parse(text)
        self.assertEqual([(e.start, e.end) for e in entries], list(callout_ranges(text)))
        self.assertEqual(entries[0].start, len(examples))
        self.assertEqual(entries[-1].end, len(text))
        self.assertEqual([e.fields['Question'] for e in entries], ['first', 'second'])

    def test_mapping_profile_and_region(self):
        profiles = {'id': {'name': 'My Profile', 'values': {
            'deck': 'from profile', 'callout_title': 'Extra', 'callout_body': 'Answer'}}}
        source = '> [!md2anki：My Profile]- heading\n> body\n> Question：first\n> next\n'
        config = '```fastcm\ndeck=override\n```\n'
        for block in [source, '`fastcm:start`\n' + source + '`fastcm:end`\n']:
            e, = self.parse(config + block, profiles=profiles)
            self.assertEqual(e.config['deck'], 'override')
            self.assertEqual(e.fields, {'Extra': 'heading', 'Answer': 'body', 'Question': 'first\nnext'})
            written = render_entry(e, e.fields, {'uuid': e.uid, 'fields': self.names})
            self.assertIn('[!md2anki：My Profile]- heading', written)
            updated, = self.parse(written, profiles=profiles)
            self.assertEqual(updated.fields, e.fields)

    def test_fence_and_roundtrip(self):
        e, = self.parse('> [!md2anki] Q\n> A\n')
        body = ('before\n```markdown\n[!md2anki] example\nExtra: literal\n'
                '<!-- fastcm:note invalid -->\n```\nExtra: also literal\n'
                '\\Extra：escaped\n[!md2anki]- literal\n<!-- fastcm:note literal -->')
        fields = {'Question': 'first\nsecond', 'Answer': body}
        written = render_entry(e, fields, {'uuid': e.uid, 'fields': self.names})
        self.assertEqual(len(list(callout_marker_rows(written))), 1)
        updated, = self.parse(written)
        self.assertEqual(updated.fields, fields)
        self.assertEqual(updated.uid, e.uid)
        self.assertEqual(updated.metadata['callout_body'], 'Answer')

    def test_uuid_less_template(self):
        e, = self.parse('>[!md2anki] question\n> answer')
        written = render_entry(e, e.fields, {})
        self.assertEqual(list(callout_marker_rows(written)), [])
        self.assertEqual(self.parse(written)[0].fields, e.fields)

    def test_quoted_field_example_inside_legacy_entry(self):
        quoted = '> [!md2anki]- example\n> <!-- fastcm:note example -->'
        text = ('`fastcm:start`\nQuestion: Q\nAnswer: A\n' + quoted +
                '\n---\n> [!md2anki] first\n> one\n> [!md2anki] second\n> two\n`fastcm:end`')
        entries = self.parse(text)
        self.assertEqual([entry.format for entry in entries], ['legacy', 'callout', 'callout'])
        self.assertEqual(entries[0].fields['Answer'], 'A\n' + quoted)
        self.assertEqual(list(callout_marker_rows(text)), [])
        self.assertEqual(list(callout_ranges(text)), [(e.start, e.end) for e in entries[1:]])
