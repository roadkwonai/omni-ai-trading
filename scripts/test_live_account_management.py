from concurrent.futures import ThreadPoolExecutor

import accounts
import pytest

LINKED = [{'acct_no': '00000000001', 'acct_type': '01'}, {'acct_no': '00000000002', 'acct_type': '02'}]


def test_lifecycle_preserves_identity_and_archived_history(tmp_path):
    path = tmp_path / 'accounts.json'
    first = accounts.register_live(LINKED, accounts.digest(LINKED[0]['acct_no']), '처음', path)
    assert first == 'live-1'
    assert not accounts.load(path)[first]['live_orders']
    accounts.rename_live(first, '새 이름', path)
    other = accounts.replace_live(first, LINKED, accounts.digest(LINKED[1]['acct_no']), '둘째', path, verify=lambda _: None)
    assert other == 'live-2'
    assert first not in accounts.load(path)
    assert accounts.load(path, include_archived=True)[first]['label'] == '새 이름'
    with pytest.raises(ValueError):
        accounts.save_one(first, {'auto': True}, path)
    assert accounts.register_live(LINKED, accounts.digest(LINKED[0]['acct_no']), '재연결', path) == first
    assert accounts.load(path)[first]['auto'] is False
    assert LINKED[0]['acct_no'] not in path.read_text()


def test_concurrent_registration_uses_one_id(tmp_path):
    path = tmp_path / 'accounts.json'
    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(lambda _: accounts.register_live(LINKED, accounts.digest(LINKED[0]['acct_no']), '한 계좌', path), range(2)))
    assert ids == ['live-1', 'live-1']


def test_armed_account_and_stale_edit_cannot_be_disconnected(tmp_path):
    path = tmp_path / 'accounts.json'
    key = accounts.register_live(LINKED, accounts.digest(LINKED[0]['acct_no']), '장중', path)
    viewed = accounts.load(path)[key]
    accounts.rename_live(key, '이름 변경', path)
    with pytest.raises(ValueError):
        accounts.disconnect_live(key, path, expected=viewed, verify=lambda _: None)
    accounts.save_one(key, {'auto': True}, path)
    with pytest.raises(ValueError):
        accounts.disconnect_live(key, path, verify=lambda _: None)
    assert key in accounts.load(path)


def test_failed_broker_verification_keeps_account_active(tmp_path):
    path = tmp_path / 'accounts.json'
    key = accounts.register_live(LINKED, accounts.digest(LINKED[0]['acct_no']), '잔고 확인', path)

    def unavailable(_):
        raise ValueError('미체결 확인 불가')

    with pytest.raises(ValueError, match='미체결'):
        accounts.disconnect_live(key, path, verify=unavailable)
    assert key in accounts.load(path)


def test_failed_registry_replace_does_not_publish_success(tmp_path, monkeypatch):
    import sqlite3
    import config_store

    path = tmp_path / 'accounts.json'
    real_write = config_store.write_json

    def fail(*args, **kwargs):
        raise OSError('simulated replace failure')

    monkeypatch.setattr(config_store, 'write_json', fail)
    with pytest.raises(OSError):
        accounts.register_live(LINKED, accounts.digest(LINKED[0]['acct_no']), '감사 확인', path)
    assert not any(r['kind'] == 'live' for r in accounts.load(path).values())
    monkeypatch.setattr(config_store, 'write_json', real_write)
    assert accounts.register_live(LINKED, accounts.digest(LINKED[0]['acct_no']), '감사 확인', path) == 'live-1'
    with sqlite3.connect(config_store.history_path(saved=path)) as db:
        states = db.execute('SELECT state FROM live_account_changes WHERE registry=? ORDER BY rowid', (str(path.resolve()),)).fetchall()
    assert states == [('aborted',), ('applied',)]


def test_registered_order_binding_fails_closed_after_disconnect(tmp_path):
    path = tmp_path / 'accounts.json'
    number = LINKED[0]['acct_no']
    key = accounts.register_live(LINKED, accounts.digest(number), '주문 확인', path)
    record = accounts.load(path)[key]
    binding = (key, record['connected_at'])
    accounts.save_one(key, {'auto': True, 'live_orders': True}, path)
    assert accounts.order_allowed(number, path, 'krstockOrderCashBuy', binding=binding)
    accounts.save_one(key, {'auto': False, 'live_orders': False}, path)
    accounts.disconnect_live(key, path, verify=lambda _: None)
    assert not accounts.order_allowed(number, path, 'krstockOrderCancel', binding=binding)
    with pytest.raises(ValueError):
        accounts.save({'paper-shared': accounts.DEFAULTS['accounts']['paper-shared']}, path)
    assert not accounts.order_allowed(number, tmp_path / 'missing.json', 'krstockOrderCashBuy', binding=binding)


def test_disconnect_cannot_run_while_order_owns_account_lock(tmp_path):
    path = tmp_path / 'accounts.json'
    fingerprint = accounts.digest(LINKED[0]['acct_no'])
    key = accounts.register_live(LINKED, fingerprint, '경합', path)
    with accounts.order_lock(path, fingerprint):
        with pytest.raises(BlockingIOError):
            accounts.disconnect_live(key, path, verify=lambda _: pytest.fail('broker verification ran while locked'))
    assert key in accounts.load(path)


def test_outstanding_manual_request_blocks_disconnect(tmp_path):
    path = tmp_path / 'accounts.json'
    key = accounts.register_live(LINKED, accounts.digest(LINKED[0]['acct_no']), '수동 요청', path)
    (tmp_path / f'live-exit-requests-{key}.json').write_text('{"005930":null}', encoding='utf-8')
    with pytest.raises(ValueError, match='매매 요청'):
        accounts.disconnect_live(key, path, verify=lambda _: pytest.fail('broker should not be queried'))
    assert key in accounts.load(path)


def test_generic_settings_writes_cannot_disconnect_or_rebind_account(tmp_path):
    path = tmp_path / 'accounts.json'
    key = accounts.register_live(LINKED, accounts.digest(LINKED[0]['acct_no']), '연결 유지', path)
    old = accounts.load(path)
    for changes in ({'archived_at': '2026-12-01T10:00:00+09:00'}, {'connected_at': '2026-12-01T10:00:00+09:00'}):
        with pytest.raises(ValueError):
            accounts.save_one(key, changes, path)
        with pytest.raises(ValueError):
            accounts.save({**old, key: {**old[key], **changes}}, path)
    assert accounts.load(path)[key] == old[key]


def test_manual_queue_rejects_stale_connection_after_reconnect(tmp_path):
    from manual_requests import live_locked

    path = tmp_path / 'accounts.json'
    fingerprint = accounts.digest(LINKED[0]['acct_no'])
    key = accounts.register_live(LINKED, fingerprint, '계좌', path)
    before = accounts.load(path)[key]
    with live_locked(tmp_path, key):
        with pytest.raises(BlockingIOError):
            accounts.disconnect_live(key, path, verify=lambda _: None)
    accounts.disconnect_live(key, path, verify=lambda _: None)
    accounts.register_live(LINKED, fingerprint, '재연결', path)
    with pytest.raises(ValueError, match='연결이 변경'):
        with live_locked(tmp_path, key, expected=(fingerprint, before['connected_at'])):
            pytest.fail('stale request was admitted')


def test_registration_retry_completes_audit_after_applied_file_write(tmp_path, monkeypatch):
    import sqlite3
    import config_store

    path = tmp_path / 'accounts.json'
    fingerprint = accounts.digest(LINKED[0]['acct_no'])
    finish = accounts._finish_live_change

    def cut(*args):
        raise sqlite3.OperationalError('simulated finalization error')

    monkeypatch.setattr(accounts, '_finish_live_change', cut)
    with pytest.raises(sqlite3.OperationalError):
        accounts.register_live(LINKED, fingerprint, '감사 복구', path)
    assert accounts.load(path)['live-1']['label'] == '감사 복구'
    monkeypatch.setattr(accounts, '_finish_live_change', finish)
    assert accounts.register_live(LINKED, fingerprint, '감사 복구', path) == 'live-1'
    with sqlite3.connect(config_store.history_path(saved=path)) as db:
        assert db.execute('SELECT state FROM live_account_changes WHERE registry=?',
                          (str(path.resolve()),)).fetchall() == [('applied',)]


def test_confirmed_registration_does_not_claim_success_if_already_added(tmp_path):
    path = tmp_path / 'accounts.json'
    fingerprint = accounts.digest(LINKED[0]['acct_no'])
    key = accounts.register_live(LINKED, fingerprint, '먼저 연결한 이름', path)
    with pytest.raises(ValueError, match='이미'):
        accounts.register_live(LINKED, fingerprint, '나중에 확인한 이름', path, require_available=True)
    assert accounts.load(path)[key]['label'] == '먼저 연결한 이름'
