"""Named configurations with stable identities and rename aliases."""
import shlex
import uuid

OPTIONS = {'class', 'deck', 'note_type', 'tags', 'highlight_to_cloze', 'cloze_mode', 'cloze_field', 'highlight_marker', 'qa_format', 'callout_title', 'callout_body'}
DEFAULT_SYNTAX = {'start': 'fastcm:start', 'end': 'fastcm:end', 'read': 'fastcm:read-until'}


def arguments(text):
    text = text.translate(str.maketrans({'“': '"', '”': '"', '‘': "'", '’': "'"}))
    result = {}
    for token in shlex.split(text):
        if '=' not in token:
            raise ValueError('参数需要使用 名称="值"：' + token)
        key, value = token.split('=', 1)
        if key not in OPTIONS:
            raise ValueError('未知配置参数：' + key)
        result[key] = value
    return result


def resolve(defaults, explicit, profiles):
    values = dict(defaults)
    reference = explicit.get('class', defaults.get('class', ''))
    if reference:
        matches = [(uid, item) for uid, item in profiles.items()
                   if reference in {uid, item['name'], *item.get('aliases', [])}]
        if len(matches) != 1:
            raise ValueError('找不到唯一的命名配置：' + reference)
        uid, profile = matches[0]
        values.update(profile['values'])
        values['profile_uuid'] = uid
    if 'note_type' in explicit and explicit['note_type'] != values.get('note_type'):
        values.pop('mid', None)
    values.update(explicit)
    return values


def save_profile(profiles, name, values, uid=None):
    name = name.strip()
    if not name:
        raise ValueError('请填写配置名称。')
    for existing_uid, item in profiles.items():
        if existing_uid != uid and name in {existing_uid, item['name'], *item.get('aliases', [])}:
            raise ValueError('配置名称或旧名称已被使用：' + name)
    uid = uid or str(uuid.uuid4())
    old = profiles.get(uid, {})
    aliases = set(old.get('aliases', []))
    if old.get('name') and old['name'] != name:
        aliases.add(old['name'])
    profiles[uid] = {'name': name, 'aliases': sorted(aliases - {name}), 'values': dict(values)}
    return uid


def syntax_settings(values=None):
    values = values or {}
    syntax = {key: values.get(key, token) for key, token in DEFAULT_SYNTAX.items()}
    aliases = values.get('aliases', {})
    tokens = {}
    for kind, token in syntax.items():
        for candidate in [token, DEFAULT_SYNTAX[kind], *aliases.get(kind, [])]:
            if (not isinstance(candidate, str) or not candidate
                    or any(char.isspace() or char in '`<>"\'' for char in candidate)
                    or candidate in tokens and tokens[candidate] != kind):
                raise ValueError('标记不能跨用途重名，且不能包含空格、引号、反引号或尖括号。')
            tokens[candidate] = kind
    if len(set(syntax.values())) != 3:
        raise ValueError('三个标记必须各不相同，且不能包含空格、引号、反引号或尖括号。')
    syntax['aliases'] = {kind: list(aliases.get(kind, [])) for kind in DEFAULT_SYNTAX}
    token = values.get('cloze_paragraph', '#anki-cloze')
    if (not isinstance(token, str) or not token or token in {*tokens, '#anki'}
            or any(ch.isspace() or ch in '`<>' for ch in token)):
        raise ValueError('段末填空标记必须独立且不含空格、反引号或尖括号。')
    syntax['cloze_paragraph'] = token
    return syntax
