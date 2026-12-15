"""User-editable JSON request parameters; no model capability filtering."""
import json
from urllib.parse import urlsplit
from copy import deepcopy
from ...translations import text as tr
from .capabilities import CLAUDE_ADAPTIVE, GEMINI_MIN_LOW, OPENAI_REQUIRES_REASONING
from .cli import CLI

INTERFACE_FORMATS = {'chat': 'Chat Completions', 'responses': 'Responses', 'messages': 'Messages'}


def endpoint_protocol(address):
    path = urlsplit(address).path.rstrip('/')
    for suffix, mode in (('/responses', 'responses'), ('/chat/completions', 'chat'),
                         ('/interactions', 'interactions'), ('/messages', 'messages')):
        if path.endswith(suffix):
            return mode
    return None


def defaults(provider, mode, model=''):
    """Suggest compatible settings in the editor. Never filter user JSON on send."""
    if provider in CLI:
        return {}
    model = model.strip().lower()
    if provider == 'openai' and model.startswith(OPENAI_REQUIRES_REASONING):
        if mode == 'responses':
            return {'stream': True, 'reasoning': {'effort': 'low'}}
        if mode == 'chat':
            return {'stream': True, 'reasoning_effort': 'low'}
    if provider == 'claude' and model.startswith(CLAUDE_ADAPTIVE + ('claude-haiku-5-5',)):
        if mode == 'messages':
            return {'stream': True, 'max_tokens': 4096}
        if mode == 'chat':
            return {'stream': True}
    if provider == 'gemini' and model.startswith(GEMINI_MIN_LOW):
        if mode == 'interactions':
            return {'stream': True, 'generation_config': {'thinking_level': 'low'}}
        if mode == 'chat':
            return {'stream': True, 'reasoning_effort': 'low'}
    if mode == 'interactions':
        return {'stream': True, 'generation_config': {'temperature': 1, 'thinking_level': 'minimal'}}
    if mode == 'messages':
        return {'stream': True, 'temperature': 1, 'thinking': {'type': 'disabled'}, 'max_tokens': 4096}
    data = {'temperature': 1, 'stream': True}
    if provider in ('deepseek', 'claude') and mode == 'chat':
        data['thinking'] = {'type': 'disabled'}
    elif provider == 'qwen' and mode != 'responses':
        data['enable_thinking'] = False
    elif mode == 'responses':
        data['reasoning'] = {'effort': 'none'}
    else:
        data['reasoning_effort'] = 'none'
    return data


def parse_parameters(value):
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return {}
        if not value.startswith('{'):
            value = '{' + value.rstrip().rstrip(',') + '}'
        try:
            value = json.loads(value, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
        except (ValueError, TypeError):
            raise ValueError(tr('自由参数必须是有效的 JSON 对象，可填写完整对象或键值片段。')) from None
    if not isinstance(value, dict):
        raise ValueError(tr('自由参数必须是 JSON 对象。'))
    try:
        json.dumps(value, allow_nan=False)
    except (ValueError, TypeError):
        raise ValueError(tr('自由参数包含无效的 JSON 值。')) from None
    if any(key in value for key in ('model', 'messages', 'input', 'instructions', 'system', 'system_instruction', 'api_key', 'authorization', 'headers')):
        raise ValueError(tr('模型、消息正文和认证由插件填写，请勿在自由参数中覆盖。'))
    if 'stream' in value and type(value['stream']) is not bool:
        raise ValueError(tr('stream 必须为 true 或 false。'))
    return deepcopy(value)


def parameters_for(profile):
    if 'parameters' in profile:
        return parse_parameters(profile['parameters'])
    # Compatibility for existing profiles, preserving explicitly saved values.
    data = {}
    if profile.get('temperature') is not None:
        data['temperature'] = profile['temperature']
    effort = profile.get('reasoning', '')
    if effort:
        provider, mode = profile.get('provider'), profile.get('mode')
        if provider in ('deepseek', 'claude') and mode == 'chat':
            data['thinking'] = {'type': 'disabled' if effort == 'none' else 'enabled'}
            if effort != 'none' and provider == 'deepseek':
                data['reasoning_effort'] = effort
        elif provider == 'qwen' and mode == 'chat':
            data['enable_thinking'] = effort != 'none'
        elif mode == 'responses':
            data['reasoning'] = {'effort': effort}
        else:
            data['reasoning_effort'] = effort
    return data


def endpoint(profile):
    if profile.get('provider') in CLI:
        return ''
    address = profile.get('base_url', '').rstrip('/')
    if profile.get('endpoint_url') or address.endswith(('/responses', '/chat/completions', '/interactions', '/messages')):
        return address
    return address + ('/responses' if profile.get('mode') == 'responses' else '/chat/completions')


def protocol(profile):
    """Explicit custom format wins; otherwise infer from the full endpoint."""
    if profile.get('provider') in CLI:
        return 'cli'
    chosen = profile.get('interface_format')
    if profile.get('provider') == 'custom' and chosen:
        if chosen not in INTERFACE_FORMATS:
            raise ValueError(tr('请选择有效的接口格式。'))
        detected = endpoint_protocol(endpoint(profile))
        if detected and detected != chosen:
            raise ValueError(tr('接口格式与 API 地址后缀不一致，请修改格式或地址。'))
        return chosen
    detected = endpoint_protocol(endpoint(profile))
    if detected:
        return detected
    raise ValueError(tr('无法识别接口地址，请填写以 /responses、/chat/completions、/interactions 或 /messages 结尾的完整地址。'))
