"""Keep Markdown sources until an Anki edit actually requires conversion."""
from __future__ import annotations

import re
from html import escape, unescape
import markdown
from ._vendor.markdownify import markdownify


def to_html(source: str) -> str:
    protected = []
    def protect(match):
        if match[0].startswith(('`', '~')):
            return match[0]
        protected.append(match[0])
        return 'FASTCMMATHPLACEHOLDER' + str(len(protected) - 1) + 'END'
    pattern = (r'(?P<fence>`{3,}|~{3,})[^\n]*\n[\s\S]*?^(?P=fence)[ \t]*$'
               r'|(?P<inline>`+)[^\n]*?(?P=inline)'
               r'|\$\$[\s\S]+?\$\$|(?<!\$)\$[^\n$]+\$')
    text = re.sub(pattern, protect, source, flags=re.M)
    result = markdown.markdown(text, extensions=['extra', 'sane_lists'])
    result = re.sub(r'(<code\b[^>]*>)([\s\S]*?)(</code>)',
                    lambda match: match[1] + match[2].replace('{{c', '&#123;&#123;c') + match[3], result)
    for index, formula in enumerate(protected):
        replacement = r'\[' + escape(formula[2:-2]) + r'\]' if formula.startswith('$$') else r'\(' + escape(formula[1:-1]) + r'\)'
        result = result.replace('FASTCMMATHPLACEHOLDER' + str(index) + 'END', replacement)
    return result


def to_markdown(html: str) -> str:
    protected = []
    def protect(match):
        if match[0].startswith('<'):
            return match[0]
        protected.append(match[0])
        return 'FASTCMMATHPLACEHOLDER' + str(len(protected) - 1) + 'END'
    source = re.sub(r'<pre\b[^>]*>[\s\S]*?</pre>|<code\b[^>]*>[\s\S]*?</code>|\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\)', protect, html)
    result = markdownify(source, heading_style='ATX', bullets='-', wrap=False).strip()
    for index, formula in enumerate(protected):
        replacement = '$$' + unescape(formula[2:-2]) + '$$' if formula.startswith(r'\[') else '$' + unescape(formula[2:-2]) + '$'
        result = result.replace('FASTCMMATHPLACEHOLDER' + str(index) + 'END', replacement)
    return result
