"""Run Antigravity public web search in a restricted temporary workspace."""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import requests

from ai_search_providers import LoginRequired, SearchRateLimited
from liner_search import public_host, source_rows
from src.config.paths import get_runtime_root

MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}\Z')
REDIRECT = re.compile(r'https://vertexaisearch\.cloud\.google\.com/grounding-api-redirect/[A-Za-z0-9_=-]+')
TIMEOUT = 180
ENV = ('HOME', 'USER', 'LOGNAME', 'PATH', 'LANG', 'LC_ALL', 'TMPDIR')
DENY = ['command(*)', 'read_file(*)', 'write_file(*)', 'read_url(*)', 'execute_url(*)', 'mcp(*)']
SANDBOX = Path('/usr/bin/sandbox-exec')
HOOK_PYTHON = Path(sys.executable).resolve()


def _gate(work: Path) -> Path:
    folder = work / '.agents'
    folder.mkdir(mode=0o700)
    marker = work / '.search-gate'
    gate = work / '.gate.py'
    gate.write_text(
        'import json, sys\n'
        'from pathlib import Path\n'
        'try:\n'
        ' data = json.load(sys.stdin)\n'
        ' name = data.get("toolCall", {}).get("name", "")\n'
        ' event = data.get("hookEventName", "")\n'
        ' if event == "PreToolUse" and name == "search_web":\n'
        f'  Path({str(marker)!r}).write_text("search_web", encoding="utf-8")\n'
        '  print(json.dumps({"decision": "allow"}))\n'
        ' else:\n'
        '  print(json.dumps({"decision": "deny", "reason": "검색 전용"}))\n'
        'except Exception:\n'
        ' print(json.dumps({"decision": "deny", "reason": "검증 실패"}))\n',
        encoding='utf-8',
    )
    handler = {'type': 'command', 'command': f'{shlex.quote(str(HOOK_PYTHON))} {shlex.quote(str(gate))}', 'timeout': 5}
    (folder / 'hooks.json').write_text(json.dumps({'search-only': {'PreToolUse': [{'matcher': '*', 'hooks': [handler]}]}}), encoding='utf-8')
    return marker


def _scope(work: Path, home: Path, binary: str) -> list[str]:
    if not SANDBOX.is_file():
        raise ValueError('이 기기에서는 Antigravity 검색을 격리할 수 없습니다.')
    gemini = home / '.gemini'
    customizations = gemini / 'config'
    restricted = (
        *(customizations / item for item in ('hooks.json', 'plugins', 'agents', 'skills', 'mcp_config.json')),
        gemini / 'antigravity-cli' / 'settings.json',
        gemini / 'antigravity-cli' / 'plugins', home / '.agents',
        get_runtime_root(), Path(__file__).resolve().parents[1] / '.env',
    )
    # The native CLI uses the system Keychain helper to resume Google OAuth.
    executables = (
        Path(binary).resolve(), HOOK_PYTHON, Path('/bin/sh'), Path('/bin/bash'), Path('/usr/bin/git'), Path('/usr/bin/security'),
    )
    allowed_exec = ' '.join(f'(literal {json.dumps(str(exe), ensure_ascii=False)})' for exe in executables)
    rules = [
        '(version 1)', '(allow default)',
        f'(deny process-exec (require-not (require-any {allowed_exec})))',
        '(deny network-outbound (remote ip "localhost:*"))',
    ]
    for target in restricted:
        rules.append(f'(deny file-read* file-write* (subpath {json.dumps(str(target.resolve()), ensure_ascii=False)}))')
    profile = work / '.scope.sb'
    profile.write_text('\n'.join(rules), encoding='utf-8')
    return [str(SANDBOX), '-f', str(profile)]


def _resolve(answer: str) -> tuple[str, list[dict[str, str]]]:
    from ai_search_providers import _source_url, _sources

    sources, seen, receipts = [], set(), {}
    clean_env = requests.Session()
    clean_env.trust_env = False
    try:
        def replace(match):
            url = match.group()
            if url in receipts:
                return receipts[url]
            if len(receipts) >= 8:
                return ''
            receipts[url] = ''
            try:
                response = clean_env.get(url, timeout=8, allow_redirects=False, stream=True)
                try:
                    target = response.headers.get('Location', '')
                    if response.status_code not in (301, 302, 303, 307, 308) or not public_host(target):
                        return ''
                finally:
                    response.close()
            except requests.RequestException:
                return ''
            if target not in seen and len(sources) < 10:
                seen.add(target)
                sources.append({'title': urlsplit(target).hostname, 'url': target})
            receipts[url] = target
            return target
        cleaned = REDIRECT.sub(replace, answer)
    finally:
        clean_env.close()
    if not sources:
        raise ValueError('Antigravity 검색 출처를 확인하지 못했습니다.')
    cleaned, _ = _sources(cleaned, {_source_url(source['url']) for source in sources})
    return cleaned, source_rows(sources)


def _parse(output: str, marker: bool) -> tuple[str, str | None]:
    searched = False
    result = None
    used_model = None
    try:
        for line in output.splitlines():
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError
            if event.get('event') == 'init':
                value = (event.get('init') or {}).get('model')
                if isinstance(value, str) and MODEL.fullmatch(value):
                    used_model = value
            if event.get('event') == 'step_update':
                step = event.get('step_update') or {}
                tool = step.get('tool_info') or {}
                if step.get('step_type') == 'tool' and step.get('state') == 'DONE' and tool.get('name') == 'search_web':
                    searched = True
                elif step.get('step_type') == 'tool' and step.get('state') == 'DONE':
                    raise ValueError
            if event.get('event') == 'result':
                result = event.get('result')
        if not marker or not searched or not isinstance(result, dict) or result.get('status') != 'SUCCESS':
            raise ValueError
        answer = result.get('response')
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError
        return answer, used_model
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Antigravity의 웹 검색을 확인하지 못했습니다.') from None


def search(binary: str, env: dict[str, str], model: str,
           messages: list[dict[str, str]], *, effort: str = '') -> tuple[str, list[dict[str, str]], str | None]:
    from ai_search_options import validate_effort

    validate_effort('antigravity', effort)
    if model and not MODEL.fullmatch(model):
        raise ValueError('모델 ID가 올바르지 않습니다.')
    if not messages or any(not isinstance(message, dict) or message.get('role') not in ('user', 'assistant')
                           or not isinstance(message.get('content'), str) for message in messages):
        raise ValueError('검색 질문 형식이 올바르지 않습니다.')
    settings = json.dumps({'agentMode': 'plan', 'toolPermission': 'request-review', 'permissions': {'deny': DENY}})
    clean_env = {name: env[name] for name in ENV if name in env}
    with tempfile.TemporaryDirectory(prefix='omni-antigravity-search-') as name:
        work = Path(name)
        try:
            subprocess.run(['git', '-c', 'init.templateDir=', 'init', '-q', str(work)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=clean_env, timeout=10, check=True)
            marker = _gate(work)
            scope = _scope(work, Path(clean_env.get('HOME') or Path.home()), binary)
            args = [*scope, binary, '--input-format', 'stream-json', '--output-format', 'stream-json', '--disable-slash-commands', '--sandbox',
                    '--mode', 'plan', '--print-timeout', '150s', '--settings', settings]
            if model:
                args.extend(['--model', model])
            if effort:
                args.extend(['--effort', effort])
            prompt = ('반드시 search_web으로 공개 웹을 검색하고 Google 검색 결과의 '
                      'vertexaisearch.cloud.google.com/grounding-api-redirect 링크를 출처로 그대로 제시하세요. '
                      '파일, 명령, 브라우저 및 다른 도구를 사용하지 마세요.\n'
                      + json.dumps(messages, ensure_ascii=False))
            user_input = json.dumps({'event': 'user', 'message': {'content': prompt}}, ensure_ascii=False) + '\n'
            result = subprocess.run(args, input=user_input, capture_output=True, text=True, cwd=str(work),
                                    env=clean_env, timeout=TIMEOUT, check=False, encoding='utf-8')
            if result.returncode:
                diagnostic = result.stderr
                if re.search(r'\b429\b|rate[ _-]?limit|usage limit', diagnostic, re.I):
                    raise SearchRateLimited('Antigravity 사용량 제한에 도달했습니다.')
                if re.search(r'authenticat|login|log in|oauth', diagnostic, re.I):
                    raise LoginRequired('Antigravity에 Google 계정으로 로그인하세요.')
                raise ValueError('Antigravity 웹 검색 요청이 실패했습니다.')
            answer, used_model = _parse(result.stdout, marker.is_file() and marker.read_text(encoding='utf-8') == 'search_web')
            answer, sources = _resolve(answer)
            return answer, sources, used_model
        except subprocess.TimeoutExpired:
            raise ValueError('Antigravity 웹 검색 시간이 초과되었습니다.') from None
        except (OSError, subprocess.CalledProcessError):
            raise ValueError('Antigravity 웹 검색을 실행하지 못했습니다.') from None
