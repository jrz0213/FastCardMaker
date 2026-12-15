"""Run local speech models in their own Python environment."""

import ast
import html
import json
import os
import re
import runpy
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import tokenize
import wave
from pathlib import Path


PREFIX = 'tts:'
PLACEHOLDER = re.compile(r'\{\{\s*(?:(sound)\s*[:：]\s*)?([^{}]+?)\s*\}\}', re.IGNORECASE)
SOUND = re.compile(r'\[sound:[^\]]+\]', re.IGNORECASE)
GENERATED_SOUND = re.compile(r'\[sound:fastcm\d+_\d{6}\.(?:wav|mp3)\]', re.IGNORECASE)
_LOCAL_ENGINE = threading.Lock()
ADAPTER_MISSING_FUNCTION = 9
ADAPTER_WRONG_PATH = 10


def available_python_executables():
    """Find Python executables on PATH without searching unrelated folders."""
    found, seen = [], set()
    pattern = (re.compile(r'python(?:3(?:\.\d+)?)?\.exe$', re.IGNORECASE)
               if os.name == 'nt' else re.compile(r'python(?:3(?:\.\d+)?)?$'))
    for folder in os.environ.get('PATH', '').split(os.pathsep):
        if not folder or not os.path.isabs(folder):
            continue
        if os.name == 'nt' and os.path.normcase(folder).endswith(os.path.normcase('Microsoft\\WindowsApps')):
            continue
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if not pattern.fullmatch(entry.name) or not entry.is_file():
                        continue
                    path = os.path.abspath(entry.path)
                    key = os.path.normcase(path)
                    if key not in seen and os.access(path, os.X_OK):
                        seen.add(key)
                        found.append(path)
        except OSError:
            continue
    return sorted(found, key=str.casefold)


def is_tts(unique):
    return isinstance(unique, str) and unique.startswith(PREFIX)


def has_audio(value):
    return bool(SOUND.search(value))


def _literal(name):
    return len(name) >= 2 and (name[0], name[-1]) in (('"', '"'), ('“', '”'))


def referenced_fields(template, target):
    if not template.strip():
        return {target}
    return {match[2].strip() for match in PLACEHOLDER.finditer(template)
            if not (match[1] and _literal(match[2].strip()))}


def _tts_profiles(config):
    from .tts_cloud import PRESETS

    data = getattr(config, 'data', {})
    settings = data.get('tts_settings', {}) if isinstance(data, dict) else {}
    if not isinstance(settings, dict):
        return []
    profiles = settings.get('profiles', [])
    if not isinstance(profiles, list):
        return []
    return [item for item in profiles if isinstance(item, dict) and item.get('id') and (
            item.get('connection') == 'service' and item.get('provider') in PRESETS and item.get('has_credentials')
            or item.get('python') and (
                item.get('connection') == 'local' and item.get('provider') == 'qwen3' and item.get('model')
                or item.get('connection') == 'local-script' and item.get('provider') == 'custom'
                and (item.get('adapter') or item.get('adapter_file'))))]


def tts_choices(config):
    return [{'title': 'TTS · ' + (item.get('name') or 'TTS'), 'unique': PREFIX + item['id']}
            for item in _tts_profiles(config)]


def managed_script_path(filename):
    from aqt import mw

    if not re.fullmatch(r'[0-9a-f]{32}\.py', filename):
        raise ValueError('Invalid TTS script filename.')
    root = Path(mw.pm.profileFolder()).resolve()
    directory = root / 'fastcm' / 'tts' / 'scripts'
    path = directory / filename
    resolved = path.resolve()
    if not resolved.is_relative_to(root) or not resolved.is_relative_to(directory.resolve()):
        raise ValueError('Invalid TTS script location.')
    return path


def validate_script_code(code):
    from ..translations import text as tr

    if not code.strip():
        raise ValueError(tr('请填写 Python 脚本代码。'))
    try:
        compile(code, '<TTS script>', 'exec')
    except SyntaxError as error:
        raise ValueError(tr('脚本代码第 %s 行有语法错误。') % (error.lineno or 1)) from error


def write_script(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            pending.write(content)
            pending.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def command(profile):
    from ..translations import text as tr

    python = Path(profile.get('python', '')).expanduser()
    worker = Path(__file__).resolve()
    custom = profile.get('provider') == 'custom'
    script = Path(profile.get('adapter', '')).expanduser() if custom else worker
    if custom and profile.get('adapter_file'):
        script = managed_script_path(profile['adapter_file'])
    if (not python.is_absolute() or not python.is_file() or not os.access(python, os.X_OK)
            or not script.is_absolute() or not script.is_file()):
        raise ValueError(tr('请检查 TTS 配置中的 Python 或适配脚本路径。'))
    command_line = [str(python), '-X', 'utf8', str(worker)]
    if custom:
        command_line.extend(('--adapter', str(script)))
    return command_line


def adapter_has_overrides(profile):
    return bool(profile.get('model') or profile.get('voice')
                or profile.get('parameters') not in (None, '', '{}', {})
                or profile.get('device') in ('cpu', 'cuda'))


def request(profile, text, output):
    payload = {'text': text, 'output_path': str(output)}
    if profile.get('provider') != 'custom' or adapter_has_overrides(profile):
        payload.update({key: profile.get(key, '') for key in ('model', 'voice', 'device', 'parameters')})
    return json.dumps(payload, ensure_ascii=False).encode('utf-8')


def wav_duration(path):
    with wave.open(str(path), 'rb') as audio:
        frames = audio.getnframes()
        if not frames or not audio.readframes(1):
            raise ValueError('TTS returned an empty WAV.')
        return frames / audio.getframerate()


def audio_suffix(profile):
    return '.wav'


def validate_audio(path):
    if detect_audio_suffix(path) == '.wav':
        return wav_duration(path)
    with path.open('rb') as audio:
        tag = audio.read(10)
        start = 0
        if tag.startswith(b'ID3'):
            size = tag[6:10]
            if len(size) != 4 or any(byte & 128 for byte in size):
                raise ValueError('Invalid MP3 metadata.')
            start = 10 + sum(byte << (7 * (3 - index)) for index, byte in enumerate(size))
            if tag[3] == 4 and tag[5] & 16:
                start += 10
        audio.seek(start)
        frame = audio.read(4)
        if len(frame) != 4 or frame[0] != 255 or frame[1] & 230 != 226:
            raise ValueError('Missing MPEG Layer III audio frame.')
        version = (frame[1] >> 3) & 3
        bitrate = frame[2] >> 4
        sample_rate = (frame[2] >> 2) & 3
        if version == 1 or bitrate in (0, 15) or sample_rate == 3:
            raise ValueError('Invalid MPEG Layer III audio frame.')
        rates = (44100, 48000, 32000)
        mpeg1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
        mpeg2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
        hz = rates[sample_rate] // {3: 1, 2: 2, 0: 4}[version]
        frame_size = ((144000 * mpeg1[bitrate] if version == 3 else 72000 * mpeg2[bitrate])
                      // hz + ((frame[2] >> 1) & 1))
        if len(audio.read(frame_size - 4)) != frame_size - 4:
            raise ValueError('Incomplete MPEG Layer III audio frame.')
    return None


def detect_audio_suffix(path):
    with path.open('rb') as audio:
        header = audio.read(12)
    if header[:4] == b'RIFF' and header[8:12] == b'WAVE':
        return '.wav'
    if header.startswith(b'ID3') or (len(header) >= 2 and header[0] == 255 and header[1] & 230 == 226):
        return '.mp3'
    raise ValueError('Unsupported audio format; expected WAV or MP3.')


def adapter_error(code):
    from ..translations import text as tr

    if code == ADAPTER_MISSING_FUNCTION:
        return tr('请用 def 定义 fastcm_tts(txt, path)。')
    if code == ADAPTER_WRONG_PATH:
        return tr('fastcm_tts 必须返回插件传入的音频路径。')
    return ''


def _synthesize(argv, payload, stopped):
    from ..translations import text as tr

    # A batch can have many query workers. Load only one local model at a time.
    while not _LOCAL_ENGINE.acquire(timeout=0.25):
        if stopped():
            return False
    try:
        if stopped():
            return False
        with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
            deadline = time.monotonic() + 600
            try:
                while True:
                    try:
                        process.communicate(payload, timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        payload = None
                        if stopped():
                            return False
                        if time.monotonic() >= deadline:
                            raise ValueError(tr('TTS 合成超时。'))
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
            if process.returncode:
                detail = adapter_error(process.returncode) if '--adapter' in argv else ''
                raise ValueError(detail or tr('TTS 合成失败，请在 TTS 配置中运行测试。'))
        return True
    finally:
        _LOCAL_ENGINE.release()


def render_field(config, unique, template, fields, target, cancelled):
    from . import tts_cloud
    from ..utils.media import media_directory, profile_token
    from ..translations import text as tr

    profile = next((item for item in _tts_profiles(config) if PREFIX + item['id'] == unique), None)
    if profile is None:
        raise ValueError(tr('找不到可用的 TTS 配置。'))
    cloud = profile['connection'] == 'service'
    argv = None if cloud else command(profile)
    token = profile_token()
    media = Path(media_directory())
    suffix = audio_suffix(profile)
    references = []
    clips = {}

    def field_text(name):
        if name not in fields:
            raise ValueError(tr('语音模板找不到字段：%s') % name)
        return GENERATED_SOUND.sub('', fields[name]) if name == target else fields[name]

    def add_sound(name):
        if _literal(name):
            spoken = name[1:-1].strip()
            if not spoken:
                raise ValueError(tr('请在引号中填写要朗读的文字。'))
        else:
            raw = SOUND.sub('', field_text(name))
            spoken = ' '.join(html.unescape(re.sub(r'<[^>]*>', ' ', raw)).split())
        if not spoken:
            raise ValueError(tr('语音朗读字段为空：%s') % name)
        if spoken in clips:
            return clips[spoken]
        filename = f'fastcm{time.time_ns() // 1_000_000}_{secrets.randbelow(1_000_000):06}{suffix}'
        references.append((filename, spoken))
        clips[spoken] = f'[sound:{filename}]'
        return clips[spoken]

    if template.strip():
        value = PLACEHOLDER.sub(lambda match: (add_sound if match[1] else field_text)(match[2].strip()), template)
        if not references:
            raise ValueError(tr('语音模板需要包含 {{sound:字段名}}。'))
        value = value.replace('\r\n', '\n').replace('\n', '<br>')
    else:
        value = SOUND.sub('', field_text(target)) + add_sound(target)

    def stopped():
        return (cancelled and cancelled()) or token != profile_token()

    media.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fastcm-tts-') as directory:
        for index, (filename, sentence) in enumerate(references):
            if stopped():
                return None
            output = Path(directory) / filename
            if cloud:
                audio = tts_cloud.synthesize(profile, sentence, stopped)
                if stopped():
                    return None
                output.write_bytes(audio)
            elif not _synthesize(argv, request(profile, sentence, output), stopped):
                return None
            try:
                validate_audio(output)
                actual_suffix = detect_audio_suffix(output)
                if actual_suffix != output.suffix.lower():
                    actual_filename = str(Path(filename).with_suffix(actual_suffix))
                    output.rename(output.with_name(actual_filename))
                    value = value.replace(f'[sound:{filename}]', f'[sound:{actual_filename}]')
                    references[index] = (actual_filename, sentence)
            except (ValueError, OSError, wave.Error, EOFError) as error:
                raise ValueError(tr('TTS 未生成可读取的 %s 音频。') % suffix[1:].upper()) from error
        saved = []
        try:
            for filename, _ in references:
                if stopped():
                    return None
                destination = media / filename
                with destination.open('xb') as out:
                    saved.append(destination)
                    out.write((Path(directory) / filename).read_bytes())
            if not stopped():
                saved.clear()
                return value
        finally:
            for path in saved:
                path.unlink(missing_ok=True)


def _adapter_worker(filename):
    with tokenize.open(filename) as source:
        code = ast.parse(source.read(), filename)
    function = next((node for node in code.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and node.name == 'fastcm_tts'), None)
    sys.path.insert(0, str(Path(filename).parent))
    sys.argv = [filename]
    if function is None:
        runpy.run_path(filename, run_name='__main__')
        return
    if not isinstance(function, ast.FunctionDef):
        raise SystemExit(ADAPTER_MISSING_FUNCTION)

    payload = json.load(sys.stdin)
    functions = runpy.run_path(filename)
    path = payload['output_path']
    result = functions['fastcm_tts'](payload['text'], path)
    requested = Path(path)
    if not isinstance(result, (str, os.PathLike)):
        raise SystemExit(ADAPTER_WRONG_PATH)
    returned = Path(result)
    if returned != requested:
        if (returned.parent != requested.parent or returned.stem != requested.stem
                or returned.suffix.lower() not in ('.wav', '.mp3') or requested.exists()):
            raise SystemExit(ADAPTER_WRONG_PATH)
        returned.replace(requested)


def _qwen_worker():
    import soundfile
    import torch
    from qwen_tts import Qwen3TTSModel

    payload = json.load(sys.stdin)
    parameters = payload.get('parameters') or {}
    load = dict(parameters.get('load', {}))
    generate = {key: value for key, value in parameters.items() if key not in ('load', 'generate')}
    generate.update(parameters.get('generate', {}))
    device = payload['device']
    if device in ('', 'auto'):
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
    load.setdefault('device_map', 'cuda:0' if device == 'cuda' else device)
    dtype = load.get('dtype')
    if isinstance(dtype, str) and dtype != 'auto':
        load['dtype'] = getattr(torch, dtype)
    model = Qwen3TTSModel.from_pretrained(payload['model'], **load)
    generate['text'] = payload['text']
    kind = model.model.tts_model_type
    if kind == 'base':
        if not Path(payload['voice']).is_file():
            raise ValueError('The Base model requires a local reference audio file.')
        generate['ref_audio'] = payload['voice']
        audio, sample_rate = model.generate_voice_clone(**generate)
    elif kind == 'custom_voice':
        generate['speaker'] = payload['voice']
        audio, sample_rate = model.generate_custom_voice(**generate)
    elif kind == 'voice_design':
        generate.setdefault('instruct', payload['voice'])
        audio, sample_rate = model.generate_voice_design(**generate)
    else:
        raise ValueError('Unsupported Qwen3-TTS model type.')
    soundfile.write(payload['output_path'], audio[0], sample_rate, subtype='PCM_16')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--adapter':
        _adapter_worker(sys.argv[2])
    else:
        _qwen_worker()
