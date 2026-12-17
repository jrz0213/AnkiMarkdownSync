"""Three-way, per-field synchronization using durable Markdown/HTML baselines."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import os
import hashlib
from itertools import chain
from .parser import parse, render_entry, replace_entries, read_boundary, outside_code, escape_value
from .callout import unquote
from .parser import callout_marker_rows
from . import cloze
import json
import re


class SchemaChanged(ValueError):
    def __init__(self, mid, old_fields, new_fields):
        self.mid = mid
        self.old_fields = old_fields
        self.new_fields = new_fields
        self.changes = [self]
        super().__init__('字段名称发生变化，需要确认对应关系。')


@dataclass
class Job:
    uid: str
    path: Path
    entry: object
    model: dict
    record: dict
    current: dict | None
    md: dict
    html: dict
    deck: str
    tags: list[str]
    status: str
    conflicts: list[str]
    cloze_data: dict = field(default_factory=dict)
    missing_fields: list = field(default_factory=list)
    in_scope: bool = True
    removed_clozes: list = field(default_factory=list)
    missing_file: bool = False


def source_config(entry, record):
    configured = {'deck': entry.config.get('deck', '').strip(),
                  'tags': sorted(set(entry.config.get('tags', '').split()))}
    result = {}
    for key, value in configured.items():
        previous = record.get('block_config', {}).get(key, value)
        result[key] = value if value != previous else entry.metadata.get(key, value)
    if not isinstance(result['deck'], str) or not result['deck'].strip():
        raise ValueError('请指定有效的目标牌组。')
    if not isinstance(result['tags'], list) or any(not isinstance(tag, str) for tag in result['tags']):
        raise ValueError('笔记标签元数据必须是字符串列表。')
    return result


class Engine:
    def __init__(self, adapter, store):
        self.adapter = adapter
        self.store = store
        self.documents = {}
        self.root = None
        self.jobs = []
        self.unclaimed_ids = {}

    def resolve_model(self, config, metadata):
        record = self.store.data['notes'].get(metadata.get('uuid'), {})
        mid = record.get('mid') or metadata.get('mid') or config.get('mid')
        model = self.adapter.model(model_id=mid) if mid else self.adapter.model(name=config.get('note_type', ''))
        if not model:
            raise ValueError('找不到笔记类型：' + config.get('note_type', ''))
        return model

    def field_names(self, config, metadata):
        model = self.resolve_model(config, metadata)
        record = self.store.data['notes'].get(metadata.get('uuid'), {})
        return [item['name'] for item in model['flds']] + record.get('model_fields', [])

    def recover_legacy_uid(self, path, entry, identity):
        pending = self.store.data.get('pending_uids', {})
        if identity in pending:
            return pending[identity]
        candidates = {uid for key, uid in pending.items() if key.rsplit(':', 2)[0] == str(path)}
        live = [self.adapter.find(uid) for uid in candidates]
        if not any(live):
            return entry.uid
        model = self.resolve_model(entry.config, {})
        rendered = {name: self.adapter.render(value, path) for name, value in entry.fields.items()}
        matches = [uid for uid in candidates if (note := self.adapter.find(uid))
                   and note['mid'] == model['id'] and all(note['html'].get(name) == value for name, value in rendered.items())]
        if len(matches) != 1:
            raise ValueError('检测到旧版未完成写入的笔记，无法唯一恢复关联。请保留文件并核对对应笔记，未创建新笔记。')
        return matches[0]

    def scan(self, folder, defaults):
        self.defaults = dict(defaults)
        if not str(folder).strip():
            raise ValueError('请选择 Markdown 文件夹。')
        root = Path(folder).expanduser().resolve()
        if not root.is_dir():
            raise ValueError('请选择存在的 Markdown 文件夹。')
        self.store.prepare_project(root)
        self.root = root
        self.documents = {}
        self.jobs = []
        seen = set()
        capped = set()
        unread = {}
        syntax = self.store.data.get('syntax', {})
        entries = []
        occurrences = {}
        active_unclaimed = {}
        from .scanning import PathRules, markdown_files, compile_filters
        filters = self.store.data.get('settings', {})
        filtered = any(compile_filters(filters))
        rules = PathRules(filters, self.store.data.get('profiles', {}))
        for path in markdown_files(root, filters, rules=rules):
            raw = path.read_bytes()
            text = raw.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
            try:
                boundary = read_boundary(text, syntax, path)
                if boundary is not None:
                    capped.add(path)
                    marker_lines = ((offset, unquote(line)) for offset, line in callout_marker_rows(text, syntax))
                    for offset, line in chain(outside_code(text), marker_lines):
                        if offset <= boundary:
                            continue
                        match = re.fullmatch(r'\s*<!--\s*fastcm:note\s+(\{[^\n]*\})\s*-->\s*', line)
                        if match:
                            try:
                                metadata = json.loads(match[1])
                                if isinstance(metadata, dict) and isinstance(metadata.get('uuid'), str):
                                    if metadata['uuid'] in unread:
                                        raise ValueError('未读区域有重复 UUID：' + metadata['uuid'])
                                    unread[metadata['uuid']] = path
                            except json.JSONDecodeError:
                                pass
                file_defaults = rules.defaults(defaults, path.relative_to(root).as_posix())
                parsed = parse(text, [], file_defaults, self.field_names,
                               self.store.data.get('profiles', {}), syntax, path=path)
            except ValueError as error:
                raise ValueError(str(path.relative_to(root)) + '：' + str(error)) from error
            if parsed:
                self.documents[path] = (raw, text)
            for entry in parsed:
                identity = str(path) + ':' + hashlib.sha256(raw).hexdigest() + ':' + str(entry.start)
                if not entry.metadata:
                    entry.uid = self.recover_legacy_uid(path, entry, identity)
                    signature = str(path) + ':' + json.dumps([entry.fields, entry.config], ensure_ascii=False, sort_keys=True)
                    occurrence = occurrences.get(signature, 0)
                    occurrences[signature] = occurrence + 1
                    cache_key = (signature, occurrence)
                    entry.uid = self.unclaimed_ids.get(cache_key, entry.uid)
                    active_unclaimed[cache_key] = entry.uid
                if entry.uid in seen:
                    raise ValueError('文件中有重复 UUID，请删除复制笔记的标识后重新扫描：' + entry.uid)
                seen.add(entry.uid)
                entries.append((path, entry))
        if seen.intersection(unread):
            raise ValueError('已读和未读区域存在重复 UUID，请删除复制笔记的标识。')
        schema_changes = {}
        for path, entry in entries:
            try:
                self.jobs.append(self.prepare(path, entry))
            except SchemaChanged as error:
                schema_changes[error.mid] = error
        if schema_changes:
            error = next(iter(schema_changes.values()))
            error.changes = list(schema_changes.values())
            raise error
        for uid, record in self.store.data['notes'].items():
            if record['root'] != str(root) or uid in seen:
                continue
            relative = Path(record['path']).relative_to(root).as_posix()
            if filtered or rules.ignored(relative) or Path(record['path']) in capped or uid in unread:
                self.jobs.append(Job(uid, unread.get(uid, Path(record['path'])), None, {}, record, None, {}, {}, '', [],
                                     '过滤范围外或位置待确认' if filtered else '阅读范围外或位置待确认', [], in_scope=False))
                continue
            current = self.adapter.find(uid, record['nid'])
            source = Path(record['path'])
            missing_file = not source.is_file()
            self.jobs.append(Job(uid, source, None, {}, record, current, {}, {}, '', [],
                                 '来源文件缺失，保留关联' if missing_file else 'MD 中已移除，等待处理',
                                 [] if missing_file else ['删除或解除关联'], missing_file=missing_file))
        self.unclaimed_ids = active_unclaimed
        return self.jobs

    def prepare(self, path, entry):
        record = self.store.data['notes'].get(entry.uid, {})
        model_name = entry.config.get('note_type', '')
        mid = record.get('mid') or entry.metadata.get('mid')
        model = self.resolve_model(entry.config, entry.metadata)
        if not model:
            raise ValueError(path.name + '：找不到笔记类型 ' + model_name)
        if record and model_name != record.get('block_config', {}).get('note_type', model_name):
            requested = self.adapter.model(name=model_name)
            if not requested or requested['id'] != model['id']:
                raise ValueError('已关联笔记不能直接更换笔记类型，请先在 Anki 中更改笔记类型并确认字段对应。')
        current = self.adapter.find(entry.uid, record.get('nid'))
        if current and current['mid'] != model['id']:
            raise ValueError('Anki 笔记类型已改变，请在同步记录中解除关联后重新关联。')
        model_fields = [item['name'] for item in model['flds']]
        old_fields = record.get('model_fields', entry.metadata.get('fields', model_fields))
        mapping = self.store.data['mappings'].get(str(model['id']), {})
        missing = [name for name in entry.fields if name not in model_fields]
        if any(mapping.get(name) not in model_fields for name in missing):
            raise SchemaChanged(model['id'], list(dict.fromkeys(old_fields + missing)), model_fields)
        old_cloze_field = entry.config.get('cloze_field')
        if old_cloze_field and old_cloze_field not in model_fields and mapping.get(old_cloze_field) in model_fields:
            entry.config['cloze_field'] = mapping[old_cloze_field]
        if entry.format == 'callout':
            for container in (entry.config, entry.metadata):
                for key in ('callout_title', 'callout_body'):
                    name = container.get(key)
                    if name in mapping and name not in model_fields:
                        container[key] = mapping[name]
        cloze_state = entry.metadata.get('cloze', {})
        for slot in cloze_state.get('slots', []):
            if slot['field'] not in model_fields and mapping.get(slot['field']) in model_fields:
                slot['field'] = mapping[slot['field']]
        fields = {mapping.get(name, name) if name not in model_fields else name: value
                  for name, value in entry.fields.items()}
        if len(fields) != len(entry.fields):
            raise ValueError('两个旧字段指向同一个新字段，请重新设置字段映射。')
        if not any(value.strip() for value in fields.values()):
            raise ValueError(path.name + '：问答内容为空，请先填写字段内容。')
        base_md = {mapping.get(name, name) if name not in model_fields else name: value
                   for name, value in record.get('md', {}).items()}
        base_html = {mapping.get(name, name) if name not in model_fields else name: value
                     for name, value in record.get('html', {}).items()}
        # Rendering imports referenced media but does not modify notes or source documents.
        review_fields = dict(fields)
        cloze_field = entry.config.get('cloze_field')
        if cloze.enabled(entry.config) and cloze_field not in review_fields and cloze_field in base_md:
            review_fields[cloze_field] = base_md[cloze_field]
        encoded, cloze_data = cloze.encode(review_fields, entry.config, entry.metadata, model)
        encoded = {name: value for name, value in encoded.items() if name in fields}
        rendered = {name: self.adapter.render(value, path) for name, value in encoded.items()}
        merged_md, merged_html = dict(fields), dict(rendered)
        conflicts = []
        changed_md = False
        changed_anki = False
        transform_defaults = {'highlight_to_cloze': False, 'cloze_mode': 'separate',
                              'cloze_field': '', 'highlight_marker': '=='}
        transforms = {key: entry.config.get(key, value) for key, value in transform_defaults.items()}
        transform_changed = bool(record) and transforms != record.get('transform_config', transform_defaults)
        for name, value in fields.items():
            if not current:
                continue
            live = current['html'][name]
            if not record:
                if live != rendered[name]:
                    conflicts.append(name)
                continue
            md_changed = value != base_md.get(name, '') or transform_changed
            anki_changed = live != base_html.get(name, '')
            changed_md |= md_changed
            changed_anki |= anki_changed
            if md_changed and anki_changed and rendered[name] != live:
                conflicts.append(name)
            elif not md_changed:
                merged_html[name] = live
                if anki_changed:
                    merged_md[name] = cloze.decode(self.adapter.markdown(live, path), name, entry.config,
                                                   {'cloze': cloze_data})
        if entry.format == 'callout' and current and record:
            # Optional fields need no label in Markdown until they acquire a value.
            for name in model_fields:
                if name not in fields and name not in base_md and current['html'][name]:
                    merged_html[name] = current['html'][name]
                    merged_md[name] = self.adapter.markdown(current['html'][name], path)
                    changed_anki = True
        missing_fields = [name for name in base_md if name not in fields and name in model_fields]
        for name in missing_fields:
            conflicts.append('MD 缺少字段：' + name)
            merged_md[name] = ''
            merged_html[name] = ''
        review_fields = dict(merged_md)
        if cloze.enabled(entry.config) and cloze_field in missing_fields:
            review_fields[cloze_field] = base_md[cloze_field]
        _, cloze_data = cloze.encode(review_fields, entry.config, {'cloze': cloze_data}, model)
        removed_clozes = []
        if current and cloze.enabled(entry.config):
            retained_numbers = {int(match[1]) for value in merged_html.values() for match in cloze.NATIVE.finditer(value)}
            live_numbers = {int(match[1]) for value in current['html'].values() for match in cloze.NATIVE.finditer(value)}
            owned_numbers = {slot['number'] for slot in entry.metadata.get('cloze', {}).get('slots', [])}
            removed_clozes = sorted(owned_numbers.intersection(live_numbers) - retained_numbers)
            if removed_clozes:
                conflicts.append('将移除填空卡：' + '、'.join('c' + str(number) for number in removed_clozes))
        configured = source_config(entry, record)
        deck, tags = configured['deck'], configured['tags']
        for key, effective in configured.items():
            if current and record:
                md_changed = effective != record.get(key)
                anki_changed = current[key] != record.get(key)
                changed_md |= md_changed
                changed_anki |= anki_changed
                if md_changed and anki_changed and effective != current[key]:
                    conflicts.append(('元数据：' + key) if key in fields else key)
                elif anki_changed:
                    effective = current[key]
            if key == 'deck':
                deck = effective
            else:
                tags = effective
        if record and not current:
            status = 'Anki 中已删除，等待处理'
            conflicts.append('Anki 笔记已删除')
        elif not current:
            status = '新增到 Anki'
        elif conflicts:
            status = '双方修改，需要选择'
        elif changed_md and changed_anki:
            status = '合并双方不同字段的修改'
        elif changed_md:
            status = 'MD → Anki'
        elif changed_anki:
            status = 'Anki → MD'
        elif not record:
            status = '恢复同步关联'
        elif (not entry.metadata or model_fields != old_fields or model['name'] != entry.metadata.get('note_type')
              or record.get('path') != str(path) or record.get('root') != str(self.root)):
            status = '更新关联信息'
        else:
            status = '已同步'
        return Job(entry.uid, path, entry, model, record, current, merged_md, merged_html,
                   deck, tags, status, conflicts, cloze_data, missing_fields, removed_clozes=removed_clozes)

    def claim_new_entries(self, decisions):
        edits = {}
        for job in self.jobs:
            choice = decisions.get(job.uid, 'auto')
            defer_all = isinstance(choice, dict) and all(choice.get(k, 'skip') == 'skip' for k in job.conflicts)
            if (not job.in_scope or not job.entry or job.entry.metadata or choice == 'skip' or defer_all
                    or choice == 'auto' and job.conflicts):
                continue
            metadata = {'uuid': job.uid, 'mid': job.model['id'], 'note_type': job.model['name'],
                        'fields': [item['name'] for item in job.model['flds']]}
            payload = self.documents[job.path][1][job.entry.start:job.entry.end]
            marker = '<!-- fastcm:note ' + json.dumps(metadata, ensure_ascii=False) + ' -->'
            if job.entry.format == 'callout':
                replacement = render_entry(job.entry, job.entry.fields, metadata, self.store.data.get('syntax'))
            else:
                replacement = payload.rstrip() + '\n\n' + marker + '\n\n'
            edits.setdefault(job.path, []).append((job.entry, replacement))
        for path, replacements in edits.items():
            original, text = self.documents[path]
            updated = replace_entries(text, replacements)
            self.store.write_markdown(path, original, self.encode_document(original, updated))
        return bool(edits)

    @staticmethod
    def encode_document(original, text):
        newline = '\r\n' if b'\r\n' in original else '\n'
        return text.replace('\n', newline).encode('utf-8-sig' if original.startswith(b'\xef\xbb\xbf') else 'utf-8')

    @staticmethod
    def review_items(jobs):
        """Identify QA units independently of prose, heading text and byte offsets."""
        items = {}
        unclaimed = {}
        for job in jobs:
            path = str(job.path)
            if job.entry and not job.entry.metadata:
                index = unclaimed.get(path, 0)
                unclaimed[path] = index + 1
                key = (path, 'new', index)
            else:
                key = (path, 'linked', job.uid)
            entry = job.entry
            values = {'fields': entry.fields if entry else None, 'config': entry.config if entry else None,
                      'metadata': entry.metadata if entry else None, 'model': job.model,
                      'anki': job.current, 'in_scope': job.in_scope, 'missing_file': job.missing_file}
            items[key] = (job, values)
        return items

    def refresh_after_prose_edits(self):
        # A new file can introduce a duplicate UUID, and a sidecar can change
        # the read boundary even if every previously reviewed MD is untouched.
        refreshed = Engine(self.adapter, self.store)
        refreshed.scan(self.root, self.defaults)
        old = self.review_items(self.jobs)
        new = self.review_items(refreshed.jobs)
        if any(old[key][1]['anki'] != new[key][1]['anki'] for key in old.keys() & new.keys()):
            raise ValueError('Anki 内容在核对后发生变化，请重新扫描。')
        if old.keys() != new.keys() or any(old[key][1] != new[key][1] for key in old):
            raise ValueError('文件发生变化，QA、同步配置、阅读范围或对应 Anki 笔记已改变，请重新扫描。')
        for key, (job, _) in new.items():
            # New QA blocks do not have persisted UUIDs yet. Preserve review choices.
            job.uid = old[key][0].uid
            if job.entry:
                job.entry.uid = job.uid
        self.jobs = refreshed.jobs
        self.documents = refreshed.documents

    def apply(self, decisions):
        """Decisions map UUID to auto/md/anki/delete_anki/remove_md/unlink/skip."""
        self.refresh_after_prose_edits()
        for job in self.jobs:
            if job.in_scope and decisions.get(job.uid) in ('delete_anki', 'unlink') and (job.entry or job.missing_file):
                raise ValueError('来源文件或关联已改变，请重新扫描。')
        if self.claim_new_entries(decisions):
            # Identical unlinked QA share a signature. Once some gain UUID markers,
            # compact the remaining occurrences without reusing a claimed UUID.
            remaining = {}
            offsets = {}
            for (signature, _), uid in self.unclaimed_ids.items():
                if decisions.get(uid) == 'skip':
                    index = offsets.get(signature, 0)
                    remaining[signature, index] = uid
                    offsets[signature] = index + 1
            reviewed = {job.uid: job.current for job in self.jobs}
            self.unclaimed_ids = remaining
            self.scan(self.root, self.defaults)
            if any(job.uid not in reviewed or reviewed[job.uid] != job.current for job in self.jobs):
                raise ValueError('建立关联期间出现新笔记或 Anki 内容变化，请重新核对。')
            decisions = dict(decisions)
            for job in self.jobs:
                if job.entry and not job.entry.metadata:
                    decisions[job.uid] = 'skip'
        pending = self.store.data.setdefault('pending_uids', {})
        edits = {}
        next_records = {}
        count = 0
        for job in self.jobs:
            choice = decisions.get(job.uid, 'auto')
            if not job.in_scope or job.missing_file or choice == 'skip' or job.status == '已同步':
                continue
            if choice == 'auto' and job.conflicts:
                continue
            # Prevent a preview from overwriting a subsequent edit in Anki.
            live = self.adapter.find(job.uid, job.record.get('nid'))
            if live != job.current:
                raise ValueError('Anki 内容在核对后发生变化，请重新扫描。')
            if choice == 'delete_anki':
                if live:
                    self.adapter.delete(live['nid'])
                self.store.data['notes'].pop(job.uid, None)
                self.store.save()
                count += 1
                continue
            if choice == 'unlink':
                if job.entry:
                    raise ValueError('请先从 MD 删除该笔记的整个区块，再解除关联。')
                if live:
                    self.adapter.detach(job.uid, live['nid'])
                self.store.data['notes'].pop(job.uid, None)
                self.store.save()
                count += 1
                continue
            if not job.entry:
                continue
            if choice == 'remove_md':
                if live:
                    raise ValueError('Anki 笔记仍然存在，请先选择冲突处理方式。')
                edits.setdefault(job.path, []).append((job.entry, '\n\n' + job.entry.prefix + '\n\n'))
                next_records[job.uid] = None
                count += 1
                continue
            fields, html = dict(job.md), dict(job.html)
            deck, tags = job.deck, job.tags
            # Start from the three-way merge. Only override fields named in
            # the conflict list; unrelated edits on either side survive.
            sides = choice if isinstance(choice, dict) else dict.fromkeys(job.conflicts, choice)
            defer = set()
            deferred_fields = set()
            remove_empty = False
            for conflict in job.conflicts:
                side = sides.get(conflict, 'skip')
                if side not in ('md', 'anki', 'skip', 'clear_missing', 'restore_missing'):
                    raise ValueError('未知的字段处理方式。')
                if conflict == 'Anki 笔记已删除':
                    continue
                name = conflict.removeprefix('MD 缺少字段：')
                if conflict.startswith('将移除填空卡：'):
                    name = job.entry.config['cloze_field']
                    remove_empty = side == 'md'
                elif (conflict in ('deck', 'tags') and conflict not in fields) or conflict in ('元数据：deck', '元数据：tags'):
                    conflict = conflict.removeprefix('元数据：')
                    if side == 'skip':
                        defer.add(conflict)
                    if side != 'md':
                        if conflict == 'deck':
                            deck = live['deck']
                        else:
                            tags = live['tags']
                    continue
                if side == 'skip':
                    defer.add(conflict)
                    deferred_fields.add(name)
                    html.pop(name, None)
                    if name in job.missing_fields:
                        fields.pop(name, None)
                elif side in ('anki', 'restore_missing'):
                    value = live['html'][name]
                    html[name] = value
                    fields[name] = cloze.decode(self.adapter.markdown(value, job.path), name,
                                                job.entry.config, job.entry.metadata)
                # For an MD choice the merge already contains the MD version.
            if isinstance(choice, dict) and all(sides.get(key, 'skip') == 'skip' for key in job.conflicts):
                continue
            _, job.cloze_data = cloze.encode(fields, job.entry.config, job.entry.metadata, job.model)
            desired = {'html': {**(live['html'] if live else {}), **html}, 'deck': deck, 'tags': tags}
            if not live or any(desired[key] != live[key] for key in desired):
                live = self.adapter.put(job.uid, job.model, html, deck, tags, live['nid'] if live else None,
                                        remove_empty=remove_empty)
            metadata = {'uuid': job.uid, 'nid': live['nid'], 'mid': live['mid'],
                        'note_type': job.model['name'], 'fields': [field['name'] for field in job.model['flds']],
                        'deck': deck, 'tags': tags}
            for key in ('deck', 'tags'):
                if key in defer:
                    metadata[key] = source_config(job.entry, job.record)[key]
            if job.entry.metadata.get('source_uuid'):
                metadata['source_uuid'] = job.entry.metadata['source_uuid']
            if job.cloze_data:
                metadata['cloze'] = job.cloze_data
            if job.entry.format != 'callout':
                fields = {name: escape_value(value, metadata['fields'], self.store.data.get('syntax'))
                          for name, value in fields.items()}
            replacement = render_entry(job.entry, fields, metadata, self.store.data.get('syntax'))
            edits.setdefault(job.path, []).append((job.entry, replacement))
            block_config = dict(job.entry.config)
            block_config['tags'] = sorted(set(block_config.get('tags', '').split()))
            next_records[job.uid] = {
                'root': str(self.root), 'path': str(job.path), 'nid': live['nid'], 'mid': live['mid'],
                'model_fields': metadata['fields'], 'md': fields, 'html': html,
                'deck': deck, 'tags': tags, 'block_config': block_config,
                'source_uuid': job.entry.metadata.get('source_uuid', ''),
                'transform_config': {key: job.entry.config.get(key, value) for key, value in
                                     {'highlight_to_cloze': False, 'cloze_mode': 'separate',
                                      'cloze_field': '', 'highlight_marker': '=='}.items()},
            }
            # Unresolved fields keep their previous common ancestor even when
            # another field of the same note has been committed.
            record = next_records[job.uid]
            for name in deferred_fields:
                for key in ('md', 'html'):
                    if name in job.record.get(key, {}):
                        record[key][name] = job.record[key][name]
                    else:
                        record[key].pop(name, None)
            for key in ('deck', 'tags'):
                if key in defer:
                    record[key] = job.record[key]
            count += 1
        for path, replacements in edits.items():
            original, text = self.documents[path]
            updated = replace_entries(text, replacements)
            payload = self.encode_document(original, updated)
            self.store.write_markdown(path, original, payload)
            for entry, _ in replacements:
                record = next_records[entry.uid]
                if record is None:
                    self.store.data['notes'].pop(entry.uid, None)
                else:
                    self.store.data['notes'][entry.uid] = record
            # Commit baselines only after the corresponding Markdown write succeeds.
            self.store.save()
        committed = set(next_records)
        self.store.data['pending_uids'] = {key: uid for key, uid in pending.items() if uid not in committed}
        self.store.save()
        return count
