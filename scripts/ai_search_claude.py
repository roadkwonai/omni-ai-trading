"""Claude Code subscription authentication and read-only web-search adapter."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import config_store
from src.config.paths import get_runtime_root

MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}\Z')
ENVIRONMENT = ('HOME', 'USER', 'LOGNAME', 'PATH', 'LANG', 'LC_ALL', 'TMPDIR')
AUTH_TIMEOUT = 180
REQUEST_TIMEOUT = 180


def profile() -> Path:
    return get_runtime_root() / 'nhplug' / 'ai-search-claude'


def _environment(env: dict[str, str]) -> dict[str, str]:
    clean = {name: env[name] for name in ENVIRONMENT if name in env}
    folder = profile()
    if not folder.is_symlink() and (folder / '.active').is_file():
        clean['CLAUDE_CONFIG_DIR'] = str(folder)
    return clean


def _account(binary: str, env: dict[str, str]) -> str:
    from ai_search_providers import LoginRequired

    try:
        result = subprocess.run([binary, 'auth', 'status', '--json'], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=10, check=False, encoding='utf-8')
        data = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, TypeError):
        raise ValueError('Claude 로그인 상태를 확인할 수 없습니다.') from None
    if not isinstance(data, dict):
        raise ValueError('Claude 로그인 상태를 확인할 수 없습니다.')
    if result.returncode or not data.get('loggedIn') or data.get('authMethod') != 'claude.ai':
        raise LoginRequired('Claude 구독 계정으로 로그인하세요.')
    identity = data.get('email') or data.get('userId')
    if not isinstance(identity, str) or not identity.strip():
        raise ValueError('Claude 로그인 계정을 확인할 수 없습니다.')
    return hashlib.sha256(('omni-ai-search-claude:' + identity).encode()).hexdigest()


def account(binary: str, env: dict[str, str]) -> str:
    return _account(binary, _environment(env))


def connect(binary: str, env: dict[str, str]) -> None:
    """Start Anthropic's unchanged login command with a private, search-only profile."""
    if os.name != 'posix':
        raise ValueError('이 운영체제에서는 Claude Code에서 직접 로그인하세요.')
    from src import file_lock

    folder = profile()
    try:
        if folder.is_symlink():
            raise ValueError('Claude 로그인 저장 위치를 확인하세요.')
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.chmod(0o700)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(folder / '.login.lock', flags, 0o600)
        with os.fdopen(fd, 'r+', encoding='utf-8') as lock:
            try:
                file_lock.lock(lock, blocking=False)
            except BlockingIOError:
                raise ValueError('이미 Claude 로그인을 진행하고 있습니다.') from None
            child_env = {name: env[name] for name in ENVIRONMENT if name in env}
            child_env['CLAUDE_CONFIG_DIR'] = str(folder)
            result = subprocess.run([binary, 'auth', 'login', '--claudeai'], env=child_env, cwd=str(folder),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=AUTH_TIMEOUT, check=False)
            if result.returncode:
                raise ValueError('Claude 로그인을 완료하지 못했습니다. 다시 시도하세요.')
            _account(binary, child_env)
            config_store.write_text(folder / '.active', 'active')
    except subprocess.TimeoutExpired:
        raise ValueError('Claude 로그인 시간이 초과되었습니다. 다시 시도하세요.') from None
    except OSError as exc:
        raise ValueError('Claude 로그인 프로그램을 실행하지 못했습니다.') from exc


def _collect(value, observed: set[str]) -> None:
    from ai_search_providers import _source_url

    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return
    if isinstance(value, list):
        for item in value:
            _collect(item, observed)
    elif isinstance(value, dict):
        url = value.get('url')
        if isinstance(url, str) and not value.get('error'):
            observed.add(_source_url(url))
        for key in ('content', 'results', 'sources', 'links', 'text'):
            if key in value:
                _collect(value[key], observed)


def _raise_provider_error(message: str) -> None:
    from ai_search_providers import AUTH_FAILURE, LoginRequired, SearchRateLimited

    if re.search(r'\b429\b|rate[ _-]?limit|usage limit', message, re.I):
        raise SearchRateLimited('Claude 사용량 제한에 도달했습니다. 잠시 뒤 다시 시도하세요.')
    if AUTH_FAILURE.search(message) or re.search(r'\b401\b|run .?claude auth login|not logged in|oauth.{0,24}expired', message, re.I):
        raise LoginRequired('Claude 로그인이 만료됐습니다. 다시 로그인하세요.')


def _parse(output: str) -> tuple[str, list[dict[str, str]], str | None]:
    from ai_search_providers import LoginRequired, SearchRateLimited, _sources

    searches, observed, answer, used_model = set(), set(), None, None
    complete = False
    try:
        for line in output.splitlines():
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError
            if event.get('type') == 'system' and event.get('subtype') == 'init':
                model = event.get('model')
                if isinstance(model, str) and MODEL.fullmatch(model):
                    used_model = model
            if event.get('type') == 'result':
                if event.get('is_error') or event.get('subtype') != 'success':
                    _raise_provider_error(str(event.get('result') or ''))
                    raise ValueError
                answer, complete = event.get('result'), True
                usage = event.get('modelUsage')
                if used_model is None and isinstance(usage, dict) and len(usage) == 1:
                    model = next(iter(usage))
                    if isinstance(model, str) and MODEL.fullmatch(model):
                        used_model = model
            message = event.get('message')
            if not isinstance(message, dict):
                continue
            blocks = message.get('content')
            if not isinstance(blocks, list):
                continue
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'tool_use':
                    if block.get('name') != 'WebSearch' or not isinstance(block.get('id'), str):
                        raise ValueError
                    searches.add(block['id'])
                if block.get('type') == 'tool_result' and block.get('tool_use_id') in searches and not block.get('is_error'):
                    _collect(block.get('content'), observed)
                    _collect(event.get('tool_use_result'), observed)
    except (SearchRateLimited, LoginRequired):
        raise
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Claude 검색 결과를 확인하지 못했습니다.') from None
    if not complete or not searches or not isinstance(answer, str) or not answer.strip():
        raise ValueError('Claude의 웹 검색과 답변을 확인하지 못했습니다.')
    answer, sources = _sources(answer, observed)
    if not sources:
        raise ValueError('Claude 답변에 검색 결과에서 확인된 출처 링크가 없습니다.')
    return answer.strip(), sources, used_model


def search(binary: str, env: dict[str, str], model: str, messages: list[dict[str, str]], *, effort: str = '') -> tuple[str, list[dict[str, str]], str | None]:
    from ai_search_options import validate_effort
    from ai_search_providers import LoginRequired, SearchRateLimited

    validate_effort('claude', effort)
    if model and not MODEL.fullmatch(model):
        raise ValueError('모델 ID가 올바르지 않습니다.')
    if not messages or any(not isinstance(m, dict) or m.get('role') not in ('user', 'assistant')
                           or not isinstance(m.get('content'), str) for m in messages):
        raise ValueError('검색 질문 형식이 올바르지 않습니다.')
    settings = json.dumps({'permissions': {'allow': ['WebSearch']}, 'disableAllHooks': True})
    with tempfile.TemporaryDirectory(prefix='omni-claude-search-') as work:
        args = [binary, '-p', '--restricted', '--safe-mode', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
                '--setting-sources', '', '--settings', settings, '--tools', 'WebSearch', '--allowedTools', 'WebSearch',
                '--permission-mode', 'dontAsk', '--no-session-persistence', '--disable-slash-commands',
                '--no-chrome', '--output-format', 'stream-json', '--verbose']
        if model:
            args.extend(('--model', model))
        if effort:
            args.extend(('--effort', effort))
        prompt = ('반드시 WebSearch 도구로 공개 웹을 검색하고 검색 결과의 원문 링크를 답변에 포함하세요. '
                  '검색 결과나 출처를 찾지 못하면 명시하세요. 대화 내용:\n' + json.dumps(messages, ensure_ascii=False))
        try:
            result = subprocess.run(args, input=prompt, capture_output=True, text=True, cwd=work,
                                    env=_environment(env), timeout=REQUEST_TIMEOUT, check=False, encoding='utf-8')
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError('Claude 웹 검색에 연결하지 못했습니다.') from None
    if result.returncode:
        _raise_provider_error(result.stderr)
        try:
            _parse(result.stdout)
        except (LoginRequired, SearchRateLimited):
            raise
        except ValueError:
            pass
        raise ValueError('Claude 웹 검색 요청이 실패했습니다. 로그인과 사용량을 확인하세요.')
    return _parse(result.stdout)
