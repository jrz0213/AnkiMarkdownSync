"""Stable highlight-to-cloze numbering and Markdown round trips."""
from copy import deepcopy
from difflib import SequenceMatcher
import re
import uuid
from .parser import outside_code

NATIVE = re.compile(r'\{\{c([1-9]\d*)::((?:(?!\{\{)[\s\S])*?)\}\}')


def enabled(config):
    value = config.get('highlight_to_cloze', False)
    if isinstance(value, bool):
        return value
    if str(value).lower() not in {'true', 'false', '1', '0', 'on', 'off'}:
        raise ValueError('highlight_to_cloze 需要填写 true 或 false。')
    return str(value).lower() in {'true', '1', 'on'}


def code_mask(text):
    mask = list(' ' * len(text))
    for offset, line in outside_code(text):
        mask[offset:offset + len(line)] = line
    result = ''.join(mask)
    return re.sub(r'(`+)[^\n]*?\1', lambda match: ' ' * len(match[0]), result)


def highlight_spans(text, marker):
    masked = code_mask(text)
    masked = NATIVE.sub(lambda match: ' ' * len(match[0]), masked)
    pattern = r'(?<!\\)' + re.escape(marker) + r'([\s\S]+?)(?<!\\)' + re.escape(marker)
    return [(match.start(), match.end(), text[match.start(1):match.end(1)])
            for match in re.finditer(pattern, masked) if match[1].strip()]


def encode(fields, config, metadata, model):
    old = deepcopy(metadata.get('cloze', {}))
    if not enabled(config):
        return dict(fields), old
    if model.get('type') != 1:
        raise ValueError('高亮转填空需要选择 Anki 的填空笔记类型。')
    field = config.get('cloze_field', '')
    if field not in {item['name'] for item in model['flds']}:
        raise ValueError('请选择或填写有效的填空字段 cloze_field。')
    if not any(re.search(r'\{\{[^{}]*\bcloze:' + re.escape(field) + r'\s*\}\}', template.get('qfmt', ''))
               for template in model.get('tmpls', [])):
        raise ValueError('所选填空字段需要在卡片正面模板中使用 {{cloze:字段名}}。')
    mode = config.get('cloze_mode', 'separate')
    if mode not in {'separate', 'same'}:
        raise ValueError('cloze_mode 需要填写 separate 或 same。')
    marker = config.get('highlight_marker', '==')
    if not isinstance(marker, str) or not marker or any(char.isspace() or char in '`<>{}' for char in marker):
        raise ValueError('高亮标记不能包含空白、反引号、尖括号或花括号。')
    source = fields.get(field, '')
    found = highlight_spans(source, marker)
    previous = [slot for slot in old.get('slots', []) if slot['field'] == field]
    slots = [None] * len(found)
    # Match moved unique highlights before matching replacements by position.
    old_texts = [slot['text'] for slot in previous]
    new_texts = [item[2] for item in found]
    used_previous = set()
    for index, content in enumerate(new_texts):
        if old_texts.count(content) == new_texts.count(content) == 1:
            old_index = old_texts.index(content)
            slots[index] = deepcopy(previous[old_index])
            used_previous.add(old_index)
    matcher = SequenceMatcher(a=[slot['text'] for slot in previous], b=[item[2] for item in found], autojunk=False)
    for operation, a_start, a_end, b_start, b_end in matcher.get_opcodes():
        if operation == 'equal' or operation == 'replace' and a_end - a_start == b_end - b_start:
            for a_index, b_index in zip(range(a_start, a_end), range(b_start, b_end)):
                if slots[b_index] is None and a_index not in used_previous:
                    slots[b_index] = deepcopy(previous[a_index])
                    used_previous.add(a_index)
    native_numbers = [int(match[1]) for match in NATIVE.finditer(code_mask(source))]
    next_number = max([old.get('next', 1), *[slot['number'] + 1 for slot in old.get('slots', [])],
                       *[number + 1 for number in native_numbers]])
    group = min([slot['number'] for slot in slots if slot] or [next_number])
    for index, (_, _, text) in enumerate(found):
        slot = slots[index]
        if slot is None:
            number = group if mode == 'same' else next_number
            slots[index] = {'id': str(uuid.uuid4()), 'number': number, 'field': field, 'text': text}
            next_number = max(next_number, number + 1)
        else:
            slot['text'] = text
            if mode == 'same':
                slot['number'] = group
    # Switching from a grouped card to separate cards needs new numbers for duplicates.
    used = set()
    if mode == 'separate':
        for slot in slots:
            if slot['number'] in used:
                slot['number'] = next_number
                next_number += 1
            used.add(slot['number'])
    rendered = dict(fields)
    for (start, end, content), slot in reversed(list(zip(found, slots))):
        source = source[:start] + '{{c' + str(slot['number']) + '::' + content + '}}' + source[end:]
    rendered[field] = source
    if not list(NATIVE.finditer(code_mask(source))):
        raise ValueError('填空字段中没有可生成卡片的高亮或 Anki 填空。')
    return rendered, {'slots': slots, 'next': next_number, 'mode': mode, 'marker': marker, 'field': field}


def decode(source, field, config, metadata):
    if not enabled(config):
        return source
    state = metadata.get('cloze', {})
    marker = state.get('marker', config.get('highlight_marker', '=='))
    counts = {}
    for slot in state.get('slots', []):
        if slot['field'] == field:
            counts[slot['number']] = counts.get(slot['number'], 0) + 1
    edits = []
    for match in NATIVE.finditer(code_mask(source)):
        number = int(match[1])
        content = source[match.start(2):match.end(2)]
        if counts.get(number, 0) and '::' not in content and marker not in content:
            counts[number] -= 1
            edits.append((match.start(), match.end(), marker + content + marker))
    for start, end, replacement in reversed(edits):
        source = source[:start] + replacement + source[end:]
    return source
