import hashlib
import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from paper_balance_display import paper_display_snapshot

NOW = datetime(2026, 11, 30, 10, 0, tzinfo=ZoneInfo('Asia/Seoul'))
ACCOUNT = '12345678901'


def runner(root, account=ACCOUNT, age=10, holdings=None):
    root.mkdir(exist_ok=True)
    with sqlite3.connect(root / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',
                   ('account_sha256', hashlib.sha256(account.encode()).hexdigest()))
    (root / 'account-state.json').write_text(json.dumps({
        'time': (NOW - timedelta(seconds=age)).isoformat(),
        'holdings': {'005930': {'iem_nm': '삼성전자', 'rsdl_qty': 2, 'phs_pr': 100, 'now_pr': 101,
                               'eal_pls_amt': 2, 'pft_rt': 1}} if holdings is None else holdings,
    }))


def broker(age, rows=None):
    return {'time': NOW - timedelta(seconds=age), 'holdings': rows if rows is not None else [
        {'종목코드': '005930', '종목': '삼성전자', '보유수량': 2, '평균매입가': 100,
         '현재가': 110, '평가손익': 20, '수익률(%)': 10}],
        'orders': [{'주문수량': 1}], 'account': {'주문가능금액': 1000}, 'aggregate': {'평가손익': 20}}


def test_fresh_broker_remains_authoritative(tmp_path):
    runner(tmp_path, age=5)
    source = broker(10)
    assert paper_display_snapshot(tmp_path, ACCOUNT, source, NOW) is source


def test_fresh_runner_recovers_stale_broker_without_broker_calls(tmp_path):
    runner(tmp_path, age=20)
    result = paper_display_snapshot(tmp_path, ACCOUNT, broker(300), NOW)
    assert result['display_source'] == 'runner'
    assert result['time'] == NOW - timedelta(seconds=20)
    assert result['holdings'][0]['평균매입가'] == 100
    assert result['holdings'][0]['현재가'] == 101
    assert result['orders'] is None and result['account']['주문가능금액'] is None


def test_wrong_account_and_future_runner_do_not_override_broker(tmp_path):
    runner(tmp_path, account='99999999999')
    result = paper_display_snapshot(tmp_path, ACCOUNT, broker(300), NOW)
    assert result['display_source'] == 'last_confirmed'
    assert result['holdings'][0]['현재가'] is None
    assert result['orders'] is None and result['aggregate'] is None
    runner(tmp_path, age=-1)
    assert paper_display_snapshot(tmp_path, ACCOUNT, None, NOW) is None


def test_newer_flat_runner_clears_older_holding(tmp_path):
    runner(tmp_path, age=10, holdings={})
    result = paper_display_snapshot(tmp_path, ACCOUNT, broker(300), NOW)
    assert result['display_source'] == 'runner' and result['holdings'] == []


def test_latest_historical_position_has_no_live_prices_or_actionable_amounts(tmp_path):
    runner(tmp_path, age=400)
    source = broker(500)
    result = paper_display_snapshot(tmp_path, ACCOUNT, source, NOW)
    assert result['display_source'] == 'runner'
    assert result['display_stale'] is True
    assert result['holdings'][0]['보유수량'] == 2
    assert result['holdings'][0]['현재가'] is None
    assert result['orders'] is None and result['aggregate'] is None
    assert source['holdings'][0]['현재가'] == 110


def test_malformed_identity_and_snapshot_fail_closed(tmp_path):
    runner(tmp_path)
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute('DELETE FROM meta')
    assert paper_display_snapshot(tmp_path, ACCOUNT, None, NOW) is None
    runner(tmp_path)
    (tmp_path / 'account-state.json').write_text('{"time":"invalid","holdings":{}}')
    assert paper_display_snapshot(tmp_path, ACCOUNT, None, NOW) is None


def test_corrupt_runner_prices_do_not_make_invalid_display_values(tmp_path):
    runner(tmp_path, holdings={'005930': {'iem_nm': '삼성전자', 'rsdl_qty': 1,
                                        'phs_pr': 100, 'now_pr': -1, 'eal_pls_amt': float('nan'),
                                        'pft_rt': float('inf')}})
    result = paper_display_snapshot(tmp_path, ACCOUNT, None, NOW)
    assert result['holdings'][0]['현재가'] is None
    assert result['holdings'][0]['평가손익'] is None
    assert result['holdings'][0]['수익률(%)'] is None


def test_account_switch_clears_last_balance_and_inflight_request():
    from paper_balance_display import bind_paper_balance_session

    state = {'etf_broker_identity': 'old', 'etf_broker_snapshot': {'holdings': ['old']},
             'etf_broker_error': True, 'etf_broker_attempt': 3, 'etf_broker_future': object(),
             'unrelated': 1}
    bind_paper_balance_session(state, 'old')
    assert state['etf_broker_snapshot']['holdings'] == ['old']
    bind_paper_balance_session(state, 'new')
    assert state == {'etf_broker_identity': 'new', 'unrelated': 1}


def test_runner_state_with_conflicting_embedded_identity_is_rejected(tmp_path):
    runner(tmp_path)
    state_path = tmp_path / 'account-state.json'
    state = json.loads(state_path.read_text())
    state['account_sha256'] = 'wrong'
    state_path.write_text(json.dumps(state))
    assert paper_display_snapshot(tmp_path, ACCOUNT, None, NOW) is None


def test_newer_verified_flat_state_clears_even_a_fresh_broker_cache(tmp_path):
    runner(tmp_path, age=5, holdings={})
    result = paper_display_snapshot(tmp_path, ACCOUNT, broker(20), NOW)
    assert result['display_source'] == 'runner'
    assert result['holdings'] == []


def test_fresh_broker_uses_balance_confirmation_not_request_start(tmp_path):
    source = broker(130)
    source['balance_confirmed_at'] = NOW - timedelta(seconds=15)
    assert paper_display_snapshot(tmp_path, ACCOUNT, source, NOW) is source


def test_older_runner_snapshot_does_not_reopen_sqlite(tmp_path, monkeypatch):
    import paper_balance_display as display

    runner(tmp_path, age=30)
    source = broker(10)

    def unexpected_identity(*args):
        raise AssertionError('older runner balance should not read SQLite identity')

    monkeypatch.setattr(display, '_identity', unexpected_identity)
    assert display.paper_display_snapshot(tmp_path, ACCOUNT, source, NOW) is source


def test_runner_aggregate_requires_every_position_and_uses_total_cost_as_denominator(tmp_path):
    holdings = {
        '005930': {'rsdl_qty': 2, 'phs_pr': 100, 'now_pr': 110, 'eal_pls_amt': 20},
        '000660': {'rsdl_qty': 1, 'phs_pr': 300, 'now_pr': 290, 'eal_pls_amt': -10},
    }
    runner(tmp_path, holdings=holdings)
    result = paper_display_snapshot(tmp_path, ACCOUNT, None, NOW)
    assert result['aggregate'] == {'평가금액': 510, '평가손익': 10, '수익률(%)': 2}
    assert result['holdings'][0]['평가금액'] == 220
    assert result['account']['주문가능금액'] is None
    del holdings['000660']['eal_pls_amt']
    runner(tmp_path, holdings=holdings)
    assert paper_display_snapshot(tmp_path, ACCOUNT, None, NOW)['aggregate'] is None


def test_verified_flat_runner_has_zero_pnl_without_claiming_a_return_rate(tmp_path):
    runner(tmp_path, holdings={})
    result = paper_display_snapshot(tmp_path, ACCOUNT, None, NOW)
    assert result['aggregate'] == {'평가금액': 0, '평가손익': 0, '수익률(%)': None}
