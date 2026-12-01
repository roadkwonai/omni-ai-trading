from datetime import date

import pytest

import live_fills


def test_complete_empty_history_is_checkpointed_but_failed_write_is_not(tmp_path):
    today = date(2026, 12, 1)
    assert live_fills.last_complete(tmp_path, 'live-3', today) is None
    assert live_fills.record_complete(tmp_path, 'live-3', today, {'Output_0': [], '_pagination_complete': True}) == 0
    assert live_fills.last_complete(tmp_path, 'live-3', today) is not None
    with pytest.raises(ValueError):
        live_fills.record_complete(tmp_path, 'live-4', today, {'Output_0': [], '_pagination_complete': False})
    assert live_fills.last_complete(tmp_path, 'live-4', today) is None


def test_malformed_executed_row_never_marks_day_complete(tmp_path):
    today = date(2026, 12, 1)
    with pytest.raises(ValueError):
        live_fills.record_complete(tmp_path, 'live-3', today,
                                   {'Output_0': [{'tot_cns_qty': 1}], '_pagination_complete': True})
    assert live_fills.last_complete(tmp_path, 'live-3', today) is None


def test_sync_checks_today_before_bounded_backfill_and_keeps_success(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    import accounts
    import live_account_sync as sync

    linked = [{'acct_no': '00000000001', 'acct_type': '01'}]
    path = tmp_path / 'accounts.json'
    key = accounts.register_live(linked, accounts.digest(linked[0]['acct_no']), '동기화', path)
    record = accounts.load(path)[key]
    now = datetime.now(sync.KST)
    monkeypatch.setattr(sync, 'read_balance', lambda *_: {
        'Output_0': {'tot_aet_amt': 1000, 'tot_byn_amt': 0, 'tot_eal_amt': 0, 'orr_pbl_amt1': 1000}, 'Output_1': []})
    calls = []

    def history(_adapter, _number, day):
        calls.append(day)
        return {'_pagination_complete': True, 'Output_0': []}

    monkeypatch.setattr(sync, 'read_order_history', history)
    assert not sync.sync_account(tmp_path, None, key, record, linked[0]['acct_no'], now)
    assert calls == [now.date()]
    assert live_fills.last_complete(tmp_path, key, now.date())
    assert sync.sync_account(tmp_path, None, key, record, linked[0]['acct_no'], now + timedelta(seconds=10))
    assert calls[-1] < now.date()


@pytest.mark.parametrize(('qty', 'price'), [(1.5, 100), (1, float('inf')), (1, float('nan'))])
def test_invalid_fill_numbers_cannot_enter_ledger(tmp_path, qty, price):
    today = date(2026, 12, 1)
    rows = [{'itg_orr_no': 17, 'iem_cd': '005930', 'tot_cns_qty': qty,
             'cns_avg_uit_pr': price, 'sby_dit_cd_nm': '매수'}]
    with pytest.raises(ValueError):
        live_fills.record_complete(tmp_path, 'live-3', today, {'Output_0': rows, '_pagination_complete': True})
    assert live_fills.last_complete(tmp_path, 'live-3', today) is None


def test_collection_cycle_leaves_one_backfill_slot_after_current_reads(tmp_path, monkeypatch):
    from datetime import datetime
    import accounts
    import live_account_sync as sync

    now = datetime(2026, 12, 1, 10, 0, tzinfo=sync.KST)
    linked = [{'acct_no': f'{i:011d}', 'acct_type': '01'} for i in range(1, 4)]
    path = tmp_path / 'accounts.json'
    for row in linked:
        accounts.register_live(linked, accounts.digest(row['acct_no']), '백필 확인', path)
    calls = []
    monkeypatch.setattr(sync, 'read_balance', lambda *_: {
        'Output_0': {'tot_aet_amt': 1000, 'tot_byn_amt': 0, 'tot_eal_amt': 0, 'orr_pbl_amt1': 1000}, 'Output_1': []})

    def history(_adapter, account, day):
        calls.append((account, day))
        return {'_pagination_complete': True, 'Output_0': []}

    monkeypatch.setattr(sync, 'read_order_history', history)
    sync.sync_cycle(tmp_path, None, accounts.load(path), linked, now)
    assert [day for _, day in calls[:3]] == [now.date()] * 3
    assert len(calls) == 4 and calls[-1][1] < now.date()


def test_balance_rate_limit_defers_remaining_cycle(tmp_path, monkeypatch):
    from datetime import datetime
    import accounts
    import live_account_sync as sync
    from nh_live_broker import LiveOrderBlocked

    now = datetime(2026, 12, 1, 10, 0, tzinfo=sync.KST)
    linked = [{'acct_no': f'{i:011d}', 'acct_type': '01'} for i in range(1, 3)]
    path = tmp_path / 'accounts.json'
    for row in linked:
        accounts.register_live(linked, accounts.digest(row['acct_no']), '조회 예산 확인', path)
    calls = []

    def balance(_adapter, number):
        calls.append(number)
        raise LiveOrderBlocked('broker rate limit')

    monkeypatch.setattr(sync, 'read_balance', balance)
    monkeypatch.setattr(sync, 'read_order_history', lambda *_: pytest.fail('rate limit must defer history too'))
    assert sync.sync_cycle(tmp_path, None, accounts.load(path), linked, now) is False
    assert len(calls) == 1
