"""Explicit TTS profile transfer and read-only checks of configured local paths."""

import ast
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import tokenize

from . import tts_cloud, tts_runtime
from .ai_support.parameters import parse_parameters
from ..translations import text as tr


FORMAT = 'fastcm-tts'
PROFILE_FIELDS = ('name', 'provider', 'connection', 'endpoint', 'model', 'voice', 'device',
                  'python', 'parameters', 'adapter', 'language', 'audio_format')
PATH_KEYS = {'path', 'file', 'dir', 'folder', 'ref_audio', 'reference_audio', 'python', 'adapter', 'script_paths'}
FILE_KEYS = {'python', 'adapter', 'ref_audio', 'reference_audio', 'mdx_path', 'dict_path', 'script_path'}
SECRET_KEYS = {'keys', 'key', 'secret', 'token', 'headers', 'authorization', 'credential_backup'}


def _path_style(value):
    windows, posix = PureWindowsPath(value), PurePosixPath(value)
    if windows.is_absolute() and (windows.drive or value.startswith('\\')):
        return 'windows'
    if re.match(r'^[a-z][a-z0-9+.-]*://', value, re.IGNORECASE):
        return ''
    if windows.drive:
        return 'drive-relative'
    if posix.is_absolute():
        return 'posix'
    if value.startswith(('~/', '~\\', './', '../', '.\\', '..\\')) or '\\' in value:
        return 'relative'
    return ''


def is_absolute_reference(value):
    return _path_style(value) in ('windows', 'posix') or value.startswith(('~/', '~\\'))


def describe(issues):
    reasons = {
        'relative-drive': tr('缺少根目录，这是盘符相对路径。'),
        'foreign': tr('此路径格式不适用于当前操作系统。'),
        'missing-folder': tr('目录不存在或不可访问。'),
        'missing-file': tr('文件不存在或不可访问。'),
        'missing': tr('路径不存在或不可访问。'),
        'unreadable': tr('无法读取脚本文件。'),
    }
    return '\n\n'.join(
        f"{issue['name']} · {issue['field']}\n{issue['path']}\n{reasons[issue['reason']]}"
        for issue in issues)


def _path_key(key):
    return key in PATH_KEYS or key.endswith(('_path', '_dir', '_file', '_folder'))


def _walk_paths(value, field='', explicit=False):
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                lower = key.lower()
                if lower in SECRET_KEYS or lower.endswith(('_key', '_keys', '_secret', '_token')):
                    continue
                nested = f'{field}.{key}' if field else key
                yield from _walk_paths(item, nested, _path_key(lower) and lower not in ('file', 'script_file'))
    elif isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            yield from _walk_paths(item, f'{field}[{i + 1}]', explicit)
    elif isinstance(value, str) and value.strip():
        path = value.strip()
        style = _path_style(path)
        if style or explicit and '://' not in path:
            key = re.sub(r'\[\d+\]$', '', field.rsplit('.', 1)[-1].lower())
            kind = 'dir' if key in ('dir', 'folder') or key.endswith(('_dir', '_folder')) else ''
            if key in FILE_KEYS or key.endswith('_file'):
                kind = 'file'
            yield field, path, kind


def _issue(name, field, value, kind=''):
    style = _path_style(value)
    if style == 'drive-relative':
        reason = 'relative-drive'
    elif style == 'windows' and os.name != 'nt' or style == 'posix' and os.name == 'nt':
        reason = 'foreign'
    else:
        try:
            path = Path(value).expanduser()
            exists = path.is_file() if kind == 'file' else path.is_dir() if kind == 'dir' else path.exists()
        except (OSError, ValueError, RuntimeError):
            exists = False
        if exists:
            return None
        reason = 'missing-folder' if kind == 'dir' else 'missing-file' if kind == 'file' else 'missing'
    return {'name': name, 'field': field, 'path': value, 'reason': reason}


def _script_paths(code):
    try:
        nodes = ast.walk(ast.parse(code))
    except (SyntaxError, ValueError):
        return
    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value.strip()
            if value in ('/', '\\') or re.search(r'\{[^}]*\}|%[sd]|^/\[', value):
                continue
            if _path_style(value) in ('windows', 'posix', 'drive-relative') and '\n' not in value:
                yield tr('脚本第 %s 行') % node.lineno, value, ''


def _read_script(path):
    if not path.is_file() or path.suffix.lower() != '.py':
        return ''
    with tokenize.open(path) as stream:
        return stream.read()


def without_credentials(value):
    if isinstance(value, dict):
        return {key: without_credentials(item) for key, item in value.items()
                if key.lower() not in SECRET_KEYS and not key.lower().endswith(('_key', '_keys', '_secret', '_token'))}
    if isinstance(value, list):
        return [without_credentials(item) for item in value]
    return value


def path_issues(profiles, included=None, read_scripts=False):
    issues = []
    included = included or {}
    for item in profiles:
        if item.get('connection') != 'local':
            continue
        name = item.get('name', 'TTS')
        candidates = []
        for field, kind in (('python', 'file'), ('adapter', 'file'), ('model', 'dir'), ('voice', 'file')):
            value = item.get(field)
            if not isinstance(value, str) or not value:
                continue
            if field in ('python', 'adapter') or _path_style(value) or Path(value).suffix.lower() in {
                    '.wav', '.mp3', '.flac', '.ogg', '.m4a', '.safetensors'}:
                candidates.append((field, value, kind))
        try:
            parameters = parse_parameters(item.get('parameters', {}))
        except ValueError:
            parameters = {}
        candidates.extend(_walk_paths(parameters, 'parameters'))
        code = included.get(item.get('id'), '')
        managed = item.get('adapter_file')
        if isinstance(managed, str) and managed and not code:
            try:
                path = tts_runtime.managed_script_path(managed)
            except ValueError:
                path = None
                issues.append({'name': name, 'field': 'adapter_file', 'path': managed, 'reason': 'unreadable'})
            if path:
                candidates.append(('adapter_file', str(path), 'file'))
        elif isinstance(item.get('adapter'), str) and item['adapter']:
            path = Path(item['adapter']).expanduser()
        else:
            path = None
        if read_scripts and not code and path and not _issue(name, 'adapter', str(path), 'file'):
            try:
                code = _read_script(path)
            except (OSError, SyntaxError, UnicodeError):
                issues.append({'name': name, 'field': 'adapter', 'path': str(path), 'reason': 'unreadable'})
        if code:
            candidates.extend(_script_paths(code))
        issues.extend(issue for field, value, kind in candidates if (issue := _issue(name, field, value, kind)))
    return issues


def settings_path_issues(data, dictionary_scripts=(), include_local_scripts=True):
    """Do not import or execute script code, or recursively scan dictionary folders."""
    settings = data.get('tts_settings', {})
    profiles = settings.get('profiles', []) if isinstance(settings, dict) else []
    if isinstance(settings, dict) and 'provider' in settings and isinstance(profiles, list) and not profiles:
        profiles = [dict(settings, connection=settings.get('connection', 'local'))]
    issues = path_issues([item for item in profiles if isinstance(item, dict)], read_scripts=True)
    folders = data.get('dirs')
    for value in folders if isinstance(folders, (list, tuple)) else []:
        if isinstance(value, str) and value and (issue := _issue(tr('本地词典'), 'dirs', value, 'dir')):
            issues.append(issue)
    recent = data.get('last_folder')
    if isinstance(recent, str) and recent and (issue := _issue(tr('本地词典'), 'last_folder', recent, 'dir')):
        issues.append(issue)
    for section in ('dicts', 'dictionary_bindings', 'script_paths', 'mdx_path', 'dict_path',
                    'script_path', 'ai_settings', 'ai_profiles'):
        for field, value, kind in _walk_paths(data.get(section), section, _path_key(section)):
            if issue := _issue(tr('插件配置'), field, value, kind):
                issues.append(issue)
    from .script_library import script_directory
    library = data.get('script_library', {})
    sources = {name: item['source'] for name, item in library.items()
               if isinstance(item, dict) and isinstance(item.get('source'), str)} if isinstance(library, dict) else {}
    for path in script_directory().glob('*.py') if include_local_scripts else ():
        try:
            sources[path.name] = _read_script(path)
        except (OSError, SyntaxError, UnicodeError):
            issues.append({'name': tr('本地词典'), 'field': 'script_file', 'path': str(path), 'reason': 'unreadable'})
    sources.update(dictionary_scripts)
    bundled = Path(__file__).parent / 'dict'
    dictionaries = data.get('dicts', {})
    for item in dictionaries.values() if isinstance(dictionaries, dict) else ():
        filename = item.get('script_file') if isinstance(item, dict) else None
        if isinstance(filename, str) and filename and not _path_style(filename) and filename not in sources:
            candidate = bundled / PureWindowsPath(filename).name
            local = script_directory() / PureWindowsPath(filename).name
            if not candidate.is_file() and not local.is_file() and item.get('enabled'):
                issues.append({'name': item.get('title', tr('本地词典')), 'field': 'script_file',
                               'path': str(local), 'reason': 'missing-file'})
            elif candidate.is_file():
                try:
                    sources[filename] = _read_script(candidate)
                except (OSError, SyntaxError, UnicodeError):
                    issues.append({'name': tr('本地词典'), 'field': 'script_file', 'path': str(candidate), 'reason': 'unreadable'})
    for name, code in sources.items():
        for field, value, kind in _script_paths(code):
            if issue := _issue(name, field, value, kind):
                issues.append(issue)
    return issues


def build(profiles, keys, drafts, include_keys=False, include_scripts=False):
    entries = []
    for item in profiles:
        ident = item['id']
        profile = {key: item[key] for key in PROFILE_FIELDS if key in item}
        if 'parameters' in profile:
            profile['parameters'] = parse_parameters(profile['parameters'])
            if not include_keys:
                profile['parameters'] = without_credentials(profile['parameters'])
        entry = {'profile': profile}
        if re.fullmatch(r'[0-9a-f]{32}', ident):
            entry['id'] = ident
        secrets = keys.get(ident)
        if include_keys and item.get('connection') == 'service':
            if secrets is None and item.get('has_credentials'):
                secrets = tts_cloud.credentials(item)
            if secrets and secrets.get('key'):
                entry['credentials'] = secrets
        if item.get('provider') == 'custom':
            if item.get('adapter_file'):
                profile['adapter'] = str(tts_runtime.managed_script_path(item['adapter_file']))
                entry['managed_script'] = True
            if include_scripts:
                code = drafts.get(ident) if item.get('adapter_file') else None
                if code is None and profile.get('adapter'):
                    adapter = Path(profile['adapter']).expanduser()
                    if not _issue(profile['name'], 'adapter', str(adapter), 'file'):
                        code = _read_script(adapter)
                if code:
                    tts_runtime.validate_script_code(code)
                    entry['script'] = code
        entries.append(entry)
    policies = [dict(entry['profile'], id=str(index)) for index, entry in enumerate(entries)]
    included = {str(index): entry['script'] for index, entry in enumerate(entries) if 'script' in entry}
    for index in included:
        policies[int(index)].pop('adapter', None)
    issues = path_issues(policies, included)
    return {'format': FORMAT, 'version': 1, 'profiles': entries, 'path_checks': issues}


def parse(document):
    invalid = tr('不是有效的 FastCard Maker TTS 配置文件。')
    if (not isinstance(document, dict) or document.get('format') != FORMAT or document.get('version') != 1
            or not isinstance(document.get('profiles'), list) or not document['profiles']):
        raise ValueError(invalid)
    entries = []
    for entry in document['profiles']:
        if not isinstance(entry, dict) or not isinstance(entry.get('profile'), dict):
            raise ValueError(invalid)
        item = {key: entry['profile'][key] for key in PROFILE_FIELDS if key in entry['profile']}
        if any(not isinstance(value, str) for key, value in item.items() if key != 'parameters'):
            raise ValueError(invalid)
        provider = item.get('provider')
        mode = 'service' if provider in tts_cloud.PRESETS else 'local'
        if (not item.get('name', '').strip() or provider not in (*tts_cloud.PRESETS, 'qwen3', 'custom')
                or item.get('connection') != mode):
            raise ValueError(invalid)
        item = {**tts_cloud.defaults(provider), **item}
        item['parameters'] = parse_parameters(item.get('parameters', {}))
        if item.get('audio_format', 'wav') not in ('wav', 'mp3'):
            raise ValueError(invalid)
        secrets = entry.get('credentials', {})
        if (not isinstance(secrets, dict) or any(key not in ('key', 'secret', 'token') or
                not isinstance(value, str) for key, value in secrets.items()) or secrets and mode != 'service'):
            raise ValueError(invalid)
        entry = {**entry, 'profile': item, 'credentials': secrets}
        if 'id' in entry and (not isinstance(entry['id'], str) or not re.fullmatch(r'[0-9a-f]{32}', entry['id'])):
            raise ValueError(invalid)
        if 'script' in entry:
            if provider != 'custom' or not isinstance(entry['script'], str):
                raise ValueError(invalid)
            tts_runtime.validate_script_code(entry['script'])
            item.pop('adapter', None)
        entries.append(entry)
    return entries
