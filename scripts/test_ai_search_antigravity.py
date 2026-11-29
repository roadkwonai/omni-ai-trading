import sys

import pytest

import ai_search_antigravity as agy
from ai_search_providers import LoginRequired


def fake_cli(tmp_path, action):
    path = tmp_path / 'agy'
    path.write_text(f'''#!{sys.executable}
import json, os, select, sys
first = json.loads(sys.stdin.readline())
assert first['method'] == 'initialize'
print(json.dumps({{"jsonrpc": "2.0", "id": 1, "result": {{"authMethods": [{{"id": "oauth-personal"}}]}}}}), flush=True)
second = json.loads(sys.stdin.readline())
assert second['method'] == {action!r}
assert 'GEMINI_API_KEY' not in os.environ
if {action!r} == 'authenticate':
    assert second['params'] == {{"methodId": "oauth-personal"}}
    assert not select.select([sys.stdin], [], [], 0.1)[0], 'stdin must remain open'
    result = {{}}
else:
    assert second['params']['mcpServers'] == []
    result = {{"sessionId": "session-1"}}
print(json.dumps({{"jsonrpc": "2.0", "id": 2, "result": result}}), flush=True)
''')
    path.chmod(0o700)
    return str(path)


def test_account_uses_cached_session_without_auth_request(tmp_path):
    binary = fake_cli(tmp_path, 'session/new')
    assert agy.account(binary, {'HOME': str(tmp_path), 'GEMINI_API_KEY': 'secret'}) == 'antigravity-oauth-session'


def test_connect_keeps_stdin_open_until_oauth_response(tmp_path):
    binary = fake_cli(tmp_path, 'authenticate')
    agy.connect(binary, {'HOME': str(tmp_path)})


def test_account_distinguishes_missing_authentication(tmp_path):
    binary = tmp_path / 'agy'
    binary.write_text(f'''#!{sys.executable}
import json, sys
json.loads(sys.stdin.readline())
print(json.dumps({{"id": 1, "result": {{"authMethods": [{{"id": "oauth-personal"}}]}}}}), flush=True)
json.loads(sys.stdin.readline())
print(json.dumps({{"id": 2, "error": {{"code": -32000, "message": "Authentication required"}}}}), flush=True)
''')
    binary.chmod(0o700)
    with pytest.raises(LoginRequired, match='Google 계정'):
        agy.account(str(binary), {'HOME': str(tmp_path)})


def test_other_server_errors_do_not_masquerade_as_login_required(tmp_path):
    binary = tmp_path / 'agy'
    binary.write_text(f'''#!{sys.executable}
import json, sys
json.loads(sys.stdin.readline())
print(json.dumps({{"id": 1, "result": {{"authMethods": [{{"id": "oauth-personal"}}]}}}}), flush=True)
json.loads(sys.stdin.readline())
print(json.dumps({{"id": 2, "error": {{"code": -32000, "message": "service unavailable"}}}}), flush=True)
''')
    binary.chmod(0o700)
    with pytest.raises(ValueError) as error:
        agy.account(str(binary), {'HOME': str(tmp_path)})
    assert not isinstance(error.value, LoginRequired)


def test_timeout_is_bounded_and_does_not_leak(tmp_path, monkeypatch):
    binary = tmp_path / 'agy'
    binary.write_text(f'#!{sys.executable}\nimport time\ntime.sleep(3)\n')
    binary.chmod(0o700)
    monkeypatch.setattr(agy, 'STATUS_TIMEOUT', 0.1)
    with pytest.raises(ValueError, match='초과'):
        agy.account(str(binary), {'HOME': str(tmp_path)})


def test_session_binding_tracks_account_metadata_without_reading_file(tmp_path, monkeypatch):
    account_file = tmp_path / '.gemini' / 'google_accounts.json'
    account_file.parent.mkdir()
    account_file.write_text('private-data-one')
    binary = fake_cli(tmp_path, 'session/new')
    env = {'HOME': str(tmp_path)}
    monkeypatch.setattr('pathlib.Path.read_text', lambda *a, **k: pytest.fail('account contents must not be read'))
    first = agy.session_binding(env)
    assert first and first.startswith(agy.SESSION_PREFIX)
    assert agy.account(binary, env) == first
    assert agy.session_binding(env) == first
    account_file.write_text('private-data-two with different size')
    assert agy.session_binding(env) != first


def test_session_binding_requires_regular_metadata_file(tmp_path):
    env = {'HOME': str(tmp_path)}
    assert agy.session_binding({}) is None
    assert agy.session_binding({'HOME': 'relative'}) is None
    assert agy.session_binding(env) is None
    directory = tmp_path / '.gemini'
    directory.mkdir()
    target = tmp_path / 'target'
    target.write_text('private')
    (directory / 'google_accounts.json').symlink_to(target)
    assert agy.session_binding(env) is None


def test_changed_metadata_during_auth_check_cannot_be_cached(tmp_path, monkeypatch):
    metadata = tmp_path / '.gemini' / 'google_accounts.json'
    metadata.parent.mkdir()
    metadata.write_text('one')
    monkeypatch.setattr(agy, '_request', lambda *a, **k: metadata.write_text('replacement'))
    assert agy.account('/unused', {'HOME': str(tmp_path)}) == 'antigravity-oauth-session'
