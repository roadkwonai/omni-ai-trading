import json
import subprocess

import pytest

from cli_anything.omni_trading.core import chat_providers as providers


RESPONSE = {'reply': '확인했습니다.', 'intent': 'answer', 'topic': None, 'symbol': None, 'side': None,
            'qty': None, 'amount_krw': None, 'all_shares': False}


@pytest.mark.parametrize('provider', list(providers.PROVIDERS))
def test_each_provider_receives_only_clean_environment_and_returns_json(home, monkeypatch, provider):
    import schedule_dispatch
    from cli_anything.omni_trading.utils import omni_backend

    monkeypatch.setattr(schedule_dispatch, 'executable', lambda name: '/mock/' + name)
    monkeypatch.setenv('OMNI_DISCORD_TOKEN', 'secret-not-in-child')
    monkeypatch.setenv('JEV_API_KEY', 'secret-not-in-child')
    if provider == 'antigravity':
        import ai_search_antigravity_web
        monkeypatch.setattr(ai_search_antigravity_web, '_scope', lambda work, home, binary: [])
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        assert 'OMNI_DISCORD_TOKEN' not in kwargs['env']
        assert 'JEV_API_KEY' not in kwargs['env']
        if args[0] == 'git':
            return subprocess.CompletedProcess(args, 0, '', '')
        if provider == 'codex':
            assert '--ignore-user-config' in args and '--output-schema' in args
            assert all(name in args for name in providers.NO_TOOLS)
            stdout = '\n'.join(json.dumps(event) for event in [
                {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps(RESPONSE)}},
                {'type': 'turn.completed'},
            ])
        elif provider == 'claude':
            assert args[args.index('--tools') + 1] == ''
            assert '--strict-mcp-config' in args and '--json-schema' in args
            stdout = json.dumps({'subtype': 'success', 'is_error': False, 'structured_output': RESPONSE})
        else:
            assert '--sandbox' in args and '--json-schema' in args
            folder = __import__('pathlib').Path(kwargs['cwd']) / '.agents'
            hook = json.loads((folder / 'hooks.json').read_text())
            assert hook['no-tools']['PreToolUse'][0]['matcher'] == '*'
            agent = args[args.index('--agent') + 1]
            definition = (folder / 'agents' / f'{agent}.md').read_text()
            assert 'tools: []' in definition and 'commandExecutionPolicy: off' in definition
            assert 'excludeDefaultComponents: true' in definition
            stdout = json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': json.dumps(RESPONSE)}})
        return subprocess.CompletedProcess(args, 0, stdout, '')

    monkeypatch.setattr(subprocess, 'run', run)
    monkeypatch.setattr(providers, 'run_cli', run)
    assert providers.ask(provider, {'task': '확인', 'history': [], 'context': {}}) == RESPONSE
    actual = calls[-1][1]
    assert actual['timeout'] == providers.TIMEOUT and actual['input_text']
    assert (actual['max_output'], actual['max_rss']) == (providers.MAX_OUTPUT, providers.MAX_RSS)
    assert all('secret-not-in-child' not in str(part) for part in calls[-1][0])


@pytest.mark.parametrize('provider,stdout', [
    ('codex', '{"type":"turn.completed"}'),
    ('claude', '{"subtype":"success","result":"not-json"}'),
    ('antigravity', '{"event":"result","result":{"status":"SUCCESS","response":"[]"}}'),
    ('antigravity', '{"event":"step_update","step_update":{"step_type":"tool"}}'),
])
def test_malformed_or_tool_using_output_is_rejected(home, monkeypatch, provider, stdout):
    import schedule_dispatch
    monkeypatch.setattr(schedule_dispatch, 'executable', lambda name: '/mock/cli')
    if provider == 'antigravity':
        import ai_search_antigravity_web
        monkeypatch.setattr(ai_search_antigravity_web, '_scope', lambda work, home, binary: [])
    monkeypatch.setattr(subprocess, 'run', lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout, ''))
    monkeypatch.setattr(providers, 'run_cli', lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout, ''))
    with pytest.raises(providers.ProviderError):
        providers.ask(provider, {'task': '테스트'})


def test_rate_limit_authentication_and_timeout_hide_diagnostics(home, monkeypatch):
    import schedule_dispatch
    monkeypatch.setattr(schedule_dispatch, 'executable', lambda name: '/mock/cli')
    for diagnostic, retryable in [('429 secret-token', True), ('401 secret-token', False)]:
        monkeypatch.setattr(providers, 'run_cli', lambda args, **kw: subprocess.CompletedProcess(args, 1, '', diagnostic))
        with pytest.raises(providers.ProviderError) as error:
            providers.ask('codex', {'task': '테스트'})
        assert error.value.retryable is retryable
        assert 'secret-token' not in str(error.value)
    monkeypatch.setattr(providers, 'run_cli', lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired('cli', 1)))
    with pytest.raises(providers.ProviderError) as error:
        providers.ask('codex', {'task': '테스트'})
    assert error.value.retryable is True


@pytest.mark.parametrize(('limit', 'detail'), [('output', '출력 한도'), ('memory', '메모리 한도'), ('monitor', '메모리 사용량')])
def test_process_limit_is_retryable_and_never_exposes_raw_output(home, monkeypatch, limit, detail):
    import schedule_dispatch
    monkeypatch.setattr(schedule_dispatch, 'executable', lambda name: '/mock/cli')

    def blocked(*args, **kwargs):
        raise providers.ProcessLimit(limit)

    monkeypatch.setattr(providers, 'run_cli', blocked)
    with pytest.raises(providers.ProviderError, match=detail) as error:
        providers.ask('codex', {'task': '합성 비밀 내용'})
    assert error.value.retryable and '합성 비밀 내용' not in str(error.value)


def test_antigravity_uses_explicit_structured_output_when_present():
    event = {'event': 'result', 'result': {'status': 'SUCCESS', 'response': '보조 설명', 'structured_output': RESPONSE}}
    assert providers._parse_antigravity(json.dumps(event)) == RESPONSE


def test_antigravity_rejects_json_followed_by_conflicting_failure():
    event = {'event': 'result', 'result': {'status': 'SUCCESS',
             'response': json.dumps(RESPONSE) + '\n작업을 정상 종료할 수 없는 상태입니다.'}}
    with pytest.raises(providers.ProviderError):
        providers._parse_antigravity(json.dumps(event))


def test_antigravity_rejects_valid_looking_output_from_an_incomplete_turn():
    event = {'event': 'result', 'result': {'status': 'SUCCESS', 'finished_reason': 'print_timeout',
             'structured_output': RESPONSE}}
    with pytest.raises(providers.ProviderError):
        providers._parse_antigravity(json.dumps(event))


def test_antigravity_collapses_identical_json_copies_with_and_without_fences():
    raw = json.dumps(RESPONSE, ensure_ascii=False)
    event = {'event': 'result', 'result': {'status': 'SUCCESS', 'response': f'```json\n{raw}\n```\n{raw}\n{raw}'}}
    assert providers._parse_antigravity(json.dumps(event)) == RESPONSE


def test_antigravity_rejects_conflicting_json_copies():
    event = {'event': 'result', 'result': {'status': 'SUCCESS',
             'response': json.dumps(RESPONSE) + '\n' + json.dumps({**RESPONSE, 'qty': 3})}}
    with pytest.raises(providers.ProviderError):
        providers._parse_antigravity(json.dumps(event))


@pytest.mark.parametrize('provider', list(providers.PROVIDERS))
@pytest.mark.parametrize('change', [
    {'qty': True},
    {'amount_krw': float('nan')},
    {'intent': 'execute'},
    {'unexpected': 'data'},
    {'reply': None},
])
def test_provider_rejects_invalid_structured_result(home, monkeypatch, provider, change):
    import schedule_dispatch
    monkeypatch.setattr(schedule_dispatch, 'executable', lambda name: '/mock/cli')
    if provider == 'antigravity':
        import ai_search_antigravity_web
        monkeypatch.setattr(ai_search_antigravity_web, '_scope', lambda work, home, binary: [])
    result = {**RESPONSE, **change}

    def run(args, **kw):
        if args[0] == 'git':
            return subprocess.CompletedProcess(args, 0, '', '')
        if provider == 'codex':
            output = '\n'.join(json.dumps(item) for item in [
                {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps(result)}},
                {'type': 'turn.completed'}])
        elif provider == 'claude':
            output = json.dumps({'subtype': 'success', 'structured_output': result})
        else:
            output = json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'structured_output': result}})
        return subprocess.CompletedProcess(args, 0, output, '')

    monkeypatch.setattr(subprocess, 'run', run)
    monkeypatch.setattr(providers, 'run_cli', run)
    with pytest.raises(providers.ProviderError):
        providers.ask(provider, {'task': '테스트'})


def test_codex_rejects_duplicate_result_fields():
    raw = json.dumps(RESPONSE)[:-1] + ', "intent": "plan"}'
    output = '\n'.join(json.dumps(item) for item in [
        {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': raw}},
        {'type': 'turn.completed'}])
    with pytest.raises(providers.ProviderError):
        providers._parse_codex(output)
