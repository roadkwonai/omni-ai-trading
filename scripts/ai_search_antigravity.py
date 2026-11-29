"""Google Antigravity ACP authentication without exposing stored credentials."""
from __future__ import annotations

import json
import hashlib
import os
import select
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from ai_search_providers import LoginRequired

ENV = ('HOME', 'USER', 'LOGNAME', 'PATH', 'LANG', 'LC_ALL', 'TMPDIR')
LOGIN_TIMEOUT = 180
STATUS_TIMEOUT = 15
SESSION_PREFIX = 'agy-account-v1:'


def session_binding(env: dict[str, str]) -> str | None:
    """Identify the local account-selection file without reading credentials or account names."""
    home = env.get('HOME')
    if not home or not Path(home).is_absolute():
        return None
    path = Path(home) / '.gemini' / 'google_accounts.json'
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    values = (str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    digest = hashlib.sha256(json.dumps(values, separators=(',', ':')).encode()).hexdigest()
    return SESSION_PREFIX + digest


def _requests(work: str, *, authenticate: bool) -> list[dict]:
    init = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
        'protocolVersion': 1, 'clientCapabilities': {}, 'clientInfo': {'name': 'omni-ai-search', 'version': '1'},
    }}
    if authenticate:
        action = {'jsonrpc': '2.0', 'id': 2, 'method': 'authenticate', 'params': {'methodId': 'oauth-personal'}}
    else:
        action = {'jsonrpc': '2.0', 'id': 2, 'method': 'session/new', 'params': {'cwd': work, 'mcpServers': []}}
    return [init, action]


def _request(binary: str, env: dict[str, str], *, authenticate: bool) -> dict:
    child_env = {name: env[name] for name in ENV if name in env}
    deadline = time.monotonic() + (LOGIN_TIMEOUT if authenticate else STATUS_TIMEOUT)
    try:
        with tempfile.TemporaryDirectory(prefix='omni-antigravity-acp-') as work:
            messages = _requests(work, authenticate=authenticate)
            with subprocess.Popen(
                [binary, 'acp', '--stdio', '--sandbox', '--include-default-customizations=false'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=work, env=child_env,
            ) as proc:
                try:
                    pending = b''

                    def exchange(message):
                        nonlocal pending
                        assert proc.stdin is not None and proc.stdout is not None
                        proc.stdin.write((json.dumps(message) + '\n').encode())
                        proc.stdin.flush()
                        while (remaining := deadline - time.monotonic()) > 0:
                            if b'\n' not in pending:
                                if not select.select([proc.stdout], [], [], remaining)[0]:
                                    break
                                data = os.read(proc.stdout.fileno(), 65536)
                                if not data:
                                    raise ValueError
                                pending += data
                                if len(pending) > 1024 * 1024:
                                    raise ValueError
                            while b'\n' in pending:
                                line, pending = pending.split(b'\n', 1)
                                event = json.loads(line)
                                if isinstance(event, dict) and event.get('id') == message['id']:
                                    return event
                        raise TimeoutError

                    init = exchange(messages[0])
                    if not isinstance(init.get('result'), dict):
                        raise ValueError
                    methods = init['result'].get('authMethods', [])
                    if not any(isinstance(item, dict) and item.get('id') == 'oauth-personal' for item in methods):
                        raise ValueError
                    response = exchange(messages[1])
                    if error := response.get('error'):
                        if (isinstance(error, dict) and error.get('code') == -32000 and
                                'authentication required' in str(error.get('message', '')).lower()):
                            raise LoginRequired('Antigravity에 Google 계정으로 로그인하세요.')
                        raise ValueError
                    if not isinstance(response.get('result'), dict):
                        raise ValueError
                    if not authenticate and not isinstance(response['result'].get('sessionId'), str):
                        raise ValueError
                    return response['result']
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
    except LoginRequired:
        raise
    except TimeoutError:
        raise ValueError('Antigravity 인증 확인 시간이 초과되었습니다.') from None
    except OSError:
        raise ValueError('Antigravity CLI를 실행하지 못했습니다.') from None
    except (TypeError, ValueError):
        raise ValueError('Antigravity 인증 응답을 확인하지 못했습니다.') from None


def connect(binary: str, env: dict[str, str]) -> None:
    """Start Google's personal-account browser OAuth after an explicit action."""
    _request(binary, env, authenticate=True)


def account(binary: str, env: dict[str, str]) -> str:
    """Check a cached Google login through an ACP session; no account identifier is exposed."""
    previous = session_binding(env)
    _request(binary, env, authenticate=False)
    if previous and previous == session_binding(env):
        return previous
    return 'antigravity-oauth-session'
