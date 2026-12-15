"""Reference model IDs for text generation.

These are optional suggestions for text generation, not an account-specific
availability list. Users can always enter any model ID their endpoint supports.
"""

MODEL_CATALOG_DATE = '2026-12-14'
MODEL_SOURCES = {
    'openai': 'https://developers.openai.com/api/docs/models/all',
    'deepseek': 'https://api-docs.deepseek.com/api/list-models/',
    'gemini': 'https://ai.google.dev/gemini-api/docs/models',
    'claude': 'https://platform.claude.com/docs/en/models/overview',
    'claude_cli': 'https://code.claude.com/docs/en/model-config',
    'codex_cli': 'https://developers.openai.com/codex/models/',
    'qwen': 'https://help.aliyun.com/zh/model-studio/model-list-text-generation/',
}
_CURRENT = {
    'openai': ('gpt-6.3-astra', 'gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-sol', 'gpt-6.1-terra',
               'gpt-6-astra', 'gpt-6-luna', 'gpt-6-sol', 'gpt-5.6-sol', 'gpt-5.6-terra', 'gpt-5.6-luna'),
    'deepseek': ('deepseek-flash', 'deepseek-v4-pro'),
    'gemini': ('gemini-4-carbon', 'gemini-4-neon', 'gemini-4-hydrogen', 'gemini-3.8-flash',
               'gemini-3.6-flash', 'gemini-3.5-flash-lite', 'gemini-3.1-flash-lite',
               'gemini-3.1-pro-preview', 'gemini-3-flash-preview'),
    'claude': ('claude-fable-5-2', 'claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5'),
    'claude_cli': ('sonnet', 'opus', 'haiku', 'claude-sonnet-5-5', 'claude-opus-5-5', 'claude-haiku-5-5'),
    'codex_cli': ('gpt-6.3-astra', 'gpt-6.2-sol', 'gpt-6.1-terra'),
    'qwen': ('qwen4-35b-a3b', 'qwen4-max', 'qwen3.8-max', 'qwen3.8-flash', 'qwen3.8-27b',
             'qwen3.8-2.4t-a95b', 'qwen3.7-plus', 'qwen3.7-flash', 'qwen3.7-max', 'qwen3.6-plus', 'qwen3.6-flash'),
    'custom': (),
}

# Earlier reference choices remain accessible without crowding the primary list.
_LEGACY = {
    'openai': ('gpt-5.5', 'gpt-5.5-pro', 'gpt-5.4', 'gpt-5.4-pro', 'gpt-5.4-mini', 'gpt-5.2', 'gpt-5.2-pro', 'gpt-4.1', 'gpt-4o'),
    'deepseek': ('deepseek-v4-flash', 'deepseek-chat', 'deepseek-reasoner'),
    'gemini': ('gemini-4-argon', 'gemini-2.5-pro', 'gemini-2.5-flash', 'gemini-2.5-flash-lite'),
    'claude': ('claude-fable-5-1', 'claude-opus-4-7', 'claude-sonnet-4-6', 'claude-haiku-4-5'),
    'claude_cli': (),
    'codex_cli': (),
    'qwen': ('qwen3.6-27b', 'qwen3.5-plus', 'qwen3.5-flash', 'qwen-plus', 'qwen-max', 'qwen-flash'),
    'custom': (),
}

_LIMIT = 10
MODEL_SUGGESTIONS = {key: ids[:_LIMIT] for key, ids in _CURRENT.items()}
OTHER_MODELS = {key: ids[_LIMIT:] + _LEGACY[key] for key, ids in _CURRENT.items()}
