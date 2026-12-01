from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from manual_order_cancel import queue
from nh_live_follow import KST, pending_step
from src.tools.nhplug_live_guard import LiveOrderBlocked, LiveOrderGuard

ACCOUNT = '12345678901'
SYMBOL = '005930'
INTENT = 'a' * 64


def setup_order(tmp_path, operation='krstockOrderCashSell', day=None):
    guard = LiveOrderGuard(ACCOUNT, tmp_path, symbols=(SYMBOL,))
    today = datetime.now(KST).strftime('%Y%m%d')
    with guard._db() as db:
        db.execute('INSERT INTO live_intents VALUES (?,?,?,?,?,?,?,?,?)',
                   (INTENT, guard.scope, day or today, operation, SYMBOL, 3, 42, 'acknowledged', 0))
    return guard, today


def test_manual_request_cancels_without_waiting_and_respects_switch(tmp_path):
    guard, today = setup_order(tmp_path)
    queue(tmp_path, 'live', ACCOUNT, today, SYMBOL, 42, INTENT)
    with patch.object(guard, 'reconcile', side_effect=LiveOrderBlocked('still open')), \
         patch('src.live.halt.halt_flag_set', return_value=False), \
         patch('nh_guarded_live.execute', return_value='cancel') as send, \
         patch.object(guard, '_db', wraps=guard._db) as connections:
        from test_order_revision_live import open_history
        history = open_history(ACCOUNT, today)
        history['Output_0'][0]['sby_dit_cd_nm'] = '현금매도'
        snapshot = {'history': history}
        assert pending_step(None, guard, {}, ACCOUNT, snapshot, {}, False)['action'] == 'RECONCILE'
        send.assert_not_called()
        assert pending_step(None, guard, {}, ACCOUNT, snapshot, {}, True)['action'] == 'CANCEL_PENDING'
        assert send.call_count == 1
        assert send.call_args.args[4]['org_mkt_orr_no'] == 42
        assert connections.call_count == 2  # one SQLite connection for pending-order metadata per cycle


def test_old_order_or_history_does_not_authorize_manual_cancel(tmp_path):
    yesterday = (datetime.now(KST) - timedelta(days=1)).strftime('%Y%m%d')
    guard, today = setup_order(tmp_path, day=yesterday)
    with patch.dict('sys.modules', {'manual_order_cancel': SimpleNamespace(read_request=lambda *args: 'cancel')}), \
         patch.object(guard, 'reconcile', side_effect=LiveOrderBlocked('still open')), \
         patch('src.live.halt.halt_flag_set', return_value=False), \
         patch('nh_guarded_live.execute') as send:
        assert pending_step(None, guard, {}, ACCOUNT, {'history': {'_day': today}}, {}, True)['action'] == 'RECONCILE'
        send.assert_not_called()


def test_manual_sell_cancel_does_not_trigger_same_cycle_replacement(tmp_path):
    guard, today = setup_order(tmp_path)
    def reconcile(intent, history):
        with guard._db() as db:
            db.execute("UPDATE live_intents SET state='terminal' WHERE fingerprint=?", (intent,))
        return {'filled': 0, 'cancelled': 3}
    with patch.dict('sys.modules', {'manual_order_cancel': SimpleNamespace(read_request=lambda *args: 'cancel')}), \
         patch.object(guard, 'reconcile', side_effect=reconcile):
        result = pending_step(None, guard, {}, ACCOUNT, {'history': {'_day': today}}, {}, True)
    assert result['action'] == 'RECONCILED'
    assert not result.get('cancelled_sells')


def test_manual_partial_fill_waits_for_reconciliation_and_never_retries_cancel(tmp_path):
    guard, today = setup_order(tmp_path, operation='krstockOrderCashBuy')
    with guard._db() as db:
        db.execute('INSERT INTO live_intents VALUES (?,?,?,?,?,?,?,?,?)',
                   ('cancel', guard.scope, today, 'krstockOrderCancel', SYMBOL, 3, 42, 'uncertain', 0))
    requested = lambda root, intent, day, symbol, number: intent == INTENT
    with patch.dict('sys.modules', {'manual_order_cancel': SimpleNamespace(read_request=lambda *args: 'cancel' if requested(*args) else None)}), \
         patch.object(guard, 'reconcile', side_effect=LiveOrderBlocked('partially filled')), \
         patch('src.live.halt.halt_flag_set', return_value=False), \
         patch('nh_guarded_live.execute') as send:
        result = pending_step(None, guard, {}, ACCOUNT, {'history': {'_day': today}}, {}, True)
    assert result['action'] == 'RECONCILE'
    assert result['pending'] == 2
    send.assert_not_called()
