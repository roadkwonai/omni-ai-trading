from unittest.mock import Mock

import pytest

import ai_search
import ai_search_providers as native
import liner_search

SOURCE = {'제목': 'Python 문서', '원문 링크': 'https://docs.python.org/3/'}
MESSAGES = [{'role': 'user', 'content': '질문'}]


@pytest.fixture(autouse=True)
def runtime(tmp_path, monkeypatch):
    env = tmp_path / 'search.env'
    monkeypatch.setattr(ai_search, 'path', lambda: tmp_path / 'nhplug' / 'ai-search.json')
    monkeypatch.setattr(liner_search.local_env, 'ENV', env)
    for name in ('_connections', '_blocked_until', '_verify_until', '_budget', '_accounts', '_account_observations'):
        monkeypatch.setattr(ai_search, name, {})
    monkeypatch.setattr(ai_search, '_auto_pending', {})
    monkeypatch.setattr(ai_search, '_in_flight', set())
    return env


def test_no_key_and_no_provider_fallback(runtime, monkeypatch):
    liner = Mock()
    monkeypatch.setattr(liner_search, 'search', liner)
    assert ai_search.selection() == ai_search.Selection()
    assert not ai_search.status(ai_search.selection()).ready
    runtime.write_text('LINER_API_KEY=test-key\n')
    configured = ai_search.Selection('codex', 'gpt-test')
    ai_search.save_selection(configured)
    assert ai_search.selection() == configured
    with pytest.raises(ai_search.Unavailable):
        ai_search.execute(configured, search='테스트')
    liner.assert_not_called()


def test_proof_requires_sources_and_same_login(monkeypatch):
    configured = ai_search.Selection('codex', 'gpt-test')
    login = Mock(side_effect=['existing', 'changed'])
    query = Mock(return_value=('답변', [SOURCE], 'gpt-test'))
    monkeypatch.setattr(native, 'login', login)
    monkeypatch.setattr(native, 'query', query)
    assert ai_search.verify(configured).ready
    assert ai_search.status(configured).ready
    assert not ai_search.status(ai_search.Selection('codex')).ready
    login.assert_called_once()
    with pytest.raises(ai_search.Unavailable, match='계정이 바뀌었'):
        ai_search.execute(configured, messages=MESSAGES)
    assert not ai_search.status(configured).ready
    query.assert_called_once()


def test_model_response_without_sources_cannot_enable(monkeypatch):
    monkeypatch.setattr(native, 'login', lambda provider: 'same')
    monkeypatch.setattr(native, 'query', lambda *args: ('답변', [], None))
    configured = ai_search.Selection('codex')
    assert not ai_search.verify(configured).ready
    assert not ai_search.status(configured).ready


def test_liner_429_blocks_all_tabs_until_retry_after(runtime, monkeypatch):
    runtime.write_text('LINER_API_KEY=test-key\n')
    end = Mock(side_effect=liner_search.LinerError(429, '한도', 90))
    monkeypatch.setattr(liner_search, 'search', end)
    clock = Mock()
    clock.monotonic.return_value = 100
    monkeypatch.setattr(ai_search, 'time', clock)
    configured = ai_search.Selection()
    with pytest.raises(liner_search.LinerError):
        ai_search.execute(configured, search='테스트')
    assert not ai_search.status(configured).ready
    with pytest.raises(ai_search.Unavailable):
        ai_search.execute(configured, search='테스트')
    end.assert_called_once()
    clock.monotonic.return_value = 191
    assert ai_search.status(configured).ready


def test_liner_key_rotation_clears_auth_failure(runtime, monkeypatch):
    runtime.write_text('LINER_API_KEY=first\n')
    monkeypatch.setattr(liner_search, 'search', Mock(side_effect=liner_search.LinerError(401, '키 확인')))
    configured = ai_search.Selection()
    with pytest.raises(liner_search.LinerError):
        ai_search.execute(configured, search='테스트')
    assert not ai_search.status(configured).ready
    runtime.write_text('LINER_API_KEY=second\n')
    assert ai_search.status(configured).ready


def test_subscription_without_verified_connection_never_runs(monkeypatch):
    call = Mock()
    monkeypatch.setattr(native, 'query', call)
    configured = ai_search.Selection('antigravity')
    with pytest.raises(ai_search.Unavailable):
        ai_search.execute(configured, messages=MESSAGES)
    call.assert_not_called()


@pytest.mark.parametrize('sources', [[], [SOURCE]])
def test_antigravity_oauth_requires_verified_search_sources(monkeypatch, sources):
    connect = Mock()
    monkeypatch.setattr(native, 'connect', connect)
    monkeypatch.setattr(native, 'login', Mock(return_value='verified-session'))
    query = Mock(return_value=('답변', sources, None))
    monkeypatch.setattr(native, 'query', query)
    configured = ai_search.Selection('antigravity')
    result = ai_search.connect_oauth(configured)
    connect.assert_called_once_with('antigravity')
    assert ai_search.account_status(configured).state == 'connected'
    assert result.ready is bool(sources) and ai_search.status(configured).ready is bool(sources)
    query.assert_called_once()


def test_oauth_success_checks_web_without_enabling_an_unverified_search(monkeypatch):
    import ai_search_oauth

    calls = []
    monkeypatch.setattr(native, 'executable', lambda provider: '/opt/homebrew/bin/codex')
    monkeypatch.setattr(ai_search_oauth, 'login_codex', lambda binary, env: calls.append('oauth'))
    monkeypatch.setattr(native, 'login', lambda provider: 'test-account')
    monkeypatch.setattr(native, 'query', lambda *_: (calls.append('search') or '응답', [], None))
    configured = ai_search.Selection('codex')
    result = ai_search.connect_oauth(configured)
    assert calls == ['oauth', 'search'] and '출처' in result.message
    assert not result.ready and not ai_search.status(configured).ready


def test_failed_oauth_does_not_launch_search(monkeypatch):
    import ai_search_oauth

    monkeypatch.setattr(native, 'executable', lambda provider: '/opt/homebrew/bin/codex')
    monkeypatch.setattr(ai_search_oauth, 'login_codex', Mock(side_effect=ValueError('로그인 취소')))
    probe = Mock()
    monkeypatch.setattr(ai_search, 'verify', probe)
    with pytest.raises(ValueError, match='로그인 취소'):
        ai_search.connect_oauth(ai_search.Selection('codex'))
    probe.assert_not_called()


def test_automatic_check_reuses_search_proof_and_detects_logout(monkeypatch):
    clock = Mock()
    clock.monotonic.return_value = 100
    monkeypatch.setattr(ai_search, 'time', clock)
    auth = Mock(side_effect=['account', native.LoginRequired('로그인 필요')])
    search = Mock(return_value=('답변', [SOURCE], None))
    monkeypatch.setattr(native, 'login', auth)
    monkeypatch.setattr(native, 'query', search)
    configured = ai_search.Selection('codex')

    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.account_status(configured).state == 'connected'
    assert ai_search.status(configured).ready
    assert ai_search.ensure_connection(configured) is None
    auth.assert_called_once()
    search.assert_called_once()

    clock.monotonic.return_value += ai_search.ACCOUNT_SECONDS + 1
    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.account_status(configured).state == 'required'
    assert not ai_search.status(configured).ready
    search.assert_called_once()


def test_oauth_observation_survives_restart_but_must_not_authorize_search(monkeypatch):
    import ai_search_connection_store

    auth = Mock(side_effect=['native-private-account-marker', native.LoginRequired('로그인 필요')])
    probe = Mock(return_value=('답변', [SOURCE], None))
    monkeypatch.setattr(native, 'login', auth)
    monkeypatch.setattr(native, 'query', probe)
    configured = ai_search.Selection('codex')
    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.status(configured).ready
    assert ai_search_connection_store.load(ai_search.connection_path())['codex'][0] == 'connected'
    assert b'native-private-account-marker' not in ai_search.connection_path().read_bytes()

    ai_search._accounts.clear()
    ai_search._connections.clear()
    assert ai_search.account_status(configured).message == '최근 연결 기록 · 확인 중'
    assert not ai_search.status(configured).ready
    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.account_status(configured).state == 'required'
    assert ai_search_connection_store.load(ai_search.connection_path())['codex'][0] == 'required'
    probe.assert_called_once()

def test_automatic_checks_share_a_single_running_request(monkeypatch):
    from threading import Event

    entered, proceed = Event(), Event()

    def login(_):
        entered.set()
        assert proceed.wait(3)
        raise native.LoginRequired('로그인 필요')

    monkeypatch.setattr(native, 'login', login)
    configured = ai_search.Selection('codex')
    first = ai_search.ensure_connection(configured)
    try:
        assert entered.wait(3)
        assert ai_search.ensure_connection(configured) is first
    finally:
        proceed.set()
        first.result(timeout=3)
    assert ai_search.ensure_connection(configured) is None


def test_expired_oauth_requires_login_even_if_cli_still_reports_an_account(monkeypatch):
    login = Mock(return_value='account')
    search = Mock(side_effect=native.LoginRequired('Codex 로그인이 만료됐습니다.'))
    monkeypatch.setattr(native, 'login', login)
    monkeypatch.setattr(native, 'query', search)
    configured = ai_search.Selection('codex')

    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.account_status(configured).state == 'required'
    assert not ai_search.status(configured).ready
    assert ai_search.ensure_connection(configured) is None
    login.assert_called_once()
    search.assert_called_once()


def test_auto_check_caches_unexpected_errors_without_repeating_the_cli(monkeypatch):
    login = Mock(side_effect=RuntimeError('private upstream diagnostic'))
    monkeypatch.setattr(native, 'login', login)
    configured = ai_search.Selection('claude')

    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.account_status(configured).state == 'unavailable'
    assert not ai_search.status(configured).ready
    assert ai_search.ensure_connection(configured) is None
    login.assert_called_once()


@pytest.mark.parametrize('ready', [True, False])
def test_search_proof_is_reused_after_restart_for_the_same_account_model(monkeypatch, ready):
    from ai_search_connection_store import load_proofs

    auth = Mock(return_value='opaque-account')
    query = Mock(return_value=('답변', [SOURCE] if ready else [], 'gpt-test'))
    monkeypatch.setattr(native, 'login', auth)
    monkeypatch.setattr(native, 'query', query)
    configured = ai_search.Selection('codex', 'gpt-test')
    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.status(configured).ready is ready
    saved = load_proofs(ai_search.connection_path())[('codex', 'gpt-test', '')]
    assert saved.ready is ready and saved.reason == ('verified' if ready else 'no_sources')
    assert b'opaque-account' not in ai_search.connection_path().read_bytes()

    ai_search._accounts.clear()
    ai_search._connections.clear()
    assert ai_search.recent_search_status(configured).ready is ready
    assert not ai_search.status(configured).ready
    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.status(configured).ready is ready
    query.assert_called_once()
    assert auth.call_count == 2


@pytest.mark.parametrize('changed', ['account', 'model', 'expiry'])
def test_search_proof_requires_the_same_account_model_and_fresh_time(monkeypatch, changed):
    clock = Mock(return_value=100)
    monkeypatch.setattr(ai_search, 'wall_time', clock)
    auth = Mock(side_effect=['original-account', 'changed-account' if changed == 'account' else 'original-account'])
    query = Mock(side_effect=[('답변', [SOURCE], None), ('답변', [], None)])
    monkeypatch.setattr(native, 'login', auth)
    monkeypatch.setattr(native, 'query', query)
    first = ai_search.Selection('codex', 'gpt-original')
    ai_search.ensure_connection(first).result(timeout=3)
    assert ai_search.status(first).ready
    ai_search._accounts.clear()
    ai_search._connections.clear()
    ai_search._verify_until.clear()
    if changed == 'expiry':
        clock.return_value += ai_search.PROOF_SECONDS + 1
    current = ai_search.Selection('codex', 'gpt-new') if changed == 'model' else first
    ai_search.ensure_connection(current).result(timeout=3)
    assert not ai_search.status(current).ready
    assert query.call_count == 2


def test_verified_antigravity_reuses_db_proof_after_restart(monkeypatch):
    from ai_search_connection_store import load_proofs

    account = Mock(return_value='agy-account-v1:same-native-selection')
    probe = Mock(return_value=('답변', [SOURCE], None))
    monkeypatch.setattr(native, 'login', account)
    monkeypatch.setattr(native, 'query', probe)
    configured = ai_search.Selection('antigravity')
    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.status(configured).ready
    assert load_proofs(ai_search.connection_path())[('antigravity', '', '')].ready

    ai_search._accounts.clear()
    ai_search._connections.clear()
    assert ai_search.recent_search_status(configured).ready
    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.status(configured).ready
    probe.assert_called_once()


def test_cached_model_is_available_while_another_model_is_checking(monkeypatch):
    from concurrent.futures import Future

    auth = Mock(return_value='same-account')
    probe = Mock(return_value=('답변', [SOURCE], None))
    monkeypatch.setattr(native, 'login', auth)
    monkeypatch.setattr(native, 'query', probe)
    configured = ai_search.Selection('codex', 'saved-model')
    ai_search.ensure_connection(configured).result(timeout=3)
    assert ai_search.status(configured).ready
    ai_search._connections[configured].verified_until = 0

    checking_another_model = Future()
    ai_search._auto_pending['codex'] = checking_another_model
    try:
        assert ai_search.ensure_connection(configured) is None
        assert ai_search.status(configured).ready
        probe.assert_called_once()
    finally:
        checking_another_model.cancel()


def test_verified_search_stays_ready_while_local_auth_refreshes(monkeypatch):
    from threading import Event

    configured = ai_search.Selection('antigravity')
    identity = 'agy-account-v1:same-native-selection'
    probe = Mock(return_value=('답변', [SOURCE], None))
    monkeypatch.setattr(native, 'login', lambda _: identity)
    monkeypatch.setattr(native, 'query', probe)
    ai_search.ensure_connection(configured).result(timeout=3)
    ai_search._accounts['antigravity'] = ai_search.AccountStatus('connected', '연결됨', identity, expires=0)

    started, finish = Event(), Event()

    def local_refresh(_):
        started.set()
        assert finish.wait(3)
        return identity

    monkeypatch.setattr(native, 'login', local_refresh)
    refreshing = ai_search.ensure_connection(configured)
    try:
        assert started.wait(3)
        assert ai_search.status(configured).ready
    finally:
        finish.set()
        refreshing.result(timeout=3)
    assert ai_search.status(configured).ready
    probe.assert_called_once()


def test_account_and_proof_summaries_share_one_sqlite_snapshot(monkeypatch):
    import ai_search_connection_store

    configured = ai_search.Selection('antigravity')
    monkeypatch.setattr(native, 'login', lambda _: 'agy-account-v1:same-native-selection')
    monkeypatch.setattr(native, 'query', lambda *_: ('답변', [SOURCE], None))
    ai_search.ensure_connection(configured).result(timeout=3)
    ai_search._accounts.clear()
    ai_search._connections.clear()
    ai_search._stored_snapshot.cache_clear()
    read = Mock(wraps=ai_search_connection_store.load_snapshot)
    monkeypatch.setattr(ai_search_connection_store, 'load_snapshot', read)
    for _ in range(2):
        assert ai_search.account_status(configured).state == 'checking'
        assert ai_search.recent_search_status(configured).ready
    read.assert_called_once_with(ai_search.connection_path())


def test_failed_account_state_save_retries_on_next_observation(monkeypatch):
    import sqlite3
    import ai_search_connection_store as store

    writer = Mock(side_effect=[sqlite3.OperationalError('busy'), None])
    monkeypatch.setattr(store, 'save', writer)
    state = ai_search.AccountStatus('connected', '연결됨', 'same', expires=100)
    ai_search._remember_account('codex', state)
    ai_search._remember_account('codex', state)
    assert writer.call_count == 2


def test_proof_key_concurrent_creation_does_not_lose_successful_verification(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event

    started, release = Event(), Event()
    generate = ai_search.secrets.token_bytes

    def delayed(size):
        started.set()
        assert release.wait(3)
        return generate(size)

    monkeypatch.setattr(ai_search.secrets, 'token_bytes', delayed)
    configured = ai_search.Selection('codex')
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(ai_search._binding, configured, 'same', create=True)
        assert started.wait(3)
        second = pool.submit(ai_search._binding, configured, 'same', create=True)
        try:
            with pytest.raises(TimeoutError):
                second.result(timeout=0.2)
        finally:
            release.set()
        first_key, second_key = first.result(timeout=3), second.result(timeout=3)
    assert first_key is not None and first_key == second_key


def test_oauth_and_its_search_verification_use_one_provider_slot(monkeypatch):
    clock = Mock()
    clock.monotonic.return_value = 100
    monkeypatch.setattr(ai_search, 'time', clock)
    monkeypatch.setattr(native, 'login', lambda _: 'account')
    connect = Mock()
    query = Mock(return_value=('답변', [SOURCE], None))
    monkeypatch.setattr(native, 'connect', connect)
    monkeypatch.setattr(native, 'query', query)
    configured = ai_search.Selection('codex')

    assert ai_search.verify(configured).ready
    assert ai_search.connect_oauth(configured).ready
    connect.assert_called_once_with('codex')
    assert query.call_count == 2


def test_effort_is_forwarded_and_cached_separately_for_the_same_model(monkeypatch):
    from ai_search_connection_store import load_proofs

    query = Mock(return_value=('답변', [SOURCE], 'gpt-6.2-sol'))
    monkeypatch.setattr(native, 'login', lambda _: 'same-account')
    monkeypatch.setattr(native, 'query', query)
    low = ai_search.Selection('codex', 'gpt-6.2-sol', 'low')
    high = ai_search.Selection('codex', 'gpt-6.2-sol', 'high')
    assert ai_search.verify(low).ready
    assert not ai_search.status(high).ready
    ai_search._verify_until.clear()
    assert ai_search.verify(high).ready
    assert [call.kwargs['effort'] for call in query.call_args_list] == ['low', 'high']
    assert set(load_proofs(ai_search.connection_path())) == {
        ('codex', 'gpt-6.2-sol', 'low'), ('codex', 'gpt-6.2-sol', 'high'),
    }

    ai_search._connections.clear()
    assert ai_search.ensure_connection(high) is None
    assert ai_search.status(high).ready
    assert ai_search.ensure_connection(low) is None
    assert ai_search.status(low).ready
    assert query.call_count == 2


def test_switching_back_to_a_provider_restores_its_model_and_effort():
    codex = ai_search.Selection('codex', 'gpt-6.2-sol', 'xhigh')
    claude = ai_search.Selection('claude', 'sonnet', 'high')
    ai_search.save_selection(codex)
    ai_search.save_selection(claude)
    ai_search.save_selection(ai_search.provider_selection('codex'))
    assert ai_search.selection() == codex
    assert ai_search.provider_selection('claude') == claude


@pytest.mark.parametrize('provider, model, effort', [
    ('liner', '', 'low'),
    ('codex', 'gpt-6-luna', 'ultra'),
    ('claude', 'claude-sonnet-4-6', 'xhigh'),
    ('antigravity', 'gemini-3.8-flash-medium', 'xhigh'),
])
def test_provider_model_effort_combination_must_be_supported(provider, model, effort):
    with pytest.raises(ValueError, match='추론 강도'):
        ai_search.Selection(provider, model, effort)


@pytest.mark.parametrize('replacement', [
    ai_search.Selection('claude'),
    ai_search.Selection('codex', 'gpt-6.2-astra'),
    ai_search.Selection('codex', 'gpt-6.2-sol', 'high'),
])
def test_obsolete_automatic_verification_does_not_issue_a_search(monkeypatch, replacement):
    from threading import Event

    started, finish = Event(), Event()
    configured = ai_search.Selection('codex', 'gpt-6.2-sol', 'low')
    ai_search.save_selection(configured)
    search = Mock(return_value=('답변', [SOURCE], None))

    def login(_provider):
        started.set()
        assert finish.wait(3)
        return 'same-account'

    monkeypatch.setattr(native, 'login', login)
    monkeypatch.setattr(native, 'query', search)
    previous = ai_search.ensure_connection(configured)
    try:
        assert started.wait(3)
        ai_search.save_selection(replacement)
    finally:
        finish.set()
        previous.result(timeout=5)
    search.assert_not_called()


def test_manual_verification_can_check_a_nonselected_configuration(monkeypatch):
    current = ai_search.Selection('claude')
    requested = ai_search.Selection('codex', 'gpt-6.2-sol')
    ai_search.save_selection(current)
    monkeypatch.setattr(native, 'login', lambda _: 'same-account')
    search = Mock(return_value=('답변', [SOURCE], None))
    monkeypatch.setattr(native, 'query', search)

    assert ai_search.verify(requested).ready
    assert search.call_count == 1
    assert ai_search.selection() == current


def test_verified_search_does_not_read_the_configuration_file_to_keep_it_ready(monkeypatch):
    configured = ai_search.Selection('codex')
    monkeypatch.setattr(native, 'login', lambda _: 'same-account')
    monkeypatch.setattr(native, 'query', lambda *_: ('답변', [SOURCE], None))
    assert ai_search.verify(configured).ready
    stat = Mock(wraps=ai_search._version)
    monkeypatch.setattr(ai_search, '_version', stat)
    assert ai_search.ensure_connection(configured) is None
    assert ai_search.status(configured).ready
    stat.assert_not_called()
