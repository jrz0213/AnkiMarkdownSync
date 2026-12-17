"""Durable sync baselines and compare-before-write Markdown updates."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
from uuid import UUID, uuid4


def atomic_write(path: Path, content: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Store:
    def __init__(self, profile: Path):
        self.root = profile / 'fastcm_md_sync'
        self.path = self.root / 'state.json'
        self.data = {'version': 2, 'notes': {}, 'settings': {}, 'mappings': {}, 'projects': {}}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding='utf-8'))
            if self.data.get('version') not in (1, 2) or not isinstance(self.data.get('notes'), dict):
                raise ValueError('同步记录无法读取，请保留文件并检查 state.json。')
            self.data.setdefault('projects', {})
            for record in self.data['notes'].values():
                if 'project' in record:
                    root = Path(self.data['projects'][record.pop('project')])
                    relative = Path(record['path'])
                    if relative.anchor or '..' in relative.parts:
                        raise ValueError('同步记录包含项目外路径。')
                    record.update(root=str(root), path=str(root / relative))
            self.data['version'] = 2

    def prepare_project(self, root):
        root = Path(root).resolve()
        marker = root / '.fastcm-project'
        projects = self.data['projects']
        if not marker.exists():
            return
        try:
            project = str(UUID(marker.read_text(encoding='ascii').strip()))
        except (ValueError, UnicodeError) as error:
            raise ValueError('项目标记无效：' + str(marker)) from error
        old = projects.get(project)
        if old and Path(old) != root:
            if Path(old).is_dir():
                raise ValueError('此文件夹是现有项目的副本，请核对两个位置：' + old + '、' + str(root))
            for record in self.data['notes'].values():
                if record.get('root') == old:
                    record['path'] = str(root / Path(record['path']).relative_to(old))
                    record['root'] = str(root)
        projects[project] = str(root)

    def save(self):
        projects = self.data['projects']
        by_root = {path: uid for uid, path in projects.items()}
        notes = {}
        for uid, original in self.data['notes'].items():
            record = dict(original)
            root = record.pop('root')
            relative = Path(record['path']).relative_to(root)
            project = by_root.get(root)
            if project is None:
                marker = Path(root) / '.fastcm-project'
                if marker.exists():
                    self.prepare_project(Path(root))
                    project = str(UUID(marker.read_text(encoding='ascii').strip()))
                else:
                    project = str(uuid4())
                    if Path(root).is_dir():
                        with marker.open('x', encoding='ascii') as stream:
                            stream.write(project)
                projects[project] = root
                by_root[root] = project
            record.update(project=project, path=relative.as_posix())
            notes[uid] = record
        content = json.dumps(dict(self.data, notes=notes), ensure_ascii=False, indent=2).encode('utf-8')
        if not self.path.exists() or self.path.read_bytes() != content:
            atomic_write(self.path, content)

    def write_markdown(self, path: Path, original: bytes, content: bytes):
        if path.read_bytes() != original:
            raise ValueError('文件在核对后发生变化，请重新扫描：' + path.name)
        if original == content:
            return
        timestamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        import hashlib
        identity = hashlib.sha256(str(path).encode()).hexdigest()[:12]
        backup = self.root / 'backups' / (timestamp + '-' + identity + '-' + path.name)
        atomic_write(backup, original)
        atomic_write(path, content)
