import json
import subprocess
from types import SimpleNamespace

import pytest

import ai_search_claude as claude
import ai_search_providers as providers


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(claude, 'get_runtime_root', lambda: tmp_path / 'runtime')


def status(logged=True, method='claude.ai'):
    return SimpleNamespace(returncode=0, stdout=json.dumps({
        'loggedIn': logged, 'authMethod': method, 'email': 'name@example.test',
    }))


def event(*records):
    return '\n'.join(json.dumps(record) for record in records)


def valid_events(answer='[문서](https://docs.python.org/3/)'):
    return event(
        {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'name': 'WebSearch', 'id': 's1', 'input': {'query': 'python'}}]}},
        {'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 's1', 'content': [
                {'type': 'text', 'text': json.dumps({'results': [{'title': 'Python', 'url': 'https://docs.python.org/3/'}]})}]}]}},
        {'type': 'result', 'subtype': 'success', 'result': answer, 'modelUsage': {'claude-sonnet': {}}},
    )


def test_login_identity_never_exposes_account(monkeypatch):
    calls = []
    monkeypatch.setattr(claude.subprocess, 'run', lambda args, **kwargs: calls.append((args, kwargs)) or status())
    result = claude.account('/usr/bin/claude', {'HOME': '/home/test', 'ANTHROPIC_API_KEY': 'secret'})
    assert len(result) == 64 and 'example' not in result
    assert calls[0][0] == ['/usr/bin/claude', 'auth', 'status', '--json']
    assert 'ANTHROPIC_API_KEY' not in calls[0][1]['env']


def test_login_requires_subscription(monkeypatch):
    monkeypatch.setattr(claude.subprocess, 'run', lambda *args, **kwargs: status(method='api_key'))
    with pytest.raises(providers.LoginRequired):
        claude.account('/usr/bin/claude', {})


def test_login_uses_private_profile_and_marks_only_after_verification(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[1:3] == ['auth', 'status']:
            return status()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(claude.subprocess, 'run', run)
    claude.connect('/usr/bin/claude', {'HOME': '/home/test', 'ANTHROPIC_API_KEY': 'secret'})
    assert calls[0][0] == ['/usr/bin/claude', 'auth', 'login', '--claudeai']
    assert calls[0][1]['env']['CLAUDE_CONFIG_DIR'] == str(claude.profile())
    assert 'ANTHROPIC_API_KEY' not in calls[0][1]['env']
    assert (claude.profile() / '.active').is_file()
    assert claude.profile().stat().st_mode & 0o777 == 0o700
    assert claude.account('/usr/bin/claude', {})
    assert calls[-1][1]['env']['CLAUDE_CONFIG_DIR'] == str(claude.profile())


def test_failed_login_does_not_select_profile(monkeypatch):
    monkeypatch.setattr(claude.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=1))
    with pytest.raises(ValueError):
        claude.connect('/usr/bin/claude', {})
    assert not (claude.profile() / '.active').exists()


def test_parse_requires_real_search_result_and_matching_answer_link():
    answer, sources, model = claude._parse(valid_events())
    assert '문서' in answer and sources[0]['원문 링크'] == 'https://docs.python.org/3/'
    assert model == 'claude-sonnet'
    with pytest.raises(ValueError, match='출처'):
        claude._parse(valid_events('[거짓](https://fake.example/)'))
    with pytest.raises(ValueError, match='웹 검색'):
        claude._parse(event({'type': 'result', 'subtype': 'success', 'result': '[x](https://example.com)'}))
    with pytest.raises(ValueError, match='출처'):
        claude._parse(event(
            {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'WebSearch', 'id': 's1'}]}},
            {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'different', 'content': [
                {'url': 'https://docs.python.org/3/'}]}]}},
            {'type': 'result', 'subtype': 'success', 'result': '[x](https://docs.python.org/3/)'},
        ))


def test_auth_and_rate_errors_are_safe():
    with pytest.raises(providers.LoginRequired):
        claude._parse(event({'type': 'result', 'is_error': True, 'result': 'OAuth expired SECRET'}))
    with pytest.raises(providers.SearchRateLimited) as error:
        claude._parse(event({'type': 'result', 'is_error': True, 'result': '429 SECRET'}))
    assert 'SECRET' not in str(error.value)


def test_search_has_only_websearch_and_safe_sources(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout=valid_events(), stderr='')

    monkeypatch.setattr(claude.subprocess, 'run', run)
    answer, sources, model = claude.search('/usr/bin/claude', {'HOME': '/home/test', 'ANTHROPIC_API_KEY': 'secret'},
                                           'claude-sonnet', [{'role': 'user', 'content': 'python'}])
    args, options = calls[0]
    assert '--restricted' in args and '--safe-mode' in args and '--strict-mcp-config' in args
    assert args[args.index('--tools') + 1] == 'WebSearch'
    assert args[args.index('--permission-mode') + 1] == 'dontAsk'
    assert '--no-session-persistence' in args and '--no-chrome' in args
    assert options['cwd'].startswith(('/var/', '/tmp/'))
    assert 'ANTHROPIC_API_KEY' not in options['env']
    assert sources and answer and model == 'claude-sonnet'


def test_search_fails_closed_on_timeout(monkeypatch):
    monkeypatch.setattr(claude.subprocess, 'run', lambda *args, **kwargs: (_ for _ in ()).throw(subprocess.TimeoutExpired('x', 1)))
    with pytest.raises(ValueError, match='연결하지 못했습니다'):
        claude.search('/usr/bin/claude', {}, '', [{'role': 'user', 'content': 'x'}])


def test_dedicated_profile_symlink_is_refused(tmp_path):
    folder = claude.profile()
    folder.parent.mkdir(parents=True)
    folder.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match='저장 위치'):
        claude.connect('/usr/bin/claude', {})


@pytest.mark.parametrize('diagnostic, error_type', [('401 Unauthorized', 'LoginRequired'), ('429 rate limit', 'SearchRateLimited')])
def test_headless_process_failure_preserves_auth_or_rate_state(monkeypatch, diagnostic, error_type):
    from subprocess import CompletedProcess

    import ai_search_claude
    import ai_search_providers

    monkeypatch.setattr(ai_search_claude.subprocess, 'run', lambda *args, **kwargs: CompletedProcess([], 1, '', diagnostic))
    with pytest.raises(getattr(ai_search_providers, error_type)):
        ai_search_claude.search('/bin/claude', {}, '', [{'role': 'user', 'content': '공개 문서를 검색하세요.'}])


@pytest.mark.parametrize('effort', ['', 'medium', 'max'])
def test_claude_effort_is_forwarded_without_changing_default(monkeypatch, effort):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=valid_events(), stderr='')

    monkeypatch.setattr(claude.subprocess, 'run', run)
    claude.search('/usr/bin/claude', {}, 'claude-sonnet', [{'role': 'user', 'content': 'python'}], effort=effort)
    args = calls[0]
    assert ('--effort' in args) is bool(effort)
    if effort:
        assert args[args.index('--effort') + 1] == effort
    assert '--restricted' in args and args[args.index('--tools') + 1] == 'WebSearch'
