import json
from types import SimpleNamespace

import pytest

import ai_search_providers as providers


def events(*events):
    return '\n'.join(json.dumps(event) for event in events)


def response(answer='[한국거래소](https://www.krx.co.kr/)', search=True):
    values = [{'type': 'item.completed', 'item': {'type': 'agent_message', 'text': answer}},
              {'type': 'turn.completed'}]
    if search:
        values.insert(0, {'type': 'item.completed', 'item': {'type': 'web_search', 'query': '거래소',
                                                               'results': [{'url': 'https://www.krx.co.kr/'}]}})
    return events(*values)


def test_login_requires_subscription(monkeypatch):
    monkeypatch.setattr(providers, 'executable', lambda _: '/bin/codex')
    monkeypatch.setattr(providers, '_codex_account', lambda *_: {'type': 'apiKey', 'email': 'person@example.com'})
    with pytest.raises(ValueError, match='구독 계정'):
        providers.login('codex')
    monkeypatch.setattr(providers, '_codex_account', lambda *_: {'type': 'chatgpt', 'email': 'person@example.com'})
    identity = providers.login('codex')
    assert len(identity) == 64 and 'person' not in identity


def test_antigravity_routes_to_web_adapter(monkeypatch):
    import ai_search_antigravity_web

    monkeypatch.setattr(providers, 'executable', lambda name: '/bin/agy' if name == 'Antigravity' else None)
    monkeypatch.setattr(ai_search_antigravity_web, 'search', lambda binary, env, model, messages: (
        f'{binary} {messages[0]["content"]}', [], model,
    ))
    assert providers.query('antigravity', 'gemini-test', [{'role': 'user', 'content': '공개 자료 검색'}]) == (
        '/bin/agy 공개 자료 검색', [], 'gemini-test',
    )


def test_only_completed_native_search_with_public_sources_is_accepted():
    answer, sources, model = providers._parse(response())
    assert '한국거래소' in answer
    assert sources[0]['원문 링크'] == 'https://www.krx.co.kr/'
    assert model is None
    with pytest.raises(providers.SearchVerificationError, match='웹 검색') as no_search:
        providers._parse(response(search=False))
    assert no_search.value.reason == 'no_search'
    with pytest.raises(ValueError, match='출처'):
        providers._parse(response('[private](http://127.0.0.1/admin)'))
    with pytest.raises(providers.SearchVerificationError, match='출처') as no_sources:
        providers._parse(response('[fabricated](https://example.org/other)'))
    assert no_sources.value.reason == 'no_sources'
    with pytest.raises(ValueError):
        providers._parse(events({'type': 'item.completed', 'item': {'type': 'web_search'}}))


def test_query_uses_isolated_tools_and_does_not_pass_api_key(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'secret')
    monkeypatch.setattr(providers, 'login', lambda _: 'account')
    monkeypatch.setattr(providers, 'executable', lambda _: '/bin/codex')
    called = {}

    def run(args, **kwargs):
        called.update(args=args, **kwargs)
        return SimpleNamespace(returncode=0, stdout=response(), stderr='')

    monkeypatch.setattr(providers.subprocess, 'run', run)
    providers.query('codex', '', [{'role': 'user', 'content': '거래소'}])
    assert '--ignore-user-config' in called['args']
    assert '--ephemeral' in called['args']
    assert 'shell_tool' in called['args'] and 'read-only' in called['args']
    assert all(['--enable', feature] == called['args'][called['args'].index(feature) - 1:called['args'].index(feature) + 1]
               for feature in ('code_mode', 'code_mode_host', 'standalone_web_search'))
    assert 'OPENAI_API_KEY' not in called['env']
    assert called['cwd'].startswith('/var/') or called['cwd'].startswith('/tmp/')


def test_rate_limit_does_not_leak_provider_output(monkeypatch):
    with pytest.raises(providers.SearchRateLimited):
        providers._parse(events({'type': 'turn.failed', 'error': '429 rate limit'}))
    monkeypatch.setattr(providers, 'login', lambda _: 'account')
    monkeypatch.setattr(providers, 'executable', lambda _: '/bin/codex')
    monkeypatch.setattr(providers.subprocess, 'run', lambda *_args, **_kwargs:
                        SimpleNamespace(returncode=1, stdout='', stderr='429 SECRET'))
    with pytest.raises(providers.SearchRateLimited) as error:
        providers.query('codex', '', [{'role': 'user', 'content': '질문'}])
    assert 'SECRET' not in str(error.value)


def test_expired_web_credentials_are_reported_as_login_required():
    with pytest.raises(providers.LoginRequired, match='만료'):
        providers._parse(events({'type': 'turn.failed', 'error': '401 Unauthorized upstream detail'}))


@pytest.mark.parametrize('effort', ['', 'medium', 'xhigh'])
def test_codex_effort_is_forwarded_without_changing_default(monkeypatch, effort):
    monkeypatch.setattr(providers, 'executable', lambda _: '/bin/codex')
    called = {}

    def run(args, **kwargs):
        called['args'] = args
        return SimpleNamespace(returncode=0, stdout=response(), stderr='')

    monkeypatch.setattr(providers.subprocess, 'run', run)
    providers.query('codex', 'model-test', [{'role': 'user', 'content': '질문'}], effort=effort)
    setting = f'model_reasoning_effort="{effort}"'
    assert (setting in called['args']) is bool(effort)
    assert '--ignore-user-config' in called['args'] and 'read-only' in called['args']


@pytest.mark.parametrize('effort', ['not-a-level', 1, 'high" --other'])
def test_invalid_effort_never_starts_provider(monkeypatch, effort):
    launch = []
    monkeypatch.setattr(providers, 'executable', lambda _: launch.append(True))
    with pytest.raises(ValueError, match='추론 강도'):
        providers.query('codex', '', [{'role': 'user', 'content': '질문'}], effort=effort)
    assert not launch
