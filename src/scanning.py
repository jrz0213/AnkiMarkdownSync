"""Consistent Markdown discovery with explicit scope and traversal failures."""
from pathlib import Path
import os
import re


def compile_filters(settings=None):
    settings = settings or {}
    patterns = []
    for key, label in [('include_regex', '仅包含'), ('exclude_regex', '排除')]:
        value = settings.get(key, '').strip()
        try:
            patterns.append(re.compile(value) if value else None)
        except re.error as error:
            raise ValueError(label + '正则无效：' + str(error)) from None
    return patterns


class PathRules:
    """Match relative Markdown paths against ordered profile and exclusion rules."""

    def __init__(self, settings=None, profiles=None):
        self.rules = []
        for number, line in enumerate((settings or {}).get('path_rules', '').splitlines(), 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            pattern, separator, target = map(str.strip, line.partition('=>'))
            if not separator or not pattern.strip('/') or not target or '\\' in pattern:
                raise ValueError(f'路径规则第 {number} 行应使用「路径 => 配置名称」或「路径 => 忽略」。')
            folder = pattern.endswith('/')
            anchored = pattern.startswith('/')
            pattern = pattern.strip('/')
            prefix = '^' if anchored or '/' in pattern else r'(?:^|/)'
            pieces = re.split(r'(\*\*/|\*\*|\*|\?)', pattern)
            glob = {'**/': '(?:.*/)?', '**': '.*', '*': '[^/]*', '?': '[^/]'}
            expression = ''.join(glob.get(piece, re.escape(piece)) for piece in pieces)
            if target != '忽略' and profiles is not None:
                from .profiles import resolve
                resolve({}, {'class': target}, profiles)
            self.rules.append((re.compile(prefix + expression + ('/' if folder else '$')), target))

    def ignored(self, relative):
        return any(target == '忽略' and pattern.search(relative) for pattern, target in self.rules)

    def profile(self, relative):
        return next((target for pattern, target in self.rules
                     if target != '忽略' and pattern.search(relative)), '')

    def defaults(self, defaults, relative):
        target = self.profile(relative)
        return {**defaults, 'class': target} if target else defaults


def markdown_files(root, settings=None, *, rules=None):
    if not str(root).strip():
        raise ValueError('请选择 Markdown 文件夹。')
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError('请选择存在的 Markdown 文件夹。')
    include, exclude = compile_filters(settings)
    if rules is None:
        rules = PathRules(settings)
    def fail(error):
        raise OSError('扫描目录失败，请检查访问权限：' + str(error.filename)) from error
    def linked(path):
        return path.is_symlink() or bool(getattr(path.lstat(), 'st_file_attributes', 0) & 0x400)
    for directory, subdirs, files in os.walk(root, followlinks=False, onerror=fail):
        subdirs[:] = sorted(name for name in subdirs if not name.startswith('.')
                            and not linked(Path(directory) / name)
                            and not rules.ignored((Path(directory) / name).relative_to(root).as_posix() + '/'))
        for name in sorted(files):
            path = Path(directory) / name
            if name.startswith('.') or path.suffix.lower() != '.md' or linked(path):
                continue
            relative = path.relative_to(root).as_posix()
            if rules.ignored(relative):
                continue
            if include and not include.search(relative):
                continue
            if exclude and exclude.search(relative):
                continue
            yield path
