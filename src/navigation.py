"""Shared Obsidian companion contracts."""
import json
import re
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID


def vault_for(path):
    path = Path(path).resolve()
    return next((parent for parent in (path, *path.parents) if (parent / '.obsidian').is_dir()), None)


def open_target(path, line=0, needle='', uid='', field=''):
    from aqt.qt import QDesktopServices, QUrl
    path = Path(path).resolve()
    vault = vault_for(path)
    if vault:
        plugins = vault / '.obsidian' / 'community-plugins.json'
        try:
            enabled = json.loads(plugins.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            enabled = []
        if isinstance(enabled, list) and 'fastcm-reader' in enabled:
            query = urlencode(dict(vault=vault.name, file=path.relative_to(vault).as_posix(),
                                   line=line, needle=needle.strip(), uid=uid, field=field))
            if QDesktopServices.openUrl(QUrl('obsidian://fastcm-jump?' + query)):
                return True
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def sidecar_boundary(path, text, syntax=None):
    sidecar = Path(str(path) + '.fastcm-read.json')
    if not sidecar.exists():
        return None
    try:
        mark = json.loads(sidecar.read_text(encoding='utf-8'))
        anchor = mark['paragraph']
        if not isinstance(anchor, str) or not anchor.strip():
            raise ValueError()
        from .parser import outside_code, control, callout_ranges
        prose = set()
        region = comment = False
        cards = iter(callout_ranges(text, syntax))
        card = next(cards, None)
        for offset, row in outside_code(text):
            while card and offset >= card[1]:
                card = next(cards, None)
            if card and offset >= card[0]:
                continue
            marker = control(row, syntax)
            if not comment and marker and marker[0] in {'start', 'legacy_start', 'end'}:
                region = marker[0] != 'end'
            was_comment = comment
            if '<!--' in row or '-->' in row:
                comment = row.rfind('<!--') > row.rfind('-->')
            if not region and not was_comment and not comment and not row.lstrip().startswith('<!--'):
                prose.add(offset)
        pattern = r'(?:\A|(?<=\n))' + re.escape(anchor) + r'(?=\n|\Z)'
        hits = [m for m in re.finditer(pattern, text) if m.start() in prose]
        if len(hits) != 1:
            raise ValueError()
        return generated_end(text, hits[0].end(), syntax)
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError('阅读段落已变化或不唯一，请在 Obsidian 重新标记。') from error


def generated_end(text, boundary, syntax):
    """A draft attached to the last read paragraph belongs to that paragraph."""
    from .parser import callout_marker_rows, control, outside_code
    tail = text[boundary:]
    quoted_markers = dict(callout_marker_rows(tail, syntax))
    end = outside = 0
    inside = generated = False
    for pos, row in outside_code(tail):
        if not inside and tail[outside:pos].strip():
            break
        outside = pos + len(row)
        stripped = row.strip()
        marker = control(row, syntax)
        if inside:
            if marker and marker[0] == 'end':
                if not generated:
                    break
                inside = False
                end = outside
            elif (pos in quoted_markers or stripped.startswith('<!-- fastcm:note ')) and '"source_uuid"' in stripped:
                generated = True
        elif marker and marker[0] in {'start', 'legacy_start'}:
            inside, generated = True, False
        elif stripped and not stripped.startswith('<!-- fastcm:source '):
            break
    return boundary + end


@lru_cache(maxsize=4)
def _request_file(profile, stamp):
    from .storage import Store
    folder = Store(profile).data['settings'].get('folder')
    vault = vault_for(folder) if folder else None
    return (vault, Path(folder).resolve(), vault / '.obsidian/plugins/fastcm-reader/open-note.json') if vault else None


def poll_browser_request():
    from aqt import mw, dialogs
    from .anki_adapter import TAG_PREFIX
    if not mw.col:
        return
    try:
        profile = Path(mw.pm.profileFolder())
        stat = (profile / 'fastcm_md_sync' / 'state.json').stat()
        target = _request_file(profile, (stat.st_mtime_ns, stat.st_size))
        if target is None:
            return
        vault, root, request = target
        if not request.is_file():
            return
        data = json.loads(request.read_text(encoding='utf-8'))
        uid = str(UUID(data['uuid']))
        source = (vault / data['file']).resolve()
        if not source.is_relative_to(root) or not source.is_file() or source.suffix.lower() != '.md':
            return
        if abs(time.time() - data['time'] / 1000) > 30:
            request.unlink(missing_ok=True)
            return
        ids = mw.col.find_notes('tag:' + TAG_PREFIX + uid)
        if len(ids) != 1:
            return
        request.unlink()
        browser = dialogs.open('Browser', mw)
        browser.search_for('nid:' + str(ids[0]))
        browser.activateWindow()
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        return

