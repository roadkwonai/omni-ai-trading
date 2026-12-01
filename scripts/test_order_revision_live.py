from datetime import datetime
from unittest.mock import patch

import pytest

from nh_live_follow import KST, has_revision, pending_step, revision_step
from src.tools.nhplug_live_guard import LiveOrderBlocked, LiveOrderGuard


def open_history(account, day, number=42):
    return {'_day': day, '_account': account, '_pagination_complete': True,
            'rsp_cd': '00166', 'rsp_msg': '조회가 완료되었습니다.',
            'Output_0': [{'itg_orr_no': number, 'iem_cd': '005930', 'sby_dit_cd_nm': '현금매수',
                          'orr_qty': 3, 'tot_cns_qty': 1, 'ny_cns_qty': 2, 'can_qty': 0}]}


def test_idle_revision_check_does_not_create_a_ledger(tmp_path):
    guard = LiveOrderGuard('12345678901', tmp_path, symbols=('005930',))
    assert not has_revision(guard, datetime.now(KST))
    assert not (tmp_path / 'live-orders.sqlite3').exists()


def test_revision_request_registers_before_cancelling_original(tmp_path):
    account = '12345678901'
    day = datetime.now(KST).strftime('%Y%m%d')
    intent = 'a' * 64
    guard = LiveOrderGuard(account, tmp_path, symbols=('005930',))
    with guard._db() as db:
        db.execute('INSERT INTO live_intents VALUES (?,?,?,?,?,?,?,?,?)',
                   (intent, guard.scope, day, 'krstockOrderCashBuy', '005930', 3, 42, 'acknowledged', 0))
    with patch('manual_order_cancel.read_request', return_value=(2, 122900)), \
         patch.object(guard, 'reconcile', side_effect=LiveOrderBlocked('open')), \
         patch('src.live.halt.halt_flag_set', return_value=False), \
         patch('nh_guarded_live.execute', return_value='cancel') as send:
        result = pending_step(None, guard, {}, account, {'history': open_history(account, day)}, {}, True, revision_allowed=True)
    assert result['action'] == 'CANCEL_PENDING'
    assert send.call_count == 1
    with guard._db() as db:
        row = db.execute('SELECT original,quantity,price FROM order_revisions').fetchone()
    assert row == (intent, 2, 122900)


def test_accelerated_revision_cancellation_rechecks_cutoff_at_transport(tmp_path, monkeypatch):
    account, intent = '12345678901', 'a' * 64
    before = datetime(2026, 12, 1, 14, 29, 59, tzinfo=KST)
    end = before.replace(minute=30, second=0)
    day = before.strftime('%Y%m%d')
    clock = [before]
    guard = LiveOrderGuard(account, tmp_path, symbols=('005930',))
    with guard._db() as db:
        db.execute('INSERT INTO live_intents VALUES (?,?,?,?,?,?,?,?,?)',
                   (intent, guard.scope, day, 'krstockOrderCashBuy', '005930', 3, 42, 'acknowledged', 0))
    monkeypatch.setattr('nh_live_follow.datetime', type('Clock', (), {'now': staticmethod(lambda _: clock[0])}))

    def execute(*_, pre_reserve_check):
        assert pre_reserve_check()
        clock[0] = end
        assert not pre_reserve_check()
        return 'guard-blocked'

    with patch('manual_order_cancel.read_request', return_value=(2, 122900)), \
         patch.object(guard, 'reconcile', side_effect=LiveOrderBlocked('open')), \
         patch('src.live.halt.halt_flag_set', return_value=False), \
         patch('nh_guarded_live.execute', side_effect=execute) as send:
        pending_step(None, guard, {}, account, {'history': open_history(account, day)}, {}, True,
                     revision_allowed=True, revision_cutoff=lambda _: '14:30')
    send.assert_called_once()


@pytest.mark.parametrize(('instruction', 'age'), [((2, 122900), 0), ('cancel', 0), (None, 70)])
def test_cancellation_does_not_refetch_for_an_unverified_open_order(tmp_path, monkeypatch, instruction, age):
    account, intent = '12345678901', 'a' * 64
    now = datetime(2026, 12, 1, 10, 0, tzinfo=KST)
    day = now.strftime('%Y%m%d')
    guard = LiveOrderGuard(account, tmp_path, symbols=('005930',))
    with guard._db() as db:
        db.execute('INSERT INTO live_intents VALUES (?,?,?,?,?,?,?,?,?)',
                   (intent, guard.scope, day, 'krstockOrderCashBuy', '005930', 3, 42, 'acknowledged', 0))
        db.execute('CREATE TABLE observed_pending (fingerprint TEXT PRIMARY KEY, first_seen REAL NOT NULL)')
        db.execute('INSERT INTO observed_pending VALUES (?, strftime(\'%s\', \'now\') - ?)', (intent, age))
    monkeypatch.setattr('nh_live_follow.datetime', type('Clock', (), {'now': staticmethod(lambda _: now)}))
    history = open_history(account, day, number=43)
    with patch('manual_order_cancel.read_request', return_value=instruction), \
         patch('src.live.halt.halt_flag_set', return_value=False), \
         patch('nh_guarded_live.execute') as send:
        result = pending_step(None, guard, {}, account, {'history': history}, {}, True,
                              revision_allowed=True, revision_cutoff=lambda _: '14:30')
    assert result['action'] == 'RECONCILE'
    send.assert_not_called()


def test_revision_cannot_accelerate_cancellation_after_side_deadline(tmp_path, monkeypatch):
    account, intent = '12345678901', 'a' * 64
    now = datetime(2026, 12, 1, 14, 30, tzinfo=KST)
    day = now.strftime('%Y%m%d')
    guard = LiveOrderGuard(account, tmp_path, symbols=('005930',))
    with guard._db() as db:
        db.execute('INSERT INTO live_intents VALUES (?,?,?,?,?,?,?,?,?)',
                   (intent, guard.scope, day, 'krstockOrderCashBuy', '005930', 3, 42, 'acknowledged', 0))
    monkeypatch.setattr('nh_live_follow.datetime', type('Clock', (), {'now': staticmethod(lambda _: now)}))
    with patch('manual_order_cancel.read_request', return_value=(2, 122900)), \
         patch.object(guard, 'reconcile', side_effect=LiveOrderBlocked('open')), \
         patch('src.live.halt.halt_flag_set', return_value=False), \
         patch('nh_guarded_live.execute') as send:
        result = pending_step(None, guard, {}, account, {'history': {'_day': day}}, {}, True,
                              revision_allowed=True, revision_cutoff=lambda side: '14:30' if side == 'BUY' else '15:00')
    assert result['action'] == 'RECONCILE'
    send.assert_not_called()
    with guard._db() as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='order_revisions'").fetchone()


def test_revision_cannot_cancel_a_pending_protective_sell(tmp_path):
    account = '12345678901'
    day = datetime.now(KST).strftime('%Y%m%d')
    intent = 'a' * 64
    guard = LiveOrderGuard(account, tmp_path, symbols=('005930',))
    with guard._db() as db:
        db.execute('INSERT INTO live_intents VALUES (?,?,?,?,?,?,?,?,?)',
                   (intent, guard.scope, day, 'krstockOrderCashSell', '005930', 3, 42, 'acknowledged', 0))
        db.execute('CREATE TABLE follow_exits (scope, day, symbol, reason, PRIMARY KEY(scope,day,symbol))')
        db.execute('INSERT INTO follow_exits VALUES (?,?,?,?)', (guard.scope, day, '005930', 'stop'))
    with patch('manual_order_cancel.read_request', return_value=(2, 122900)), \
         patch.object(guard, 'reconcile', side_effect=LiveOrderBlocked('open')), \
         patch('src.live.halt.halt_flag_set', return_value=False), \
         patch('nh_guarded_live.execute') as send:
        result = pending_step(None, guard, {}, account, {'history': {'_day': day}}, {}, True, revision_allowed=True)
    assert result['action'] == 'RECONCILE'
    send.assert_not_called()
    with guard._db() as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='order_revisions'").fetchone()


def test_persisted_revision_prevents_automatic_replacement_after_restart_without_marker(tmp_path):
    from order_revision import register

    account, intent = '12345678901', 'a' * 64
    now = datetime.now(KST)
    day = now.strftime('%Y%m%d')
    guard = LiveOrderGuard(account, tmp_path, symbols=('005930',))
    with guard._db() as db:
        db.execute('INSERT INTO live_intents VALUES (?,?,?,?,?,?,?,?,?)',
                   (intent, guard.scope, day, 'krstockOrderCashSell', '005930', 3, 42, 'acknowledged', 0))
        register(db, intent, 2, 122900)

    def reconcile(*_):
        with guard._db() as db:
            db.execute("UPDATE live_intents SET state='terminal' WHERE fingerprint=?", (intent,))
        return {'filled': 0, 'cancelled': 3}

    with patch.object(guard, 'reconcile', side_effect=reconcile):
        result = pending_step(None, guard, {}, account, {'history': {'_day': day}}, {}, True, revision_allowed=True)
    assert result['action'] == 'RECONCILED'
    assert not result.get('cancelled_sells')
    assert has_revision(guard, now)


def test_original_and_its_cancel_resolve_in_one_history_read(tmp_path):
    from order_revision import register

    account, original, cancel = '12345678901', 'a' * 64, 'b' * 64
    now = datetime.now(KST)
    day = now.strftime('%Y%m%d')
    guard = LiveOrderGuard(account, tmp_path, symbols=('005930',))
    with guard._db() as db:
        db.executemany('INSERT INTO live_intents VALUES (?,?,?,?,?,?,?,?,?)', [
            (original, guard.scope, day, 'krstockOrderCashBuy', '005930', 3, 42, 'acknowledged', 0),
            (cancel, guard.scope, day, 'krstockOrderCancel', '005930', 3, 42, 'uncertain', 0),
        ])
        register(db, original, 2, 122900)
    history = {'_day': day, '_account': account, '_pagination_complete': True,
               'rsp_cd': '00166', 'rsp_msg': '조회가 완료되었습니다.',
               'Output_0': [{'itg_orr_no': 42, 'iem_cd': '005930', 'sby_dit_cd_nm': '현금매수',
                             'orr_qty': 3, 'tot_cns_qty': 2, 'ny_cns_qty': 0, 'can_qty': 1}]}
    result = pending_step(None, guard, {}, account, {'history': history}, {}, True, revision_allowed=True)
    assert result['action'] == 'RECONCILED'
    assert result['pending'] == 0
    assert has_revision(guard, now)


def test_confirmed_partial_fill_limits_replacement_and_restart_does_not_resend(tmp_path):
    from order_revision import register
    account = '12345678901'
    now = datetime.now(KST)
    day = now.strftime('%Y%m%d')
    intent = 'a' * 64
    guard = LiveOrderGuard(account, tmp_path, symbols=('005930',))
    with guard._db() as db:
        db.execute('INSERT INTO live_intents VALUES (?,?,?,?,?,?,?,?,?)',
                   (intent, guard.scope, day, 'krstockOrderCashBuy', '005930', 3, 42, 'terminal', 2))
        register(db, intent, 2, 122900)
    assert has_revision(guard, now)
    record = {'connected_at': 'fixture'}
    with patch('nh_guarded_live.execute', return_value='child') as send:
        assert revision_step(None, guard, {}, account, record, 'live-1', now,
                             execute_orders=True, protected=True) is None
        result = revision_step(None, guard, {}, account, record, 'live-1', now, execute_orders=True)
        assert result['intent'] == 'child'
        assert send.call_args.args[4]['orr_qty'] == 1
        assert send.call_args.kwargs['revision_of'] == intent
        assert revision_step(None, guard, {}, account, record, 'live-1', now, execute_orders=True) is None
        assert send.call_count == 1
