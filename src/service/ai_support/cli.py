"""Text-only Claude Code and Codex transports. No command lines from profiles."""
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time

from ...translations import text as tr


CLI = {'claude_cli': 'claude', 'codex_cli': 'codex'}
_slots = threading.BoundedSemaphore(2)


def executable(provider):
    """Only resolve fixed names in absolute program directories, never the current folder."""
    name = CLI[provider] + ('.exe' if os.name == 'nt' else '')
    paths = [Path(p.strip('"')) for p in os.get_exec_path()]
    paths.append(Path.home() / '.local' / 'bin')
    if os.name != 'nt':
        paths.extend((Path('/opt/homebrew/bin'), Path('/usr/local/bin')))
    for folder in paths:
        path = folder / name
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def validate_model(model):
    if not isinstance(model, str) or (model and not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._:/\[\]-]{0,199}', model)):
        raise ValueError(tr('请填写有效的 CLI 模型名，或留空使用默认模型。'))


def command(provider, path, model):
    validate_model(model)
    selection = ['--model', model] if model else []
    if provider == 'claude_cli':
        return [path, '-p', '--safe-mode', '--tools', '', '--strict-mcp-config',
                '--disable-slash-commands', '--no-session-persistence', '--permission-mode', 'dontAsk',
                '--output-format', 'stream-json', '--verbose', '--include-partial-messages', *selection]
    return [path, 'exec', '--json', '--ephemeral', '--skip-git-repo-check', '--ignore-user-config',
            '--sandbox', 'read-only', '--disable', 'shell_tool', '--disable', 'apps',
            '--disable', 'plugins', '--disable', 'multi_agent', '-c', 'web_search="disabled"',
            *selection, '-']


def _failure():
    from ..ai import AIError
    return AIError(tr('CLI 调用失败。请在终端检查登录状态、CLI 版本、模型权限和额度。'), code='cli_failed')


def _collect(process, provider, timeout, cancelled, on_delta, lines):
    from ..ai import AIError
    deadline = time.monotonic() + timeout
    text = ''
    complete = streamed = eof = False
    while not eof or process.poll() is None:
        if cancelled and cancelled():
            raise AIError(tr('AI 任务已取消。'), code='cancelled')
        if time.monotonic() >= deadline:
            raise AIError(tr('CLI 等待输出超时，已停止本次请求。'), code='read_timeout')
        try:
            raw = lines.get(timeout=0.1)
        except queue.Empty:
            continue
        if raw is None:
            eof = True
            continue
        try:
            event = json.loads(raw)
        except (ValueError, UnicodeError):
            continue  # Ignore banners. Never put raw output or diagnostics in a note.
        if not isinstance(event, dict):
            continue
        deadline = time.monotonic() + timeout
        kind = event.get('type')
        if provider == 'claude_cli':
            if kind == 'stream_event':
                chunk = event.get('event') or {}
                delta = chunk.get('delta') or {}
                if delta.get('type') == 'text_delta' and on_delta and isinstance(delta.get('text'), str):
                    streamed = True
                    on_delta(delta['text'])
            elif kind == 'result':
                if event.get('is_error') or event.get('subtype') != 'success':
                    raise _failure()
                text = event.get('result')
                complete = True
        elif kind == 'item.completed':
            item = event.get('item') or {}
            if item.get('type') == 'agent_message':
                text = item.get('text')
        elif kind == 'turn.completed':
            complete = True
        elif kind == 'turn.failed':
            raise _failure()
    if process.returncode or not complete or not isinstance(text, str) or not text.strip():
        raise _failure()
    if on_delta and not streamed:
        on_delta(text)
    return text


def _exchange(args, provider, payload, cwd, timeout, cancelled, on_delta):
    lines = queue.SimpleQueue()
    # Stdin may exceed pipe capacity, so cancellation must also work during writes.
    data = ('Answer the final user message directly. Follow the instructions in the JSON. '
            'Return only the requested answer, without progress messages or tool use.\n'
            + json.dumps(payload, ensure_ascii=False)).encode('utf-8')
    with subprocess.Popen(args, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, shell=False,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
        def write():
            try:
                with process.stdin:
                    process.stdin.write(data)
            except (OSError, ValueError):
                pass

        def read():
            try:
                for line in process.stdout:
                    lines.put(line)
            except (OSError, ValueError):
                pass
            finally:
                lines.put(None)

        reader = threading.Thread(target=read, daemon=True)
        writer = threading.Thread(target=write, daemon=True)
        reader.start()
        writer.start()
        try:
            return _collect(process, provider, timeout, cancelled, on_delta, lines)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            reader.join(timeout=1)
            writer.join(timeout=1)


def request(profile, payload, cancelled, on_delta, limiter):
    from ..ai import AIError
    from . import diagnostics
    provider = profile['provider']
    path = executable(provider)
    if not path:
        raise AIError(tr('未找到 %s，请安装 CLI 并重启 Anki。') % CLI[provider], code='cli_missing')
    args = command(provider, path, profile.get('model', ''))
    while not _slots.acquire(timeout=0.1):
        if cancelled and cancelled():
            raise AIError(tr('AI 任务已取消。'), code='cancelled')
    try:
        if not limiter.acquire(cancelled=cancelled):
            raise AIError(tr('AI 任务已取消。'), code='cancelled')
        try:
            if cancelled and cancelled():
                raise AIError(tr('AI 任务已取消。'), code='cancelled')
            diagnostics.dispatched(1)
            with tempfile.TemporaryDirectory(prefix='fastcm-cli-') as cwd:
                return _exchange(args, provider, payload, cwd, int(profile.get('timeout', 600)), cancelled, on_delta)
        except (OSError, subprocess.SubprocessError, AttributeError, TypeError):
            raise _failure() from None
        finally:
            limiter.release()
    finally:
        _slots.release()
