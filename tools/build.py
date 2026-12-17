"""Build an installable add-on from source, excluding all runtime data."""
import ast
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
VERSION = json.loads((ROOT / 'src' / 'manifest.json').read_text(encoding='utf-8'))['human_version']
DESTINATION = ROOT / 'dist' / ('AnkiMarkdownSync-' + VERSION + '.ankiaddon')
EXCLUDED = {'__pycache__', 'user_files', '.git', '.venv'}


def build():
    source = ROOT / 'src'
    entries = []
    for path in sorted(source.rglob('*')):
        relative = path.relative_to(source)
        if not path.is_file() or EXCLUDED.intersection(relative.parts):
            continue
        if path.suffix in {'.pyc', '.log', '.db', '.sqlite'} or path.name in {'state.json', 'meta.json', 'settings.json', 'ai_settings.json'}:
            raise ValueError('Runtime file in source: ' + str(relative))
        content = path.read_bytes()
        if path.suffix == '.py':
            ast.parse(content.decode('utf-8-sig'), filename=str(relative))
        entries.append((relative.as_posix(), content))
    entries += [('README.md', (ROOT / 'README.md').read_bytes()), ('LICENSE', (ROOT / 'LICENSE').read_bytes())]
    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(DESTINATION, 'w', ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    with ZipFile(DESTINATION) as archive:
        assert archive.testzip() is None
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['package'] == 'fastcm_markdown_sync'
        assert {'__init__.py', 'engine.py', 'parser.py', 'ui.py', 'materials.py', 'drafting_ui.py',
                'locations.py', 'source_view.py', 'ai_client.py', 'ai_ui.py', 'credentials.py'} <= set(archive.namelist())
    companion_files = [ROOT / 'obsidian' / 'fastcm-reader' / name for name in ('main.js', 'manifest.json')]
    companion_version = json.loads(companion_files[1].read_text(encoding='utf-8'))['version']
    companion = ROOT / 'dist' / ('FastCM-Reader-' + companion_version + '.zip')
    with ZipFile(companion, 'w', ZIP_DEFLATED) as archive:
        for path in companion_files:
            archive.write(path, 'fastcm-reader/' + path.name)
    sources = ROOT / 'dist' / ('AnkiMarkdownSync-' + VERSION + '-source.zip')
    with ZipFile(sources, 'w', ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(('src/' if name not in ('README.md', 'LICENSE') else '') + name, content)
        for path in [*companion_files, *sorted((ROOT / 'tests').glob('test_*.py')),
                     *sorted((ROOT / 'tests').glob('*.cjs')), *sorted((ROOT / 'tests').glob('*.js')),
                     Path(__file__).resolve(), ROOT / 'requirements-dev.txt']:
            archive.write(path, path.relative_to(ROOT).as_posix())
    for package in (companion, sources):
        with ZipFile(package) as archive:
            assert archive.testzip() is None
    digest = hashlib.sha256(DESTINATION.read_bytes()).hexdigest()
    DESTINATION.with_suffix('.ankiaddon.sha256').write_text(digest + '  ' + DESTINATION.name + '\n', encoding='utf-8')
    print(json.dumps({'file': str(DESTINATION), 'files': len(entries), 'sha256': digest}, ensure_ascii=False))


if __name__ == '__main__':
    build()
