"""Locate managed note/source UUIDs inside the chosen Markdown folder."""
from dataclasses import dataclass
from pathlib import Path
import json
import os
import re
from .materials import NOTE_RE, heading_at, read_text, scan_materials
from .scanning import markdown_files
from .callout import unquote
from .parser import callout_ranges, callout_marker_rows, control, outside_code


@dataclass
class Location:
    path: Path
    text: str
    start: int
    end: int
    heading: str
    source_uuid: str = ''
    uid: str = ''
    field: str = ''


def locate(root, uid, syntax=None, source=False):
    if not str(root).strip():
        raise ValueError('请先选择 Markdown 文件夹。')
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError('请先选择存在的 Markdown 文件夹。')
    matches = []
    for path in markdown_files(root):
        _, text = read_text(path)
        if uid not in text:
            continue
        if source:
            # Sources beyond the reading boundary still remain locatable.
            materials = scan_materials(path, syntax, text=text, ignore_boundary=True, validate_ids=False)
            for material in materials:
                if material.uid == uid:
                    matches.append(Location(path, text, material.start, material.end, material.heading))
            last_heading = None
            for pos, line in outside_code(text):
                if re.match(r'^ {0,3}#{1,6}[ \t]+', line):
                    last_heading = (pos, line)
                elif last_heading and line.startswith('<!-- fastcm:chapter '):
                    match = re.fullmatch(r'<!-- fastcm:chapter (\{.*\}) -->\s*', line)
                    if match and json.loads(match[1]).get('uuid') == uid:
                        offset, title = last_heading
                        matches.append(Location(path, text, offset, offset + len(title),
                                                heading_at(text, offset + len(title), syntax)))
                    last_heading = None
                elif line.strip():
                    last_heading = None
            continue
        quoted_markers = dict(callout_marker_rows(text, syntax))
        cards = iter(callout_ranges(text, syntax))
        card = next(cards, None)
        block_start = 0
        for offset, row in outside_code(text):
            while card and offset >= card[1]:
                block_start = card[1]
                card = next(cards, None)
            if card and offset >= card[0]:
                match = NOTE_RE.fullmatch(unquote(quoted_markers.get(offset, '')))
                if match:
                    metadata = json.loads(match[1])
                    if metadata.get('uuid') == uid:
                        names = metadata.get('fields', [])
                        matches.append(Location(path, text, *card, heading_at(text, card[0], syntax),
                                                metadata.get('source_uuid', ''), uid,
                                                metadata.get('callout_body') or (names[1] if len(names) > 1 else 'Back')))
                continue
            marker = control(row, syntax)
            if row.strip() == '---' or marker and marker[0] in {'start', 'legacy_start'}:
                block_start = offset + len(row)
            match = NOTE_RE.fullmatch(row)
            if not match:
                continue
            metadata = json.loads(match[1])
            if metadata.get('uuid') == uid:
                start = block_start
                names = metadata.get('fields', [])
                for field_offset, field_line in outside_code(text[block_start:offset]):
                    if any(field_line.startswith(name + ':') or field_line.startswith(name + '：') for name in names):
                        start = block_start + field_offset
                        break
                matches.append(Location(path, text, start, offset + len(row), heading_at(text, start, syntax),
                                        metadata.get('source_uuid', ''), uid,
                                        next((n for n in names if n.casefold() in {'answer', 'back', '答案', '答え'}),
                                             names[1] if len(names) > 1 else next(iter(names), ''))))
    return matches
