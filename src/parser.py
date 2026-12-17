"""Parse explicit regions using the corresponding note type's fields."""
from __future__ import annotations
from dataclasses import dataclass, field
import html
import json
import re
import uuid
from .callout import HEADER, callout_ranges, context, mapped_fields, unquote
from .profiles import OPTIONS, DEFAULT_SYNTAX, arguments, resolve, syntax_settings


class FormatError(ValueError):
    pass


@dataclass
class Entry:
    start: int
    end: int
    fields: dict[str, str]
    config: dict
    uid: str
    metadata: dict = field(default_factory=dict)
    prefix: str = ''
    format: str = 'legacy'
    callout_profile: str | None = None
    callout_fold: str = '-'
    callout_indent: str = ''


def outside_code(text):
    result, offset, fence = [], 0, None
    for line in text.splitlines(keepends=True):
        match = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line.rstrip('\n'))
        if fence:
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
                fence = None
        elif match:
            fence = match[1]
        elif not line.startswith(('    ', '\t')):
            result.append((offset, line))
        offset += len(line)
    return result


def parameters(text):
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if '=' not in line:
            raise FormatError('配置行需要使用 参数=值：' + line)
        key, value = line.split('=', 1)
        if key.strip() not in OPTIONS:
            raise FormatError('未知配置参数：' + key)
        values[key.strip()] = value.strip().strip('"\'')
    return values


def control(line, syntax=None):
    stripped = line.strip()
    if not stripped.startswith(('<!--', '`')):
        return None
    comment = re.match(r'^<!--\s*fastcm:(start|end|read-until)\b(.*?)-->', stripped)
    if comment:
        return {'read-until': 'read'}.get(comment[1], comment[1]), comment[2].strip()
    inline = re.fullmatch(r'(`{1,2})(.*?)\1', stripped)
    if inline:
        syntax = syntax_settings(syntax)
        tokens = [(kind, syntax[kind]) for kind in DEFAULT_SYNTAX] + list(DEFAULT_SYNTAX.items())
        tokens += [(kind, token) for kind, aliases in syntax['aliases'].items() for token in aliases]
        for kind, token in tokens:
            if inline[2] == token or inline[2].startswith(token + ' '):
                return kind, inline[2][len(token):].strip()
    if re.match(r'^<!--\s*fastcm:start\b', stripped):
        return 'legacy_start', ''
    return None


def read_boundary(text, syntax=None, path=None):
    marks = [offset for offset, line in outside_code(text) if (control(line, syntax) or ('',))[0] == 'read']
    if len(marks) > 1:
        raise FormatError('每个文件只能有一个阅读进度标记。')
    if marks:
        boundary = marks[0]
        if any(end == boundary for _, end in callout_ranges(text[:boundary], syntax)):
            _, _, after = text[boundary:].partition('\n')
            following = after.partition('\n')[0].rstrip('\r')
            if re.match(r'^ {0,3}>', following) and not re.match(r'^\[!', unquote(following)):
                raise FormatError('请将阅读进度标记放在完整的 md2anki 问答之后。')
    if path is not None:
        from .navigation import sidecar_boundary
        side = sidecar_boundary(path, text, syntax)
        if side is not None and marks:
            raise FormatError("阅读进度标记重复，请保留一种存储方式。")
        if side is not None:
            return side
    return marks[0] if marks else None


def configurations(text):
    result, offset, fence, config_start, body = [], 0, None, None, []
    for line in text.splitlines(keepends=True):
        match = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line.rstrip('\n'))
        if fence:
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
                if config_start is not None:
                    result.append((config_start, parameters(''.join(body))))
                fence, config_start, body = None, None, []
            elif config_start is not None:
                body.append(line)
        elif match:
            fence = match[1]
            config_start = offset if match[2].strip() == 'fastcm' else None
        offset += len(line)
    return result


def region_entries(text, start, end, config, field_names, field_resolver, defaults, explicit, profiles, blocks):
    result = []
    cursor = start
    for a, b in blocks.items():
        if not start <= a < end:
            continue
        result.extend(legacy_entries(text, cursor, a, config, field_names, field_resolver))
        result.append(parse_callout(text[a:b], a, field_names, field_resolver, defaults, explicit, profiles))
        cursor = b
    result.extend(legacy_entries(text, cursor, end, config, field_names, field_resolver))
    return result


def legacy_entries(text, start, end, config, field_names, field_resolver):
    region = text[start:end]
    separators = [(offset, len(row)) for offset, row in outside_code(region)
                  if re.fullmatch(r' {0,3}---[ \t]*(?:\r?\n)?', row)]
    starts = [0] + [offset + length for offset, length in separators]
    ends = [offset for offset, _ in separators] + [len(region)]
    result = []
    for piece_start, piece_end in zip(starts, ends):
        item = parse_entry(region[piece_start:piece_end], field_names, config, start + piece_start,
                           start + piece_end, field_resolver)
        if item:
            result.append(item)
    return result


def parse(text, field_names, defaults, field_resolver=None, profiles=None, syntax=None, path=None):
    boundary = read_boundary(text, syntax, path)
    lines = outside_code(text)
    configs = configurations(text[:boundary] if boundary is not None else text)
    entries, active, previous_end = [], None, 0
    blocks = dict(callout_ranges(text, syntax))
    for position, line in lines:
        if position in blocks and active is None:
            if boundary is not None and blocks[position] > boundary:
                break
            explicit = {}
            for config_position, values in configs:
                if previous_end <= config_position < position:
                    explicit.update(values)
            entries.append(parse_callout(text[position:blocks[position]], position, field_names, field_resolver,
                                         defaults, explicit, profiles))
            previous_end = blocks[position]
            continue
        marker = control(line, syntax)
        if not marker:
            continue
        kind, params = marker
        if kind == 'read':
            if active is not None:
                before = text[region_start:position].rstrip().splitlines()
                after = text[position + len(line):].lstrip().splitlines()
                previous = before[-1].strip() if before else ''
                following = after[0].strip() if after else ''
                following_control = control(following, syntax)
                safe = (any(region_start <= a < position and not text[b:position].strip()
                            for a, b in blocks.items() if b <= position) or not previous or previous == '---' or following == '---'
                        or following_control and following_control[0] == 'end'
                        or re.fullmatch(r'<!--\s*fastcm:note\s+\{[^\n]*\}\s*-->', previous))
                if not safe:
                    raise FormatError('阅读进度标记请放在完整问答之间（用 --- 分隔），或结束标记之后。')
                entries.extend(region_entries(text, region_start, position, config, field_names, field_resolver, defaults, explicit, profiles, blocks))
                active = None
            break
        if boundary is not None and position >= boundary:
            break
        if kind in {'start', 'legacy_start'}:
            if active is not None:
                raise FormatError('制卡区域不能嵌套，缺少结束标记。')
            explicit = {}
            for config_position, values in configs:
                if previous_end <= config_position < position:
                    explicit.update(values)
            if line.strip().startswith('<!--'):
                close = text.find('-->', position)
                if close < 0:
                    raise FormatError('起始注释缺少 -->。')
                explicit.update(parameters(text[position:close].split('fastcm:start', 1)[1].strip()))
                region_start = close + 3
            else:
                explicit.update(arguments(params))
                region_start = position + len(line)
            config = resolve(defaults, explicit, profiles or {})
            active = position
        elif kind == 'end':
            if active is None:
                raise FormatError('发现没有对应开始标记的结束标记。')
            entries.extend(region_entries(text, region_start, position, config, field_names, field_resolver, defaults, explicit, profiles, blocks))
            active, previous_end = None, position + len(line)
    if active is not None:
        raise FormatError('缺少结束标记（fastcm:end），未执行同步。')
    return entries


def parse_entry(text, field_names, config, start, end, field_resolver=None):
    marker_rows = [(offset, row) for offset, row in outside_code(text)
                   if re.match(r'^\s*<!--\s*fastcm:note\b', row)]
    metadata, uid = parse_metadata(marker_rows)
    selected = field_resolver(config, metadata) if field_resolver else field_names
    names = sorted(set(selected) | set(metadata.get('fields', [])), key=len, reverse=True)
    prefix = re.compile(r'^(' + '|'.join(re.escape(name) for name in names) + r')[:：][ \t]*(.*)$') if names else None
    boundaries = []
    for offset, line in outside_code(text):
        result = prefix.match(line.rstrip('\n')) if prefix else None
        if result:
            boundaries.append((offset, offset + result.start(2), result[1]))
    if not boundaries:
        if uid:
            raise FormatError('已关联笔记缺少可识别的字段名和冒号。')
        meaningful = re.sub(r'<!--.*?-->', '', text, flags=re.S)
        meaningful = re.sub(r'^\s*#{1,6} .*$', '', meaningful, flags=re.M).strip()
        if meaningful:
            raise FormatError('问答区块未找到与笔记类型匹配的“字段名：”。')
        return None
    def remove_marker(value, offset):
        if marker_rows:
            marker_start, marker_text = marker_rows[0]
            local_start = marker_start - offset
            if 0 <= local_start < len(value):
                value = value[:local_start] + value[local_start + len(marker_text):]
        return value
    fields = {}
    for index, (_, content_start, name) in enumerate(boundaries):
        if name in fields:
            raise FormatError('同一篇笔记重复出现字段：' + name)
        stop = boundaries[index + 1][0] if index + 1 < len(boundaries) else len(text)
        fields[name] = remove_marker(text[content_start:stop], content_start).strip('\n').rstrip()
    prefix_text = remove_marker(text[:boundaries[0][0]], 0).strip()
    return Entry(start, end, fields, dict(config), uid or str(uuid.uuid4()), metadata, prefix_text)


def parse_metadata(marker_rows):
    if len(marker_rows) > 1:
        raise FormatError('同一篇笔记存在多个标识，请用 --- 分隔笔记。')
    metadata = {}
    if marker_rows:
        match = re.fullmatch(r'\s*<!--\s*fastcm:note\s+(\{[^\n]*\})\s*-->\s*', marker_rows[0][1])
        try:
            metadata = json.loads(match[1]) if match else None
            if not isinstance(metadata, dict) or not isinstance(metadata.get('fields', []), list):
                raise ValueError()
            if any(not isinstance(name, str) for name in metadata.get('fields', [])):
                raise ValueError()
        except (ValueError, TypeError):
            raise FormatError('笔记标识格式不正确。')
    uid = metadata.get('uuid', '')
    if marker_rows and not uid:
        raise FormatError('笔记标识缺少 UUID，请保留完整标识或删除整个标识注释后重新创建。')
    if uid:
        try:
            uid = str(uuid.UUID(uid))
        except (ValueError, AttributeError):
            raise FormatError('笔记 UUID 无效。')
    if metadata.get('source_uuid'):
        try:
            metadata['source_uuid'] = str(uuid.UUID(metadata['source_uuid']))
        except (ValueError, AttributeError, TypeError):
            raise FormatError('来源 UUID 无效。')
    return metadata, uid


def escape_value(value, names, syntax=None):
    edits = []
    for offset, line in outside_code(value):
        content = line.rstrip('\n')
        if re.fullmatch(r' {0,3}---[ \t]*', content):
            replacement = '<hr />'
        elif any(content.startswith(name + ':') or content.startswith(name + '：') for name in names):
            replacement = '\\' + content
        elif control(line, syntax):
            replacement = '<code>' + html.escape(content.strip('` ')) + '</code>'
        elif re.match(r'^\s*<!--\s*fastcm:note\b', content):
            replacement = content.replace('<', '&lt;', 1)
        else:
            continue
        edits.append((offset, len(content), replacement))
    for offset, length, replacement in reversed(edits):
        value = value[:offset] + replacement + value[offset + length:]
    return value


def render_entry(entry, fields, metadata, syntax=None):
    names = set(metadata.get('fields', [])) | set(fields)
    if entry.format == 'callout':
        return render_callout(entry, fields, metadata)
    parts = []
    for name, value in fields.items():
        value = escape_value(value, names, syntax)
        parts.append(name + '：' + ('\n' if '\n' in value else '') + value)
    encoded = json.dumps(metadata, ensure_ascii=False, separators=(',', ':')).replace('--', '\\u002d\\u002d')
    marker = '<!-- fastcm:note ' + encoded + ' -->'
    prefix = entry.prefix + '\n\n' if entry.prefix else ''
    return '\n\n' + prefix + '\n\n'.join(parts) + '\n\n' + marker + '\n\n'


def replace_entries(text, edits):
    for entry, replacement in sorted(edits, key=lambda item: item[0].start, reverse=True):
        text = text[:entry.start] + replacement + text[entry.end:]
    return text


def _body_rows(block):
    rows = block.splitlines(keepends=True)
    offset = len(rows[0])
    fence, comment = None, False
    for row in rows[1:]:
        inner = unquote(row).rstrip('\r\n')
        plain = not fence and not comment and not inner.startswith(('    ', '\t'))
        yield offset, row, inner, plain
        fence, comment = context(inner, fence, comment)
        offset += len(row)


def callout_marker_rows(text, syntax=None):
    for start, end in callout_ranges(text, syntax):
        for offset, row, inner, plain in _body_rows(text[start:end]):
            if plain and re.match(r'^\s*<!--\s*fastcm:note\b', inner):
                yield start + offset, row


def parse_callout(block, start, field_names, field_resolver, defaults, explicit, profiles):
    header = HEADER.fullmatch(unquote(block.splitlines()[0]))
    profile = (header[1] or '').strip()
    config = resolve(defaults, {**explicit, 'class': profile} if profile else explicit, profiles or {})
    marker_rows = [(offset, unquote(row)) for offset, row in callout_marker_rows(block)]
    metadata, uid = parse_metadata(marker_rows)
    names = list(dict.fromkeys(field_resolver(config, metadata) if field_resolver else field_names))
    names.extend(name for name in metadata.get('fields', []) if name not in names)
    title, body = mapped_fields(names, {**config, **metadata})
    heading = header['title'] or ''
    values = {title: [heading], body: []}
    prefix = field_pattern(names)
    active = body
    seen = {title} if heading else set()
    for offset, _, content, plain in _body_rows(block):
        if marker_rows and offset == marker_rows[0][0]:
            continue
        label = prefix.match(content) if plain else None
        if label:
            active = label[1]
            if active in seen or any(values.get(active, [])):
                raise FormatError('同一篇笔记重复出现字段：' + active)
            seen.add(active)
            values[active] = [label[2]] if label[2] else []
        else:
            if plain and content.startswith('\\') and reserved(content.lstrip('\\'), prefix):
                content = content[1:]
            values[active].append(content)
    fields = {name: '\n'.join(lines).strip('\n') for name, lines in values.items()}
    return Entry(start, start + len(block), fields, dict(config), uid or str(uuid.uuid4()),
                 metadata, format='callout', callout_profile=profile, callout_fold=header['fold'],
                 callout_indent=block[:block.index('>')])


def field_pattern(names):
    return re.compile(r'^(' + '|'.join(re.escape(n) for n in names) + r')[:：][ \t]*(.*)$')


def reserved(line, prefix):
    return prefix.match(line) or HEADER.fullmatch(line) or re.match(r'^\s*<!--\s*fastcm:note\b', line)


def render_callout(entry, fields, metadata):
    names = list(dict.fromkeys([*metadata.get('fields', []), *fields]))
    title, body = mapped_fields(names, {**entry.config, **entry.metadata, **metadata})
    metadata = {**metadata, 'callout_title': title, 'callout_body': body}
    heading = fields.get(title, '')
    multiline = '\n' in heading
    profile = entry.callout_profile if entry.callout_profile is not None else entry.config.get('class', '')
    if profile and any(c in profile for c in ']\r\n'):
        raise FormatError('Callout 配置名称不能包含 ] 或换行。')
    header = '[!md2anki' + ('：' + profile if profile else '') + ']' + entry.callout_fold
    rows = [header + (' ' + heading if heading and not multiline else '')]
    prefix = field_pattern(names)
    for name in [body, *([title] if multiline else []), *(n for n in fields if n not in (body, title))]:
        if name != body:
            rows.append(name + '：')
        fence, comment = None, False
        for line in fields.get(name, '').splitlines():
            escape = not fence and not comment and reserved(line.lstrip('\\'), prefix)
            rows.append(('\\' if escape else '') + line)
            fence, comment = context(rows[-1], fence, comment)
        if fence or comment:
            raise FormatError('请先闭合字段中的代码围栏或 HTML 注释：' + name)
    encoded = json.dumps(metadata, ensure_ascii=False, separators=(',', ':')).replace('--', '\\u002d\\u002d')
    if metadata.get('uuid'):
        rows.append('<!-- fastcm:note ' + encoded + ' -->')
    return ''.join(entry.callout_indent + ('> ' + row if row else '>') + '\n' for row in rows)
