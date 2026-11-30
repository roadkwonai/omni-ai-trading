from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from cli_anything.omni_trading.core import chat_live_read as view
from cli_anything.omni_trading.core.output import Refused


def configured(home, monkeypatch, reader=None):
    from cli_anything.omni_trading.utils import omni_backend

    monkeypatch.setattr(omni_backend, 'nhplug', lambda: home)
    monkeypatch.setattr(view, 'live_record', lambda root, key: {'kind': 'live', 'engine': 'jev', 'hash': 'h'})
    monkeypatch.setattr(omni_backend, 'readonly', lambda: reader or object())


def test_private_summary_uses_broker_values_and_seoul_time(home, monkeypatch):
    import nh_live_broker
    configured(home, monkeypatch)
    response = {'_pagination_complete': True, 'Output_0': {'tot_aet_amt': 1_000_000, 'orr_pbl_amt1': 50_000,
                'act_no': '11122233344', 'tot_byn_amt': 130_000}, 'Output_1': [{'iem_cd': '005930', 'iem_nm': '삼성전자', 'rsdl_qty': 2,
                'now_pr': 70_000, 'eal_pls_amt': 500, 'act_no': '11122233344'}]}
    monkeypatch.setattr(nh_live_broker, 'read_linked_balance', lambda *args: (response, datetime(2026, 11, 27, 1, tzinfo=timezone.utc)))
    result = view.read_live('live-1')
    assert '2026-11-27 10:00:00 KST' in result
    assert '총자산 1,000,000원' in result and '주문가능금액 50,000원' in result
    assert '삼성전자 (005930) · 2주' in result and '평가손익 +500원' in result
    assert '11122233344' not in result
    from live_fills import balance_file, balance_snapshots
    path = balance_file(home, 'live-1')
    latest, _ = balance_snapshots(path, '2026-11-27')
    assert latest['total_assets'] == 1_000_000
    assert '11122233344' not in path.read_text()



def test_account_validation_precedes_broker_access(home, monkeypatch):
    configured(home, monkeypatch)
    called = []
    monkeypatch.setattr(view.omni_backend, 'readonly', lambda: called.append(True))
    for account in ('', 'live-1 --all', '../live-1', 'live-1\nsecret'):
        with pytest.raises(Refused):
            view.read_live(account)
    assert not called


@pytest.mark.parametrize('change', [
    {'_pagination_complete': False},
    {'Output_1': None},
    {'Output_1': [{'iem_cd': '005930', 'rsdl_qty': -1}]},
    {'Output_1': [{'iem_cd': 'NOT-A-CODE', 'rsdl_qty': 1}]},
    {'Output_1': [{'iem_cd': '005930', 'rsdl_qty': True}]},
    {'Output_0': {'tot_aet_amt': 0}, 'Output_1': [{'iem_cd': '005930', 'rsdl_qty': 1}]},
])
def test_incomplete_or_malformed_broker_response_is_not_empty_portfolio(home, monkeypatch, change):
    import nh_live_broker
    configured(home, monkeypatch)
    response = {'_pagination_complete': True, 'Output_0': {}, 'Output_1': []}
    monkeypatch.setattr(nh_live_broker, 'read_linked_balance', lambda *args: ({**response, **change}, datetime.now(timezone.utc)))
    with pytest.raises(Refused) as error:
        view.read_live('live-1')
    assert error.value.code == 6


def test_broker_failure_never_exposes_exception_or_account_number(home, monkeypatch):
    import nh_live_broker
    configured(home, monkeypatch)
    def fail(*args):
        raise ValueError('11122233344 secret-token')
    monkeypatch.setattr(nh_live_broker, 'read_linked_balance', fail)
    with pytest.raises(Refused) as error:
        view.read_live('live-1')
    assert error.value.code == 6 and '11122233344' not in str(error.value) and 'secret-token' not in str(error.value)


def test_real_readonly_adapter_rejects_failure_on_continuation(home, monkeypatch):
    import nh_live_broker
    import accounts

    number = '11122233344'
    record = {'kind': 'live', 'hash': accounts.digest(number)}

    class Reader:
        server_name = 'nhplug_readonly'
        server_config = SimpleNamespace(args=['--mode', 'readonly'])
        def call_tool(self, tool, args):
            if tool == 'list_accounts':
                return {'status': 'ok', 'data': {'Output_0': [{'acct_no': number, 'acct_type': '01'}]}}
            if args.get('cts'):
                return {'status': 'error', 'error': 'unavailable'}
            return {'status': 'ok', 'data': {'rsp_cd': '00218', 'rsp_msg': '계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다',
                    'Output_0': {'tot_aet_amt': 0}, 'Output_1': [{'iem_cd': '005930', 'rsdl_qty': 1}],
                    '_nh_pagination': {'complete': False, 'cts': 'cursor', 'cts_flag': 'next'}}}

    configured(home, monkeypatch, Reader())
    monkeypatch.setattr(view, 'live_record', lambda *args: record)
    with pytest.raises(Refused) as error:
        view.read_live('live-1')
    assert error.value.code == 6 and number not in str(error.value)


def test_real_readonly_adapter_reports_all_pages_and_last_totals(home, monkeypatch):
    import accounts

    number = '11122233344'
    record = {'kind': 'live', 'hash': accounts.digest(number)}

    class Reader:
        server_name = 'nhplug_readonly'
        server_config = SimpleNamespace(args=['--mode', 'readonly'])
        def call_tool(self, tool, args):
            if tool == 'list_accounts':
                return {'status': 'ok', 'data': {'Output_0': [{'acct_no': number, 'acct_type': '01'}]}}
            if args.get('cts'):
                return {'status': 'ok', 'data': {'rsp_cd': '00000', 'rsp_msg': '조회가 완료되었습니다',
                        'Output_0': {'tot_aet_amt': 100_000}, 'Output_1': [{'iem_cd': '000660', 'rsdl_qty': 2}],
                        '_nh_pagination': {'complete': True}}}
            return {'status': 'ok', 'data': {'rsp_cd': '00218', 'rsp_msg': '계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다',
                    'Output_0': {'tot_aet_amt': 0, 'orr_pbl_amt1': 10_000}, 'Output_1': [{'iem_cd': '005930', 'rsdl_qty': 1}],
                    '_nh_pagination': {'complete': False, 'cts': 'cursor', 'cts_flag': 'next'}}}

    configured(home, monkeypatch, Reader())
    monkeypatch.setattr(view, 'live_record', lambda *args: record)
    result = view.read_live('live-1')
    assert '총자산 100,000원' in result
    assert '005930 · 1주' in result and '000660 · 2주' in result
    assert number not in result
