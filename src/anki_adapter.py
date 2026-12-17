"""Public Anki collection APIs. All calls run on Anki's main thread."""
from __future__ import annotations

from pathlib import Path
import re
from urllib.parse import unquote, urlsplit
from .formatting import to_html, to_markdown

TAG_PREFIX = 'fastcm_md::id::'


class AnkiAdapter:
    def __init__(self, collection):
        self.col = collection

    def models(self):
        return [self.col.models.get(item.id) for item in self.col.models.all_names_and_ids()]

    def model(self, model_id=None, name=None):
        return self.col.models.get(int(model_id)) if model_id else self.col.models.by_name(name)

    def find(self, uid, note_id=None):
        ids = self.col.find_notes('tag:' + TAG_PREFIX + uid)
        if len(ids) > 1:
            raise ValueError('Anki 中有重复关联标识：' + uid)
        if ids:
            return self.read(ids[0])
        if note_id:
            try:
                return self.read(int(note_id))
            except Exception as error:
                from anki.errors import NotFoundError
                if not isinstance(error, NotFoundError):
                    raise
        return None

    def read(self, nid):
        note = self.col.get_note(nid)
        cards = note.cards()
        deck_ids = {card.odid or card.did for card in cards}
        if len(deck_ids) > 1:
            raise ValueError('同一笔记的卡片位于多个牌组，请先统一牌组：' + str(nid))
        deck = self.col.decks.name(next(iter(deck_ids))) if deck_ids else ''
        return {'nid': note.id, 'mid': note.mid, 'html': dict(note.items()),
                'deck': deck, 'tags': sorted(tag for tag in note.tags if not tag.startswith(TAG_PREFIX))}

    def render(self, value: str, document: Path):
        html = to_html(value)
        def image(match):
            source = match[2]
            if urlsplit(source).scheme or source.startswith('//') or source.startswith('data:'):
                return match[0]
            local = (document.parent / unquote(source)).resolve()
            if not local.is_file():
                # Existing Anki media filenames can also be written directly in Markdown.
                local = Path(self.col.media.dir()) / unquote(source)
            if not local.is_file():
                raise ValueError('找不到图片资源：' + source)
            name = self.col.media.add_file(str(local))
            return match[1] + name + match[3]
        return re.sub(r'(<img\b[^>]*?\bsrc=[\x22\x27])([^\x22\x27]+)([\x22\x27])', image, html)

    def markdown(self, html: str, document: Path):
        def image(match):
            source = match[2]
            if urlsplit(source).scheme or source.startswith('//'):
                return match[0]
            local = Path(self.col.media.dir()) / unquote(source)
            if not local.is_file():
                return match[0]
            from .storage import atomic_write
            import hashlib
            payload = local.read_bytes()
            name = hashlib.sha256(payload).hexdigest()[:16] + local.suffix
            target = document.parent / '.fastcm-assets' / name
            if not target.exists():
                atomic_write(target, payload)
            return match[1] + '.fastcm-assets/' + name + match[3]
        html = re.sub(r'(<img\b[^>]*?\bsrc=[\x22\x27])([^\x22\x27]+)([\x22\x27])', image, html)
        return to_markdown(html)

    def validate_fields(self, model, fields, nid=None):
        from anki.notes import NoteFieldsCheckResult
        note = self.col.get_note(nid) if nid else self.col.new_note(model)
        for name, value in fields.items():
            note[name] = value
        state = note.fields_check()
        if state == NoteFieldsCheckResult.EMPTY:
            raise ValueError('Anki 要求首字段包含有效内容，其他字段可以留空。')
        if state in {NoteFieldsCheckResult.MISSING_CLOZE, NoteFieldsCheckResult.NOTETYPE_NOT_CLOZE}:
            raise ValueError('请核对填空内容与笔记类型是否匹配。')

    def put(self, uid, model, fields, deck, tags, nid=None, remove_empty=False):
        if any(tag.startswith(TAG_PREFIX) for tag in tags):
            raise ValueError('fastcm_md::id:: 标签由插件维护，请使用其他标签名。')
        did = self.col.decks.id(deck)
        note = self.col.get_note(nid) if nid else self.col.new_note(model)
        if note.mid != model['id']:
            raise ValueError('笔记类型发生变化，请先处理字段映射。')
        if model.get('type') == 1:
            from .cloze import NATIVE
            combined = {**dict(note.items()), **fields}
            if not any(NATIVE.search(value) for value in combined.values()):
                raise ValueError('填空笔记必须保留至少一个有效填空。')
        if nid:
            cards = note.cards()
            if any(card.odid for card in cards):
                if any(self.col.decks.name(card.odid) != deck for card in cards if card.odid):
                    raise ValueError('卡片正在筛选牌组中，请移出筛选牌组后再更改目标牌组。')
        for name, html in fields.items():
            note[name] = html
        note.tags = sorted(set(tags) | {TAG_PREFIX + uid})
        if nid:
            self.col.update_note(note)
            if cards and not any(card.odid for card in cards):
                self.col.set_deck([card.id for card in cards], did)
        else:
            self.col.add_note(note, did)
        if remove_empty and model.get('type') == 1:
            report = self.col.get_empty_cards()
            for item in report.notes:
                if item.note_id == note.id and not item.will_delete_note:
                    self.col.remove_cards_and_orphaned_notes(list(item.card_ids))
        return self.read(note.id)

    def delete(self, nid):
        self.col.remove_notes([nid])

    def detach(self, uid, nid):
        note = self.col.get_note(nid)
        note.tags = [tag for tag in note.tags if tag != TAG_PREFIX + uid]
        self.col.update_note(note)
