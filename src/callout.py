"""Recognize Obsidian md2anki blocks and their quoted Markdown contents."""
import re

QUOTE = re.compile(r'^ {0,3}>[ \t]?')
HEADER = re.compile(r'^\[!md2anki(?:[:：]([^\]\r\n]+))?\](?P<fold>[+-]?)(?:[ \t]+(?P<title>.*)|$)', re.I)
FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')


def unquote(line):
    return QUOTE.sub('', line, count=1)


def _quoted_ranges(text):
    """Yield source spans, including each block's final line ending."""
    start = fence = quoted_fence = None
    comment = quoted_comment = foreign_quote = False
    offset = 0
    for raw in text.splitlines(keepends=True):
        line = raw.rstrip('\r\n')
        quote = QUOTE.match(line)
        if not quote:
            if start is not None:
                yield start, offset
            start = quoted_fence = None
            foreign_quote = quoted_comment = False
        if not fence and not comment and quote:
            inner = line[quote.end():]
            if not foreign_quote and not quoted_fence and not quoted_comment and HEADER.fullmatch(inner):
                if start is not None:
                    yield start, offset
                start = offset
            elif start is None:
                foreign_quote = True
            quoted_fence, quoted_comment = context(inner, quoted_fence, quoted_comment)
        else:
            fence, comment = context(line, fence, comment)
        offset += len(raw)
    if start is not None:
        yield start, offset


def context(line, fence, comment):
    match = FENCE.match(line)
    if fence:
        if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
            fence = None
    elif match and not comment:
        fence = match[1]
    elif not line.startswith(('    ', '\t')):
        # Inline code and escaped comment openers are literal Markdown.
        if not comment:
            line = re.sub(r'(`+).*?\1(?!`)', '', line)
        for token in re.findall(r'(?<!\\)<!--|-->', line):
            comment = token == '<!--'
    return fence, comment


def mapped_fields(names, config):
    names = list(names)
    title = config.get('callout_title') or next(iter(names), '')
    body = config.get('callout_body') or (names[1] if len(names) > 1 else '')
    if not title or not body or title == body or title not in names or body not in names:
        raise ValueError('请为 md2anki 标题和正文指定两个不同的有效字段。')
    return title, body


def callout_ranges(text, syntax=None):
    """Skip callout examples embedded in a legacy field inside a managed region."""
    from .parser import control, outside_code

    blocks = dict(_quoted_ranges(text))
    if not blocks:
        return
    region = False
    cursor = 0
    for offset, line in outside_code(text):
        command = control(line, syntax)
        kind = command[0] if command else None
        if kind in ('legacy_start', 'start'):
            region = True
            if line.strip().startswith('<!--'):
                close = text.find('-->', offset)
                cursor = close + 3 if close >= 0 else len(text)
            else:
                cursor = offset + len(line)
        elif kind == 'end':
            region = False
        elif region and re.fullmatch(r' {0,3}---[ \t]*(?:\r?\n)?', line):
            cursor = offset + len(line)
        elif offset in blocks:
            if region:
                prelude = re.sub(r'<!--.*?-->', '', text[cursor:offset], flags=re.S)
                if re.sub(r'^\s*#{1,6} .*$', '', prelude, flags=re.M).strip():
                    continue
            yield offset, blocks[offset]
            cursor = blocks[offset]
