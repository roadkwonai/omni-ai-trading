import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

import ai_search_antigravity_web as web


def events(answer='[문서](https://vertexaisearch.cloud.google.com/grounding-api-redirect/signed123)'):
    return '\n'.join(json.dumps(event) for event in [
        {'event': 'init', 'init': {'model': 'gemini-test'}},
        {'event': 'step_update', 'step_update': {'step_type': 'tool', 'state': 'DONE', 'tool_info': {'name': 'search_web'}}},
        {'event': 'result', 'result': {'status': 'SUCCESS', 'response': answer}},
    ])


def test_only_completed_web_search_with_gate_and_success_is_accepted():
    assert web._parse(events(), True)[1] == 'gemini-test'
    with pytest.raises(ValueError):
        web._parse(events(), False)
    with pytest.raises(ValueError):
        web._parse(events().replace('search_web', 'run_command'), True)
    with pytest.raises(ValueError):
        web._parse(events().replace('SUCCESS', 'ERROR'), True)


def test_redirects_go_only_to_google_and_valid_public_urls(monkeypatch):
    called = []
    class Session:
        trust_env = True
        def get(self, url, **kwargs):
            called.append((url, kwargs))
            return SimpleNamespace(status_code=302, headers={'Location': 'https://docs.python.org/3/'}, close=lambda: None)
        def close(self):
            pass
    monkeypatch.setattr(requests, 'Session', Session)
    answer, sources = web._resolve(events().splitlines()[-1])
    assert sources[0]['원문 링크'] == 'https://docs.python.org/3/'
    assert len(called) == 1 and called[0][1]['allow_redirects'] is False
    assert 'docs.python.org' in answer


def test_duplicate_and_untrusted_sources_are_not_exposed(monkeypatch):
    calls = []

    class Session:
        trust_env = True

        def get(self, url, **kwargs):
            calls.append(url)
            return SimpleNamespace(status_code=302, headers={'Location': 'https://docs.python.org/3/'}, close=lambda: None)

        def close(self):
            pass

    monkeypatch.setattr(requests, 'Session', Session)
    reference = 'https://vertexaisearch.cloud.google.com/grounding-api-redirect/signed123'
    answer, sources = web._resolve(f'{reference} {reference} [unverified](https://evil.example/)')
    assert len(calls) == 1 and len(sources) == 1
    assert 'https://evil.example/' not in answer


def test_other_tool_cannot_be_accepted_even_with_successful_search():
    event = json.dumps({'event': 'step_update', 'step_update': {
        'step_type': 'tool', 'state': 'DONE', 'tool_info': {'name': 'run_command'},
    }})
    with pytest.raises(ValueError):
        web._parse(events() + '\n' + event, True)


@pytest.mark.parametrize('target', ['http://127.0.0.1/private', 'http://localhost/private',
                                    'https://attacker.com@evil.invalid/', 'file:///tmp/x'])
def test_rejects_private_or_malformed_redirects(monkeypatch, target):
    class Session:
        trust_env = True
        def get(self, url, **kwargs):
            return SimpleNamespace(status_code=302, headers={'Location': target}, close=lambda: None)
        def close(self):
            pass
    monkeypatch.setattr(requests, 'Session', Session)
    with pytest.raises(ValueError):
        web._resolve('https://vertexaisearch.cloud.google.com/grounding-api-redirect/signed123')


def test_search_uses_restricted_temporary_directory_and_gate(monkeypatch, tmp_path):
    sandbox = tmp_path / 'sandbox-exec'
    sandbox.touch()
    monkeypatch.setattr(web, 'SANDBOX', sandbox)
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[0] == 'git':
            return SimpleNamespace(returncode=0)
        workspace = Path(kwargs['cwd'])
        assert (workspace / '.agents' / 'hooks.json').is_file()
        policy = (workspace / '.scope.sb').read_text()
        assert '(subpath "/test/.gemini/config/hooks.json")' in policy
        assert '(subpath "/test/.gemini/config")' not in policy
        assert '(deny process-exec' in policy
        assert '(deny network-outbound (remote ip "localhost:*"))' in policy
        (workspace / '.search-gate').write_text('search_web')
        return SimpleNamespace(returncode=0, stdout=events(), stderr='')
    monkeypatch.setattr(web.subprocess, 'run', run)
    monkeypatch.setattr(web, '_resolve', lambda answer: (answer, [{'제목': 'docs', '원문 링크': 'https://docs.python.org/'}]))
    answer, sources, model = web.search('/bin/agy', {'HOME': '/test', 'GEMINI_API_KEY': 'secret'}, '', [
        {'role': 'user', 'content': 'Python 문서'}
    ])
    assert answer and sources and model == 'gemini-test'
    args, kwargs = calls[-1]
    assert args[:2] == [str(sandbox), '-f']
    assert '--sandbox' in args and '--mode' in args and 'plan' in args
    assert 'GEMINI_API_KEY' not in kwargs['env']
    assert all(rule in args[args.index('--settings') + 1] for rule in web.DENY)


@pytest.mark.parametrize('effort', ['', 'medium', 'xhigh'])
def test_antigravity_effort_is_forwarded_without_changing_default(monkeypatch, tmp_path, effort):
    sandbox = tmp_path / 'sandbox-exec'
    sandbox.touch()
    monkeypatch.setattr(web, 'SANDBOX', sandbox)
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[0] == 'git':
            return SimpleNamespace(returncode=0)
        (Path(kwargs['cwd']) / '.search-gate').write_text('search_web')
        return SimpleNamespace(returncode=0, stdout=events(), stderr='')

    monkeypatch.setattr(web.subprocess, 'run', run)
    monkeypatch.setattr(web, '_resolve', lambda answer: (answer, [{'제목': 'docs', '원문 링크': 'https://docs.python.org/'}]))
    web.search('/bin/agy', {'HOME': '/test'}, 'gemini-test', [{'role': 'user', 'content': 'python'}], effort=effort)
    args = calls[-1]
    assert ('--effort' in args) is bool(effort)
    if effort:
        assert args[args.index('--effort') + 1] == effort
    assert '--sandbox' in args and args[args.index('--mode') + 1] == 'plan'
