"""Isolate dashboard AI search tests from the workstation's key and provider state."""
import time

import ai_search
import ai_search_providers
import liner_search


def mock_search_runtime(tmp_path, monkeypatch):
    env = tmp_path / 'search.env'
    env.write_text('LINER_API_KEY=test-key\n', encoding='utf-8')
    monkeypatch.setattr(liner_search.local_env, 'ENV', env)
    monkeypatch.setattr(ai_search, 'path', lambda: tmp_path / 'ai-search.json')
    monkeypatch.setattr(ai_search, '_connections', {})
    monkeypatch.setattr(ai_search, '_in_flight', set())
    monkeypatch.setattr(ai_search, '_blocked_until', {})
    monkeypatch.setattr(ai_search, '_verify_until', {})
    monkeypatch.setattr(ai_search, '_budget', {})
    monkeypatch.setattr(ai_search, '_accounts', {})
    monkeypatch.setattr(ai_search, '_account_observations', {})
    monkeypatch.setattr(ai_search, '_auto_pending', {})
    monkeypatch.setattr(ai_search_providers, 'login', lambda _: _signed_out())
    clock = iter(range(int(time.monotonic()), int(time.monotonic()) + 10000, 2))

    class SearchTime:
        @staticmethod
        def monotonic():
            return next(clock)

    monkeypatch.setattr(ai_search, 'time', SearchTime)


def _signed_out():
    raise ai_search_providers.LoginRequired('로그인 필요')
