"""Subscription search adapters with explicit authentication and search evidence."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from urllib.parse import urldefrag

from liner_search import public_host, source_rows
from schedule_dispatch import executable
from schedule_migration import _codex_account

MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}\Z')
LINK = re.compile(r'\[([^\]\n]+)\]\((https?://[^\s)]+)\)|(?<!\()(https?://[^\s<>\]"\')]+)')
ENV = ('HOME', 'USER', 'LOGNAME', 'PATH', 'LANG', 'LC_ALL', 'TMPDIR')
AUTH_FAILURE = re.compile(r'401\s+unauthorized|invalid_grant|authentication required|run `?codex login|log in again|token.{0,15}expired', re.I)
NATIVE = {'codex': 'Codex', 'claude': 'Claude', 'antigravity': 'Antigravity'}
LOCAL_ONLY = frozenset({'claude', 'antigravity'})


class SearchRateLimited(ValueError):
    """The CLI reported a provider rate limit without a reliable retry time."""

    retry_after = None


class LoginRequired(ValueError):
    """The local CLI has no subscription login."""


class SearchVerificationError(ValueError):
    """A provider failure with a stable non-secret reason for status persistence."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def _binary(provider: str) -> str:
    label = NATIVE.get(provider)
    if not label:
        raise ValueError('지원하지 않는 AI 검색 제공자입니다.')
    binary = executable(label)
    if not binary:
        raise ValueError(f'{label} CLI를 설치하세요.')
    return binary


def connect(provider: str) -> None:
    binary = _binary(provider)
    env = _environment()
    if provider == 'claude':
        from ai_search_claude import connect as register
    elif provider == 'antigravity':
        from ai_search_antigravity import connect as register
    else:
        from ai_search_oauth import login_codex as register
    register(binary, env)


def _environment():
    return {name: os.environ[name] for name in ENV if name in os.environ}


def _codex_environment():
    from ai_search_oauth import codex_home, use_codex_home

    env = _environment()
    if use_codex_home():
        env['CODEX_HOME'] = str(codex_home())
    return env


def login(provider: str) -> str:
    binary = _binary(provider)
    if provider == 'claude':
        from ai_search_claude import account

        return account(binary, _environment())
    if provider == 'antigravity':
        from ai_search_antigravity import account

        return account(binary, _environment())
    request = [
        {'id': 0, 'method': 'initialize', 'params': {'clientInfo': {'name': 'omni-ai-search', 'version': '1'}}},
        {'method': 'initialized'},
        {'id': 1, 'method': 'account/read', 'params': {'refreshToken': False}},
    ]
    try:
        account = _codex_account(binary, _codex_environment(), request)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
        raise ValueError('Codex 로그인 상태를 확인할 수 없습니다.') from None
    if not isinstance(account, dict) or account.get('type') != 'chatgpt' or not account.get('email'):
        raise LoginRequired('Codex에 ChatGPT 구독 계정으로 로그인하세요.')
    return hashlib.sha256(('omni-ai-search:' + account['email']).encode()).hexdigest()


def _source_url(url: str) -> str:
    return urldefrag(url).url.rstrip('/')


def _sources(answer: str, observed: set[str]) -> tuple[str, list[dict[str, str]]]:
    found, seen = [], set()

    def cite(match):
        title, markdown_url, bare_url = match.groups()
        url = (markdown_url or bare_url).rstrip('.,;:!?')
        host = public_host(url)
        if not host or _source_url(url) not in observed:
            return title or ''
        if url not in seen:
            seen.add(url)
            found.append({'title': title or host, 'url': url})
        return match.group()

    cleaned = LINK.sub(cite, answer)
    return cleaned, source_rows(found[:10])


def _parse(output: str) -> tuple[str, list[dict[str, str]], str | None]:
    answer, used_model, searched, complete = None, None, False, False
    observed = set()
    try:
        for line in output.splitlines():
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError
            if event.get('type') in ('turn.failed', 'error') and re.search(
                r'\b429\b|rate[ _-]?limit|usage limit', json.dumps(event), re.I
            ):
                raise SearchRateLimited('Codex 사용량 제한에 도달했습니다. 잠시 뒤 다시 시도하세요.')
            if event.get('type') == 'turn.failed' or event.get('type') == 'error':
                if AUTH_FAILURE.search(json.dumps(event)):
                    raise LoginRequired('Codex 로그인이 만료됐습니다. 다시 로그인하세요.')
                raise ValueError
            if event.get('type') == 'turn.completed':
                complete = True
            if isinstance(event.get('model'), str) and MODEL.fullmatch(event['model']):
                used_model = event['model']
            item = event.get('item') or {}
            if event.get('type') != 'item.completed' or not isinstance(item, dict):
                continue
            if item.get('type') == 'web_search':
                action = item.get('action')
                action = action if isinstance(action, dict) else {}
                query = item.get('query')
                if isinstance(query, str) and query.strip() and action.get('type', 'search') == 'search':
                    searched = True
                results = item.get('results')
                if isinstance(results, list):
                    observed.update(_source_url(result['url']) for result in results if isinstance(result, dict)
                                    and isinstance(result.get('url'), str) and not result.get('error'))
                elif action.get('type') in ('open_page', 'find_in_page') and isinstance(action.get('url'), str):
                    observed.add(_source_url(action['url']))
            elif item.get('type') == 'agent_message':
                answer = item.get('text')
    except (SearchRateLimited, LoginRequired):
        raise
    except (ValueError, TypeError):
        raise SearchVerificationError('failed', 'Codex 검색 응답을 읽을 수 없습니다.') from None
    if not complete or not searched or not isinstance(answer, str) or not answer.strip():
        raise SearchVerificationError('no_search', 'Codex가 웹 검색을 완료하지 못했습니다.')
    answer, sources = _sources(answer, observed)
    if not sources:
        raise SearchVerificationError('no_sources', 'Codex 검색 결과에서 답변의 출처를 확인하지 못했습니다.')
    return answer.strip(), sources, used_model


def query(provider: str, model: str, messages: list[dict[str, str]], *, effort: str = '') -> tuple[str, list[dict[str, str]], str | None]:
    from ai_search_options import validate_effort

    validate_effort(provider, effort)
    if model and not MODEL.fullmatch(model):
        raise ValueError('모델 ID가 올바르지 않습니다.')
    if not messages or any(not isinstance(m, dict) or m.get('role') not in ('user', 'assistant')
                           or not isinstance(m.get('content'), str) for m in messages):
        raise ValueError('검색 질문 형식이 올바르지 않습니다.')
    binary = _binary(provider)
    if provider == 'claude':
        from ai_search_claude import search

        return search(binary, _environment(), model, messages, effort=effort) if effort else search(binary, _environment(), model, messages)
    if provider == 'antigravity':
        from ai_search_antigravity_web import search

        return search(binary, _environment(), model, messages, effort=effort) if effort else search(binary, _environment(), model, messages)
    env = _codex_environment()
    disabled = ('shell_tool', 'view_image', 'image_generation', 'apps', 'plugins', 'remote_plugin',
                'browser_use', 'browser_use_external', 'computer_use', 'multi_agent', 'hooks', 'goals',
                'code_mode_only', 'unified_exec', 'skill_search', 'memories')
    with tempfile.TemporaryDirectory(prefix='omni-ai-search-') as work:
        args = [binary, 'exec', '-C', work, '--ignore-user-config', '--ignore-rules', '--strict-config', '--skip-git-repo-check',
                '--ephemeral', '--json', '-s', 'read-only', '-c', 'approval_policy="never"',
                '-c', 'web_search="live"',
                '--enable', 'code_mode', '--enable', 'code_mode_host', '--enable', 'standalone_web_search',
                '-c', 'forced_login_method="chatgpt"', '-c', 'project_doc_max_bytes=0',
                *[part for feature in disabled for part in ('--disable', feature)]]
        if 'CODEX_HOME' in env:
            args.extend(('-c', 'cli_auth_credentials_store="file"'))
        if model:
            args.extend(('-m', model))
        if effort:
            args.extend(('-c', f'model_reasoning_effort="{effort}"'))
        args.append('-')
        prompt = ('실시간 웹 검색을 실행하고 검색 결과에서 근거로 삼을 원문을 열어 확인하세요. '
                  '확인한 원문 URL을 마크다운 링크로 표시하세요. '
                  '링크를 확인하지 못하면 그 사실을 밝히세요. 아래는 대화 내용입니다.\n'
                  + json.dumps(messages, ensure_ascii=False))
        try:
            proc = subprocess.run(args, input=prompt, capture_output=True, text=True, cwd=work,
                                  env=env, timeout=180, encoding='utf-8')
        except (OSError, subprocess.TimeoutExpired):
            raise SearchVerificationError('failed', 'Codex 웹 검색에 연결하지 못했습니다.') from None
    if proc.returncode and re.search(r'\b429\b|rate[ _-]?limit|usage limit', proc.stdout + proc.stderr, re.I):
        raise SearchRateLimited('Codex 사용량 제한에 도달했습니다. 잠시 뒤 다시 시도하세요.')
    if proc.returncode:
        if AUTH_FAILURE.search(proc.stdout + proc.stderr):
            raise LoginRequired('Codex 로그인이 만료됐습니다. 다시 로그인하세요.')
        raise SearchVerificationError('failed', 'Codex 웹 검색 요청이 실패했습니다. 로그인과 사용량을 확인하세요.')
    return _parse(proc.stdout)
