"""Plan notes by chapter and append reviewed drafts to their source sections."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import uuid

from .materials import read_text
from .parser import Entry, callout_ranges, control, outside_code, parse, read_boundary, render_entry
from .profiles import syntax_settings
from .scanning import PathRules, markdown_files

HEADING = re.compile(r'^ {0,3}(#{1,6})[ \t]+(.+?)\s*$')
ANCHOR = re.compile(r'^<!-- fastcm:chapter (\{.*?\}) -->\s*$')


@dataclass
class Section:
    path: Path
    start: int
    body_start: int
    end: int
    level: int
    heading: str
    line: int
    title_line: str
    text: str
    uid: str
    anchored: bool
    signature: str
    existing: list = field(default_factory=list)
    append_at: int | None = None
    append_class: str = ''


def scan_document(path, root, text, level, defaults, profiles, resolver, syntax=None):
    boundary = read_boundary(text, syntax, path=path)
    visible = text[:boundary]
    entries = parse(text, [], defaults, resolver, profiles, syntax, path)
    entries = [entry for entry in entries if entry.end <= len(visible)]
    active = None
    in_comment = False
    regions, headings, stack = [], [], []
    blocks = list(callout_ranges(visible, syntax))
    block_ends = dict(blocks)
    callout_end = 0
    closing_offsets = {}
    for pos, row in outside_code(visible):
        if pos in block_ends:
            callout_end = block_ends[pos]
        if pos < callout_end:
            continue
        marker = control(row, syntax)
        if not in_comment and marker and marker[0] in {'start', 'legacy_start', 'end'}:
            if marker[0] == 'end':
                if active is not None:
                    regions.append((active, pos + len(row)))
                    closing_offsets[active] = pos
                    active = None
            else:
                active = pos
            continue
        if active is not None:
            continue
        if in_comment or '<!--' in row:
            in_comment = '-->' not in row if in_comment else row.rfind('<!--') > row.rfind('-->')
            if row.lstrip().startswith('<!--') or in_comment:
                continue
        match = HEADING.match(row)
        if not match:
            continue
        depth = len(match[1])
        if depth > level:
            continue
        while stack and headings[stack[-1]]['level'] >= depth:
            headings[stack.pop()]['end'] = pos
        if stack:
            headings[stack[-1]]['child'] = True
        title = re.sub(r'[ \t]+#+$', '', match[2])
        trail = [headings[index]['title'] for index in stack] + [title]
        headings.append(dict(start=pos, body=pos + len(row), end=len(visible), level=depth, title=title,
                             name=' › '.join(trail), row=row.rstrip('\n'), child=False))
        stack.append(len(headings) - 1)
    if active is not None:
        # Appending inside an open QA region would create nested start/end markers.
        for h in headings:
            if h['start'] < active < h['end']:
                h['end'] = active
        regions.append((active, len(visible)))
    sections = []
    region_starts = [start for start, _ in regions]
    exclusions = sorted(regions + blocks)
    exclusion_starts = [start for start, _ in exclusions]
    entry_starts = [entry.start for entry in entries]
    repeats = {}
    lines = [m.end() for m in re.finditer('\n', visible)]
    for h in headings:
        if h['child']:
            continue
        start, body, end = h['start'], h['body'], h['end']
        position = body
        chunks = []
        own_regions = regions[bisect_left(region_starts, body):bisect_left(region_starts, end)]
        for a, b in exclusions[bisect_left(exclusion_starts, body):bisect_left(exclusion_starts, end)]:
            if a > position:
                chunks.append(visible[position:a])
            position = max(position, b)
        chunks.append(visible[position:end])
        raw = visible[body:end]
        marker = ANCHOR.fullmatch(raw.split('\n', 1)[0])
        repeat = repeats.get(h['name'], 0)
        repeats[h['name']] = repeat + 1
        if marker:
            identifier = json.loads(marker[1]).get('uuid')
            if not isinstance(identifier, str):
                raise ValueError('章节标识需要有效的 UUID。')
            uid = str(uuid.UUID(identifier))
        else:
            token = json.dumps([path.relative_to(root).as_posix(), h['name'], repeat], ensure_ascii=False)
            uid = str(uuid.uuid5(uuid.NAMESPACE_URL, token))
        source = re.sub(r'<!--.*?-->', '', ''.join(chunks), flags=re.S).strip()
        notes = entries[bisect_left(entry_starts, body):bisect_left(entry_starts, end)]
        append_at, append_class = None, ''
        if marker and own_regions and notes:
            last_start, last_end = own_regions[-1]
            last_notes = entries[bisect_left(entry_starts, last_start):bisect_left(entry_starts, last_end)]
            if (last_notes and not visible[last_end:end].strip()
                    and all(n.metadata.get('source_uuid') == uid for n in last_notes)):
                append_at = closing_offsets.get(last_start)
                append_class = last_notes[0].config.get('class', '')
        sections.append(Section(path, start, body, end, h['level'], h['name'], bisect_left(lines, start + 1),
                                h['row'], source, uid, bool(marker),
                                hashlib.sha256(raw.encode()).hexdigest(), notes, append_at, append_class))
    return sections


def scan_chapters(root, level, defaults, profiles, resolver, syntax=None, filters=None):
    root = Path(root).resolve()
    found = []
    seen = set()
    rules = PathRules(filters, profiles)
    for path in markdown_files(root, filters, rules=rules):
        try:
            _, text = read_text(path)
            file_defaults = rules.defaults(defaults, path.relative_to(root).as_posix())
            sections = scan_document(path, root, text, level, file_defaults, profiles, resolver, syntax)
        except (ValueError, TypeError, KeyError, OSError) as error:
            raise ValueError(f'{path.relative_to(root)} · {error}') from error
        for section in sections:
            if section.uid in seen:
                raise ValueError('章节来源标识重复：' + str(path.relative_to(root)))
            seen.add(section.uid)
        found.extend(sections)
    return found


def commit_chapters(drafts, root, level, config, model, store, defaults, resolver, validate, *, configurations=None):
    from .engine import Engine
    root = Path(root).resolve()
    syntax = syntax_settings(store.data.get('syntax'))
    profiles = store.data.get('profiles', {})
    rules = PathRules(store.data.get('settings'), profiles)
    grouped = {}
    for draft in drafts:
        validate(draft.fields, draft.source.path)
        grouped.setdefault(draft.source.path, {}).setdefault(draft.source.uid, []).append(draft)
    writes = []
    for path, groups in grouped.items():
        if configurations is not None:
            config, model = configurations[path]
        if not path.resolve().is_relative_to(root):
            raise ValueError('章节文件已移出当前文件夹。')
        original, text = read_text(path)
        relative = path.relative_to(root).as_posix()
        if rules.ignored(relative):
            raise ValueError('文件已被路径规则忽略：' + relative)
        file_defaults = rules.defaults(defaults, relative)
        current = {section.uid: section for section in scan_document(path, root, text, level, file_defaults, profiles, resolver, syntax)}
        edits = []
        for uid, batch in groups.items():
            section = current.get(uid)
            if not section:
                raise ValueError('章节或阅读进度已改变，请重新扫描：' + str(path.relative_to(root)))
            present = {note.uid for note in section.existing}
            if all(d.uid in present for d in batch):
                continue
            if section.signature != batch[0].source.signature or any(d.uid in present for d in batch):
                raise ValueError('章节正文或已有 QA 已改变，请重新预览：' + section.heading)
            name = config['class']
            # Multiline legacy markers let the normal sync parser read the class
            # while Markdown still renders the heading and all fields naturally.
            if any(s in name for s in ('\n', '\r', '-->')) or name != name.strip('"\''):
                raise ValueError('此配置名称不能安全写入 Markdown 标记，请重命名。')
            rendered = []
            for draft in batch:
                meta = {'uuid': draft.uid, 'source_uuid': uid, 'fields': [item['name'] for item in model['flds']],
                        'mid': model['id'], 'note_type': model['name']}
                entry = Entry(0, 0, draft.fields, config, draft.uid, format=config.get('qa_format', 'fields'))
                rendered.append(render_entry(entry, draft.fields, meta, syntax))
            block = ('\n\n<!-- fastcm:start\nclass=' + name + '\n-->\n' + '#' * min(section.level + 1, 6)
                     + ' QA\n' + '\n---\n'.join(rendered) + '<!-- fastcm:end -->\n\n')
            raw = text[section.body_start:section.end]
            if section.append_at is not None and section.append_class == name:
                insertion = section.append_at - section.body_start
                raw = raw[:insertion] + '\n---\n' + '\n---\n'.join(rendered) + raw[insertion:]
                block = ''
            if not section.anchored:
                marker = '<!-- fastcm:chapter ' + json.dumps({'uuid': uid}) + ' -->\n'
                raw = ('' if text[:section.body_start].endswith('\n') else '\n') + marker + raw
            edits.append((section.body_start, section.end, raw + block))
        for a, b, replacement in reversed(sorted(edits)):
            text = text[:a] + replacement + text[b:]
        if edits:
            writes.append((path, original, Engine.encode_document(original, text)))
    for path, original, updated in writes:
        store.write_markdown(path, original, updated)
    return len(writes)

