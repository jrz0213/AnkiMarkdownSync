"""Marked paragraphs, stable source identities and transactional draft insertion."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import hashlib
import json
import re
import uuid
from .callout import callout_ranges, unquote
from .parser import callout_marker_rows, Entry, control, outside_code, read_boundary, render_entry
from .profiles import syntax_settings

SOURCE_RE = re.compile(r'^\s*<!--\s*fastcm:source\s+(\{[^\n]*\})\s*-->\s*$')
NOTE_RE = re.compile(r'^\s*<!--\s*fastcm:note\s+(\{[^\n]*\})\s*-->\s*$')


@dataclass
class Material:
    path: Path
    start: int
    end: int
    raw: str
    text: str
    uid: str
    heading: str
    generated: list[str] = field(default_factory=list)
    marked: bool = False
    kind: str = 'qa'


@dataclass
class Draft:
    source: Material
    fields: dict[str, str]
    uid: str = field(default_factory=lambda: str(uuid.uuid4()))
    note_uid: str = ''
    original_fields: dict = field(default_factory=dict)


def read_text(path):
    raw = path.read_bytes()
    return raw, raw.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')


def heading_at(text, position, syntax=None):
    headings = []
    in_qa = False
    for offset, line in outside_code(text[:position]):
        marker = control(line, syntax)
        if marker and marker[0] in {'start', 'legacy_start', 'end'}:
            in_qa = marker[0] != 'end'
        match = re.match(r'^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$', line)
        if match and not in_qa:
            level = len(match[1])
            headings = [(old_level, value) for old_level, value in headings if old_level < level]
            headings.append((level, match[2]))
    return ' → '.join(value for _, value in headings)


def scan_materials(path, syntax=None, text=None, ignore_boundary=False, validate_ids=True):
    if text is None:
        _, text = read_text(path)
    boundary = None if ignore_boundary else read_boundary(text, syntax, path)
    limit = len(text) if boundary is None else boundary
    cloze_token = syntax_settings(syntax)['cloze_paragraph']
    suffix = re.compile(r'(?<![\w\\])(' + re.escape(cloze_token) + r'|#anki)[ \t]*(?:\n)?$')
    quoted_markers = dict(callout_marker_rows(text, syntax))
    block_ends = dict(callout_ranges(text, syntax))
    callout_end = 0
    allowed = dict(outside_code(text))
    materials, paragraph, headings = [], [], []
    in_qa = False
    in_comment = False
    repeats = {}
    generated = {}

    def finish():
        if not paragraph:
            return
        start = paragraph[0][0]
        end = paragraph[-1][0] + len(paragraph[-1][1])
        raw = text[start:end]
        match = suffix.search(raw)
        if match:
            # Inline-code examples containing #anki are never material markers.
            tail = raw[:match.start()]
            if len(re.findall(r'(?<!\\)`', tail)) % 2 == 0:
                content = tail.rstrip()
                if content:
                    digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
                    occurrence = repeats.get(digest, 0)
                    repeats[digest] = occurrence + 1
                    uid = str(uuid.uuid5(uuid.NAMESPACE_URL, str(path.resolve()) + digest + str(occurrence)))
                    materials.append(Material(path, start, end, raw, content, uid, ' → '.join(title for _, title in headings),
                                              kind='cloze' if match[1] == cloze_token else 'qa'))
        paragraph.clear()

    offset = 0
    for line in text.splitlines(keepends=True):
        source_match = SOURCE_RE.fullmatch(line)
        note_match = NOTE_RE.fullmatch(unquote(line) if offset in quoted_markers else line)
        if note_match and offset in allowed and not in_comment:
            data = json.loads(note_match[1])
            if data.get('source_uuid'):
                try:
                    source_uid = str(uuid.UUID(data['source_uuid']))
                    note_uid = str(uuid.UUID(data['uuid']))
                except (ValueError, TypeError, AttributeError, KeyError):
                    raise ValueError('笔记来源标识无效：' + path.name) from None
                generated.setdefault(source_uid, []).append(note_uid)
        if offset in block_ends:
            callout_end = block_ends[offset]
        if offset < callout_end or offset >= limit:
            finish()
            offset += len(line)
            continue
        if offset not in allowed:
            finish()
            offset += len(line)
            continue
        marker = control(line, syntax)
        if marker and marker[0] in {'start', 'legacy_start', 'end'}:
            finish()
            in_qa = marker[0] != 'end'
            offset += len(line)
            continue
        if in_qa:
            finish()
            offset += len(line)
            continue
        if source_match:
            finish()
            data = json.loads(source_match[1])
            try:
                uid = str(uuid.UUID(data['uuid']))
            except (ValueError, TypeError, AttributeError, KeyError):
                raise ValueError('材料来源标识无效：' + path.name) from None
            if materials and not text[materials[-1].end:offset].strip():
                materials[-1].uid = uid
                materials[-1].end = offset + len(line)
                materials[-1].marked = True
            offset += len(line)
            continue
        # Comments can span several lines or appear in ordinary material text.
        if in_comment or '<!--' in line:
            finish()
            in_comment = '-->' not in line[line.find('<!--') + 4:] if not in_comment else '-->' not in line
            offset += len(line)
            continue
        heading = re.match(r'^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$', line)
        if heading:
            finish()
            level = len(heading[1])
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append((level, heading[2]))
            offset += len(line)
            continue
        if (not line.strip() or re.match(r'^\s*(?:#{1,6}\s|>|[-+*]\s|\d+[.)]\s|<(?:details|summary|/)|---\s*$)', line)):
            finish()
        else:
            paragraph.append((offset, line))
        offset += len(line)
    finish()
    seen = set()
    reserved = {material.uid for material in materials if material.marked}
    for material in materials:
        if not material.marked and material.uid in reserved:
            suffix = 0
            original_uid = material.uid
            while material.uid in reserved or material.uid in seen:
                material.uid = str(uuid.uuid5(uuid.NAMESPACE_URL, original_uid + ':unclaimed:' + str(suffix)))
                suffix += 1
        if material.uid in seen and validate_ids:
            raise ValueError('材料中有重复来源 UUID，请核对复制的段落。')
        seen.add(material.uid)
        material.generated = generated.get(material.uid, [])
    return materials


def direct_drafts(materials, field_names, source_field):
    if source_field not in field_names:
        raise ValueError('请选择材料存入的字段。')
    return [Draft(material, {name: material.text if name == source_field else '' for name in field_names})
            for material in materials]


def scan_folder(root, syntax=None, filters=None):
    from .locations import markdown_files
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError('请选择存在的 Markdown 文件夹。')
    sources, generated, present = [], {}, set()
    for path in markdown_files(root, filters):
        _, text = read_text(path)
        sources.extend(scan_materials(path, syntax, text=text))
        quoted_markers = dict(callout_marker_rows(text, syntax))
        for offset, row in outside_code(text):
            match = NOTE_RE.fullmatch(unquote(row) if offset in quoted_markers else row)
            if match:
                metadata = json.loads(match[1])
                try:
                    note_uid = str(uuid.UUID(metadata['uuid']))
                    source_uid = str(uuid.UUID(metadata['source_uuid'])) if metadata.get('source_uuid') else ''
                except (ValueError, TypeError, AttributeError, KeyError):
                    raise ValueError('笔记来源标识无效：' + path.name) from None
                present.add(note_uid)
                if metadata.get('source_uuid'):
                    generated.setdefault(source_uid, []).append(note_uid)
    seen = set()
    for source in sources:
        if source.uid in seen:
            raise ValueError('所选文件夹内有重复来源 UUID，请核对复制的材料。')
        seen.add(source.uid)
        source.generated = generated.get(source.uid, [])
    return sources, present


def commit_drafts(drafts, class_name, model, store, validate=None, root=None, defaults=None, *, configurations=None):
    if not drafts:
        return 0
    if configurations is None:
        if not class_name:
            raise ValueError('请选择命名配置。')
        from .profiles import resolve
        configuration = resolve(defaults or {}, {'class': class_name}, store.data.get('profiles', {}))
        if (configuration.get('mid') and configuration['mid'] != model['id']
                or not configuration.get('mid') and configuration.get('note_type') != model['name']):
            raise ValueError('命名配置的笔记类型在预览后发生变化，请重新生成草稿。')
    syntax = syntax_settings(store.data.get('syntax'))
    if root is None:
        import os
        root = Path(os.path.commonpath([str(draft.source.path.parent) for draft in drafts]))
    sources, present = scan_folder(root, syntax)
    all_sources = {source.uid: source for source in sources}
    grouped = {}
    for draft in drafts:
        if draft.note_uid:
            raise ValueError('已有 QA 请使用补齐提交入口。')
        if validate:
            validate(draft.fields, draft.source.path)
        grouped.setdefault(draft.source.path, {}).setdefault(draft.source.uid, []).append(draft)
    # Prepare all writes before touching any file. Source UUIDs make a partial retry idempotent.
    writes = []
    for path, groups in grouped.items():
        if configurations is not None:
            configuration, model = configurations[path]
            class_name = configuration['class']
        original, text = read_text(path)
        edits = []
        for source_uid, items in groups.items():
            if all(item.uid in present for item in items):
                continue
            if any(item.uid in present for item in items):
                raise ValueError('该组草稿只写入了部分记录，请重新扫描核对。')
            material = all_sources.get(source_uid)
            if not material or material.path != path or material.text != items[0].source.text:
                raise ValueError('标记材料或阅读范围已变化，请重新预览：' + path.name)
            if material.generated:
                raise ValueError('该材料已经生成过 QA，请从已有 QA 中选择补齐。')
            block = '\n\n``' + syntax['start'] + ' class=' + json.dumps(class_name, ensure_ascii=False) + '``\n\n##### 问答\n'
            rendered = []
            for draft in items:
                metadata = {'uuid': draft.uid, 'source_uuid': source_uid, 'mid': model['id'],
                            'fields': [field['name'] for field in model['flds']], 'note_type': model['name']}
                entry = Entry(0, 0, draft.fields, configuration, draft.uid,
                              format='fields' if material.kind == 'cloze' else configuration.get('qa_format', 'fields'))
                rendered.append(render_entry(entry, draft.fields, metadata, syntax))
            block += '\n---\n'.join(rendered) + '\n``' + syntax['end'] + '``\n\n'
            source_marker = '<!-- fastcm:source ' + json.dumps({'uuid': source_uid}, ensure_ascii=False) + ' -->'
            replacement = material.raw.rstrip() + '\n' + source_marker + block
            edits.append((material.start, material.end, replacement))
        updated = text
        for start, end, replacement in sorted(edits, reverse=True):
            updated = updated[:start] + replacement + updated[end:]
        if edits:
            from .engine import Engine
            writes.append((path, original, Engine.encode_document(original, updated)))
    for path, original, updated in writes:
        store.write_markdown(path, original, updated)
    return len(writes)


def commit_fills(drafts, engine, validate=None):
    engine.scan(engine.root, engine.defaults)
    jobs = {job.uid: job for job in engine.jobs if job.entry and job.in_scope}
    sources = {item.uid: item for item in scan_folder(engine.root, engine.store.data.get('syntax'))[0]}
    edits = {}
    for draft in drafts:
        job = jobs.get(draft.note_uid)
        if job and job.entry.fields == draft.fields:
            continue
        if not job or job.entry.fields != draft.original_fields:
            raise ValueError('对应 QA 或阅读范围在生成后发生变化，请重新预览。')
        if job.entry.metadata.get('source_uuid'):
            material = sources.get(job.entry.metadata['source_uuid'])
            if draft.source.marked and (not material or material.text != draft.source.text):
                raise ValueError('原始标记材料在生成后发生变化，请重新预览。')
        if set(draft.fields) - {field['name'] for field in job.model['flds']}:
            raise ValueError('草稿字段与当前笔记类型不匹配。')
        if validate:
            validate(draft.fields, job.path)
        replacement = render_entry(job.entry, draft.fields, job.entry.metadata, engine.store.data.get('syntax'))
        edits.setdefault(job.path, []).append((job.entry, replacement))
    writes = []
    for path, replacements in edits.items():
        raw, text = engine.documents[path]
        from .parser import replace_entries
        writes.append((path, raw, engine.encode_document(raw, replace_entries(text, replacements))))
    for path, raw, updated in writes:
        engine.store.write_markdown(path, raw, updated)
    return len(writes)
