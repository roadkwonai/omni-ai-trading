from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo
import json

import pytest

import src.config.loader as loader
import src.tools.nhplug_order_guard as module
from src.tools.nhplug_order_guard import NHOrderBlocked, NHOrderGuard

ACCOUNT = 'isolated-test-account'
FIELDS = {'act_no': ACCOUNT, 'iem_cd': '005930', 'orr_qty': 1, 'orr_pr': 100_000,
          'nmn_pr_tp_cd': '01', 'rmt_mkt_cd': 'KRX', 'sor_mkt_sli_yn': 'N'}
LIMITS = {'order_max_krw': 200_000, 'daily_buy_krw': 300_000,
          'held_max_krw': 300_000, 'daily_new_symbols': 1}


@pytest.fixture
def guard(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path))
    monkeypatch.setattr(module, 'datetime', Mock(now=Mock(return_value=datetime(2026, 11, 30, 10, tzinfo=ZoneInfo('Asia/Seoul')))))
    monkeypatch.setattr(loader, 'load_agent_config', lambda: SimpleNamespace(mcp_servers={'nhplug_paper': SimpleNamespace(args=['--mode','paper','--account','shared-test'])}))
    instance = NHOrderGuard(['--mode', 'paper', '--account', ACCOUNT])
    folder = tmp_path / 'nhplug'
    folder.mkdir()
    def register(limits=LIMITS):
        record = {'profile': 'independent', 'krx_session_check': True, 'auto_loss_stop': False,
                  'jev_trial_limits': limits}
        (folder / 'paper-policy-scopes.json').write_text(json.dumps({'version': 1, 'accounts': {instance.scope: record}}))
    instance.register = register
    register()
    return instance


def buy(guard, symbol='005930', qty=1, intent='a'):
    return guard.before('call_api', {'operationId': 'krstockOrderCashBuy',
                        'input': {**FIELDS, 'iem_cd': symbol, 'orr_qty': qty}}, intent_id=intent * 32)


def terminal(guard, fingerprint, filled=1):
    with guard.database() as db:
        db.execute("UPDATE intents SET state='terminal' WHERE fingerprint=?", (fingerprint,))
        db.execute('INSERT INTO intent_fills VALUES (?,?)', (fingerprint, filled))


def test_independent_trial_enforces_single_order_and_rejects_malformed(guard):
    with pytest.raises(NHOrderBlocked):
        buy(guard, qty=3)
    guard.register({'order_max_krw': 200_000})
    with pytest.raises(NHOrderBlocked):
        buy(guard)
    guard.register({**LIMITS, 'held_max_krw': True})
    with pytest.raises(NHOrderBlocked):
        buy(guard)


def test_independent_trial_enforces_held_daily_and_symbol_limits(guard):
    first = buy(guard)
    terminal(guard, first)
    with pytest.raises(NHOrderBlocked):
        buy(guard, symbol='000660', intent='b')
    second = buy(guard, qty=2, intent='c')
    terminal(guard, second, 2)
    with pytest.raises(NHOrderBlocked):
        buy(guard, intent='d')


def test_terminal_cancelled_buy_frees_held_but_daily_limit_remains_conservative(guard):
    first = buy(guard, qty=2)
    terminal(guard, first, 1)
    second = buy(guard, intent='b')
    terminal(guard, second, 1)
    with pytest.raises(NHOrderBlocked):
        buy(guard, intent='c')


def test_trial_accounts_keep_existing_unreconciled_order_and_abort_rules(guard):
    first = buy(guard)
    with pytest.raises(NHOrderBlocked, match='reconciliation'):
        buy(guard, intent='b')
    guard.abort_before_send(first)
    second = buy(guard, qty=2, intent='b')
    terminal(guard, second, 2)
    assert buy(guard, intent='c')


def test_independent_without_trial_limits_stays_unchanged(guard, tmp_path):
    folder = tmp_path / 'nhplug'
    record = {'profile': 'independent', 'krx_session_check': True, 'auto_loss_stop': False}
    (folder / 'paper-policy-scopes.json').write_text(json.dumps({'version': 1, 'accounts': {guard.scope: record}}))
    assert buy(guard, qty=4)


@pytest.mark.parametrize('mutate', [
    lambda record: record.update(krx_session_check=1),
    lambda record: record.update(auto_loss_stop=0),
])
def test_independent_policy_rejects_non_boolean_session_flags(guard, tmp_path, mutate):
    record = {'profile': 'independent', 'krx_session_check': True, 'auto_loss_stop': False,
              'jev_trial_limits': LIMITS}
    mutate(record)
    registry = tmp_path / 'nhplug' / 'paper-policy-scopes.json'
    registry.write_text(json.dumps({'version': 1, 'accounts': {guard.scope: record}}))
    with pytest.raises(NHOrderBlocked):
        buy(guard)


def test_registered_null_policy_blocks_instead_of_legacy_fallback(guard, tmp_path):
    registry = tmp_path / 'nhplug' / 'paper-policy-scopes.json'
    registry.write_text(json.dumps({'version': 1, 'accounts': {guard.scope: None}}))
    with pytest.raises(NHOrderBlocked):
        buy(guard)


def test_legacy_cancelled_buy_with_unknown_fill_keeps_full_exposure(guard):
    guard.register({**LIMITS, 'daily_buy_krw': 1_000_000})
    first = buy(guard, qty=2)
    with guard.database() as db:
        db.execute("UPDATE intents SET state='terminal', order_number=42 WHERE fingerprint=?", (first,))
        db.execute('INSERT INTO intents VALUES (?,?,?,?,?,?,?,?)',
                   ('cancel-fingerprint', guard.scope, '20261130', 'krstockOrderCancel', '005930', 0, 42, 'terminal'))
    with pytest.raises(NHOrderBlocked, match='cumulative'):
        buy(guard, qty=2, intent='b')


def test_broker_execution_with_contradictory_side_does_not_certify_buy(guard):
    fingerprint = buy(guard)
    with guard.database() as db:
        db.execute("UPDATE intents SET state='acknowledged',order_number=42 WHERE fingerprint=?", (fingerprint,))
    inquiry = {'operationId': 'krstockInquiryDailyOrderExecution',
               'input': {'act_no': ACCOUNT, 'orr_dt': '20261130'}}
    row = {'itg_orr_no': 42, 'iem_cd': '005930', 'orr_qty': 1,
           'tot_cns_qty': 1, 'ny_cns_qty': 0, 'can_qty': 0, 'sby_dit_cd_nm': '현금매도'}
    payload = {'status': 'ok', 'data': {'rsp_msg': '모의투자 마지막 자료입니다', 'Output_0': [row]}}
    guard.after('call_api', inquiry, payload, None)
    with guard.database() as db:
        assert db.execute('SELECT state FROM intents WHERE fingerprint=?', (fingerprint,)).fetchone()[0] == 'acknowledged'
        assert db.execute('SELECT COUNT(*) FROM intent_fills WHERE fingerprint=?', (fingerprint,)).fetchone()[0] == 0
