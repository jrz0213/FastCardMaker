"""Cloud speech presets, credentials, and WAV synthesis."""

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
import re
from urllib.parse import quote, urlsplit, urlunsplit
import wave
from xml.sax.saxutils import escape, quoteattr

import requests

from ..translations import text as tr
from ..utils import system_password


PRESETS = {
    'dashscope': ('Alibaba Cloud Qwen-TTS',
                  'https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation',
                  ('qwen3-tts-flash', 'qwen3-tts-flash-2025-11-27', 'qwen3-tts-flash-2025-09-18'), 'Cherry', 'Auto',
                  'https://www.alibabacloud.com/help/en/model-studio/qwen-tts-api'),
    'azure': ('Azure Speech', 'https://eastus.tts.speech.microsoft.com/cognitiveservices/v1',
              (), 'zh-CN-XiaoxiaoNeural', 'zh-CN',
              'https://learn.microsoft.com/zh-cn/azure/ai-services/speech-service/rest-text-to-speech'),
    'google': ('Google Gemini TTS', 'https://generativelanguage.googleapis.com/v1beta/interactions',
               ('gemini-3.8-flash-tts', 'gemini-3.8-flash-lite-tts'), 'Kore', 'Auto',
               'https://ai.google.dev/gemini-api/docs/speech-generation'),
    'elevenlabs': ('ElevenLabs', 'https://api.elevenlabs.io/v1/text-to-speech',
                   ('eleven_multilingual_v2', 'eleven_flash_v2_5', 'eleven_turbo_v2_5'),
                   'JBFqnCBsd6RMkjVDRZzb', 'Auto', 'https://elevenlabs.io/docs/api-reference/text-to-speech/convert/'),
    'polly': ('Amazon Polly', 'https://polly.us-east-1.amazonaws.com/v1/speech',
              ('neural', 'standard'), 'Zhiyu', 'cmn-CN',
              'https://docs.aws.amazon.com/zh_cn/polly/latest/dg/API_SynthesizeSpeech.html'),
}

LOCAL_MODELS = ('Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice', 'Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice',
                'Qwen/Qwen3-TTS-12Hz-0.6B-Base', 'Qwen/Qwen3-TTS-12Hz-1.7B-Base',
                'Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign')


def defaults(provider):
    if provider not in PRESETS:
        return {'connection': 'local-script' if provider == 'custom' else 'local'}
    _, endpoint, models, voice, language, _ = PRESETS[provider]
    return {'connection': 'service', 'endpoint': endpoint, 'model': models[0] if models else '',
            'voice': voice, 'language': language}


def _credential_id(profile):
    return 'tts:' + profile['id']


def credential_scope(profile):
    url = urlsplit(profile['endpoint'])
    return [profile['provider'], url.scheme, url.netloc.lower()]


def credentials(profile):
    try:
        data = json.loads(system_password.read(_credential_id(profile)) or '{}')
    except (OSError, ValueError) as error:
        raise ValueError(tr('无法读取系统凭证库中的 TTS 密钥。')) from error
    return data.get('values', {}) if data.get('scope') == credential_scope(profile) else {}


def save_credentials(profile, values):
    if values.get('key'):
        data = {'scope': credential_scope(profile), 'values': values}
        system_password.write(json.dumps(data), _credential_id(profile))
    else:
        system_password.delete(_credential_id(profile))


def _request(url, headers, stopped, body=None):
    if stopped():
        raise ValueError(tr('TTS 合成已取消。'))
    try:
        with requests.request('POST' if body is not None else 'GET', url, headers=headers, data=body,
                              stream=True, timeout=(10, 600), allow_redirects=False) as response:
            if not 200 <= response.status_code < 300:
                raise ValueError(tr('云端语音服务返回 HTTP %s。') % response.status_code)
            audio = bytearray()
            for block in response.iter_content(chunk_size=65536):
                if stopped():
                    raise ValueError(tr('TTS 合成已取消。'))
                audio.extend(block)
                if len(audio) > 32 * 1024 * 1024:
                    raise ValueError(tr('云端语音回复过大。'))
            return bytes(audio)
    except requests.RequestException as error:
        raise ValueError(tr('无法连接云端语音服务。')) from error


def _json(body):
    return json.dumps(body, ensure_ascii=False).encode('utf-8')


def _wav(pcm, rate):
    if not pcm or len(pcm) % 2:
        raise ValueError(tr('云端语音服务未返回有效音频。'))
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as audio:
        audio.setparams((1, 2, rate, 0, 'NONE', ''))
        audio.writeframes(pcm)
    return buffer.getvalue()


def _polly_headers(url, body, key, secret, token):
    parts = urlsplit(url)
    region = re.fullmatch(r'polly\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?', parts.netloc)
    if not region or parts.path != '/v1/speech':
        raise ValueError(tr('请填写 Amazon Polly 对应区域的语音接口。'))
    if not secret:
        raise ValueError(tr('Amazon Polly 需要 Access Key ID 和 Secret Access Key。'))
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    day = stamp[:8]
    headers = {'content-type': 'application/json', 'host': parts.netloc, 'x-amz-date': stamp}
    if token:
        headers['x-amz-security-token'] = token
    signed = ';'.join(sorted(headers))
    canonical = '\n'.join(('POST', parts.path, '', ''.join(f'{name}:{headers[name]}\n' for name in sorted(headers)),
                           signed, hashlib.sha256(body).hexdigest()))
    scope = f'{day}/{region[1]}/polly/aws4_request'
    message = '\n'.join(('AWS4-HMAC-SHA256', stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()))
    signing = ('AWS4' + secret).encode()
    for part in scope.split('/'):
        signing = hmac.digest(signing, part.encode(), 'sha256')
    signature = hmac.digest(signing, message.encode(), 'sha256').hex()
    headers['Authorization'] = (f'AWS4-HMAC-SHA256 Credential={key}/{scope}, '
                                f'SignedHeaders={signed}, Signature={signature}')
    return headers


def synthesize(profile, text, stopped, secret=None):
    provider = profile['provider']
    if provider not in PRESETS:
        raise ValueError(tr('请选择受支持的云端语音服务。'))
    preset = defaults(provider)
    endpoint, model, voice, language = (profile.get(k) or preset[k] for k in ('endpoint', 'model', 'voice', 'language'))
    parts = urlsplit(endpoint)
    if parts.scheme != 'https' or not parts.hostname or parts.username is not None or parts.query or parts.fragment:
        raise ValueError(tr('云端语音服务需要使用 HTTPS 接口地址。'))
    secret = credentials(dict(profile, endpoint=endpoint)) if secret is None else secret
    key = secret.get('key')
    if not key:
        raise ValueError(tr('请先在 TTS 配置中填写 API Key。'))
    parameters = profile.get('parameters') or {}
    headers = {'Content-Type': 'application/json'}
    if provider == 'dashscope':
        body = {'model': model, 'input': {**parameters, 'text': text, 'voice': voice, 'language_type': language}}
        response = _request(endpoint, dict(headers, Authorization='Bearer ' + key), stopped, _json(body))
        try:
            download = urlsplit(json.loads(response)['output']['audio']['url'])
            if not download.hostname or not download.hostname.endswith('.aliyuncs.com') or download.username is not None:
                raise ValueError()
            return _request(urlunsplit(download._replace(scheme='https')), {}, stopped)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(tr('云端语音服务未返回有效音频。')) from error
    if provider == 'azure':
        ssml = (f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang={quoteattr(language)}>'
                f'<voice name={quoteattr(voice)}>{escape(text)}</voice></speak>')
        headers = {'Ocp-Apim-Subscription-Key': key, 'Content-Type': 'application/ssml+xml',
                   'X-Microsoft-OutputFormat': 'riff-24khz-16bit-mono-pcm', 'User-Agent': 'FastCard Maker'}
        return _request(endpoint, headers, stopped, ssml.encode())
    if provider == 'google':
        item = {'type': 'text', 'text': text}
        annotations = {k: parameters[k] for k in ('style', 'pace', 'tone', 'accent') if k in parameters}
        if language.lower() != 'auto':
            annotations['accent'] = language
        if annotations:
            item['annotations'] = [{'type': 'speech_metadata', **annotations}]
        body = {'model': model, 'input': [{'type': 'user_input', 'content': [item]}],
                'response_format': {'type': 'audio'},
                'generation_config': {'speech_config': [{'voice': voice}]}}
        response = _request(endpoint, {**headers, 'x-goog-api-key': key}, stopped, _json(body))
        try:
            pieces = (piece for step in json.loads(response)['steps'] if step.get('type') == 'model_output'
                      for piece in step.get('content', []) if piece.get('type') == 'audio' and piece.get('data'))
            return base64.b64decode(next(pieces)['data'], validate=True)
        except (KeyError, StopIteration, TypeError, ValueError) as error:
            raise ValueError(tr('云端语音服务未返回有效音频。')) from error
    if provider == 'elevenlabs':
        path = parts.path.rstrip('/').rsplit('/', 1)
        base = endpoint.rstrip('/') if path[-1] == 'text-to-speech' else endpoint.rstrip('/').rsplit('/', 1)[0]
        body = {**parameters, 'text': text, 'model_id': model}
        if language.lower() != 'auto' and model != 'eleven_multilingual_v2':
            body['language_code'] = language
        response = _request(f'{base}/{quote(voice, safe="")}?output_format=pcm_24000',
                            {**headers, 'xi-api-key': key}, stopped, _json(body))
        return _wav(response, 24000)
    body = _json({**parameters, 'Text': text, 'TextType': 'text', 'VoiceId': voice, 'Engine': model,
                  'LanguageCode': language, 'OutputFormat': 'pcm', 'SampleRate': '16000'})
    response = _request(endpoint, _polly_headers(endpoint, body, key, secret.get('secret'), secret.get('token')),
                        stopped, body)
    return _wav(response, 16000)
