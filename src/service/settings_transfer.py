"""Manual configuration exports, isolated from the media backup."""

from copy import deepcopy
import json
from uuid import uuid4

from . import tts_cloud, tts_runtime, tts_transfer
from .ai_support import credentials
from .script_library import script_directory
from ..translations import text as tr
from ..utils.config_storage import portable, read_object, validate_settings
from ..utils.logger import logger
from ..utils.script_validation import validate as validate_scripts


FORMAT = 'fastcm-settings'
PATH_FIELDS = ('dirs', 'last_folder', 'path', 'dict_path', 'mdx_path', 'script_path', 'script_paths')
DICT_PATH_FIELDS = PATH_FIELDS[2:]


def local_paths(data):
    paths = {key: data[key] for key in PATH_FIELDS if key in data}
    paths['dicts'] = {ident: {key: item[key] for key in DICT_PATH_FIELDS if key in item}
                      for ident, item in data.get('dicts', {}).items() if isinstance(item, dict)}
    paths['dicts'] = {ident: item for ident, item in paths['dicts'].items() if item}
    return paths


def build(data, ai, scripts, include_keys=False, include_scripts=False):
    settings = portable(data)
    settings['ai_settings'] = tts_transfer.without_credentials(portable(ai))
    paths = local_paths(data)
    speech = data.get('tts_settings', {})
    profiles = speech.get('profiles', [])
    if 'provider' in speech and 'profiles' not in speech:
        profiles = [dict(speech, id=uuid4().hex, name=speech.get('name') or 'TTS',
                         connection=speech.get('connection', 'local'))]
    tts = tts_transfer.build(profiles, {}, {}, include_keys, include_scripts)
    tts['selected_id'] = speech.get('selected_id')
    bundle = {'format': FORMAT, 'version': 1, 'settings': settings, 'paths': paths, 'tts': tts}
    if include_keys:
        bundle['ai_keys'] = ai.get('keys', {})
    if include_scripts:
        bundle['dictionary_scripts'] = scripts
    bundle['path_checks'] = issues({'settings': settings, 'paths': paths,
                                    'tts': tts_transfer.parse(tts) if tts['profiles'] else [],
                                    'scripts': bundle.get('dictionary_scripts', {})})
    return bundle


def parse(document, current):
    invalid = tr('不是有效的 FastCard Maker 全局配置文件。')
    if 'provider' in document and 'connection' in document:
        document = {'format': tts_transfer.FORMAT, 'version': 1,
                    'profiles': [{'profile': dict(document, name=document.get('name') or 'TTS')}]}
    if document.get('format') == tts_transfer.FORMAT:
        settings = portable(current)
        settings.setdefault('ai_settings', {'profiles': []})
        return {'settings': settings, 'paths': {}, 'tts': tts_transfer.parse(document),
                'selected_id': document.get('selected_id'), 'scripts': {}, 'ai_keys': {}}
    if document.get('format') != FORMAT or document.get('version') != 1:
        raise ValueError(invalid)
    settings = portable(validate_settings(document.get('settings'), importing=True))
    paths = document.get('paths', {})
    if not isinstance(paths, dict) or not isinstance(paths.get('dicts', {}), dict):
        raise ValueError(invalid)
    for key in PATH_FIELDS:
        if key not in paths:
            continue
        value = paths[key]
        if key in ('dirs', 'script_paths') and isinstance(value, list) and all(isinstance(item, str) for item in value):
            continue
        if key == 'dirs' or not isinstance(value, str):
            raise ValueError(invalid)
    for row in paths.get('dicts', {}).values():
        if not isinstance(row, dict) or any(key not in DICT_PATH_FIELDS or not isinstance(value, str)
                                           for key, value in row.items()):
            raise ValueError(invalid)
    profiles = settings.get('ai_settings', {}).get('profiles', [])
    ids = [item['id'] for item in profiles]
    keys = document.get('ai_keys', {})
    if (len(set(ids)) != len(ids) or not isinstance(keys, dict) or any(
            key not in ids or not isinstance(value, str) or value.startswith('fastcm-key-') for key, value in keys.items())):
        raise ValueError(invalid)
    scripts = document.get('dictionary_scripts', {})
    validate_scripts(scripts)
    tts = document.get('tts', {})
    if (not isinstance(tts, dict) or tts.get('format') != tts_transfer.FORMAT or tts.get('version') != 1
            or not isinstance(tts.get('profiles'), list)):
        raise ValueError(invalid)
    entries = tts_transfer.parse(tts) if tts['profiles'] else []
    tts_ids = [entry['id'] for entry in entries if 'id' in entry]
    if len(set(tts_ids)) != len(tts_ids):
        raise ValueError(invalid)
    return {'settings': settings, 'paths': local_paths(paths), 'tts': entries, 'ai_keys': keys,
            'selected_id': tts.get('selected_id'), 'scripts': scripts}


def issues(bundle):
    data = dict(bundle['settings'], **{key: value for key, value in bundle['paths'].items() if key != 'dicts'})
    data['dicts'] = deepcopy(data.get('dicts', {}))
    for ident, paths in bundle['paths'].get('dicts', {}).items():
        data['dicts'].setdefault(ident, {}).update(paths)
    reports = tts_transfer.settings_path_issues(
        data, [(name, item['source']) for name, item in bundle['scripts'].items()], include_local_scripts=False)
    profiles = [dict(entry['profile'], id=str(i)) for i, entry in enumerate(bundle['tts'])]
    code = {str(i): entry['script'] for i, entry in enumerate(bundle['tts']) if 'script' in entry}
    return reports + tts_transfer.path_issues(profiles, code)


def apply(bundle, config, backup_mode):
    current = config.data or {}
    local_values = deepcopy(bundle['paths'])
    settings = deepcopy(bundle['settings'])
    settings['backup_mode'] = backup_mode
    files = {}
    keys = []
    for profile in settings.get('ai_settings', {}).get('profiles', []):
        key = bundle['ai_keys'].get(profile['id'])
        if key:
            keys.append((credentials.write, profile, key, credentials.read(profile)))

    speech = current.get('tts_settings', {})
    originals = {item['id']: item for item in speech.get('profiles', [])}
    profiles = dict(originals)
    for entry in bundle['tts']:
        ident = entry.get('id') or uuid4().hex
        profile = dict(entry['profile'], id=ident)
        previous = originals.get(ident, {})
        if 'script' in entry:
            filename = ident + '.py'
            files[tts_runtime.managed_script_path(filename)] = entry['script'].encode('utf-8')
            profile['adapter_file'] = filename
        elif entry.get('managed_script') and previous.get('adapter_file'):
            profile.pop('adapter', None)
            profile['adapter_file'] = previous['adapter_file']
        if profile['connection'] == 'service':
            same_origin = (previous.get('has_credentials')
                           and tts_cloud.credential_scope(previous) == tts_cloud.credential_scope(profile))
            secrets = entry['credentials']
            if secrets.get('key'):
                old = tts_cloud.credentials(previous) if previous.get('has_credentials') else {}
                keys.append((tts_cloud.save_credentials, profile, secrets, old, previous or profile))
            profile['has_credentials'] = bool(same_origin or secrets.get('key'))
        profiles[ident] = profile
    if bundle['tts']:
        selected = bundle.get('selected_id')
        if not isinstance(selected, str) or selected not in profiles:
            selected = speech.get('selected_id') or next(iter(profiles))
        local_values['tts_settings'] = {'profiles': list(profiles.values()), 'selected_id': selected}

    scripts = bundle['scripts']
    if scripts:
        folder = script_directory().resolve()
        for name, item in scripts.items():
            path = folder / name
            if not path.resolve().is_relative_to(folder):
                raise ValueError(tr('无法导入脚本：目标路径无效。'))
            files[path] = item['source'].encode('utf-8')
        excluded = set(settings.get('excluded_scripts', []))
        settings['excluded_scripts'] = sorted(excluded - scripts.keys())
        state_path = folder / '.sync-state.json'
        state = read_object(state_path)
        local_excluded = set(state.get('excluded', []))
        if local_excluded.intersection(scripts):
            state['excluded'] = sorted(local_excluded - scripts.keys())
            files[state_path] = json.dumps(state, ensure_ascii=False, indent=2).encode('utf-8')

    completed_keys, completed_files = [], []
    try:
        for writer, profile, value, old, *restore in keys:
            completed_keys.append((writer, restore[0] if restore else profile, old))
            writer(profile, value)
        for path, content in files.items():
            previous = path.read_bytes() if path.exists() else None
            if previous != content:
                tts_runtime.write_script(path, content)
                completed_files.append((path, previous))
        config.import_settings(settings, local_values=local_values)
    except (OSError, ValueError):
        for path, previous in reversed(completed_files):
            try:
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    tts_runtime.write_script(path, previous)
            except OSError:
                logger.error('Could not restore an imported script')
        for writer, profile, value in reversed(completed_keys):
            try:
                writer(profile, value)
            except OSError:
                logger.error('Could not restore an imported credential')
        raise
