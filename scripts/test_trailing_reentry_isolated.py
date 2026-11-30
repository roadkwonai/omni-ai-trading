"""Exercise the protected reentry lifecycle with a local quote and virtual order book."""
from datetime import datetime, timedelta
import json
import sqlite3
from zoneinfo import ZoneInfo

import pytest

from live_adaptive_reentry import confirmed_stop, entry_guard
import nh_paper_isolated as paper
from virtual_paper_broker import VirtualBroker

KST = ZoneInfo('Asia/Seoul')
SYMBOL = '437730'
ACCOUNT = '00000000000'
DAY = '20261130'


def test_partial_cancel_restart_and_no_duplicate_trailing_reentry(tmp_path, monkeypatch):
    now = datetime(2026, 11, 30, 9, 28, 10, tzinfo=KST)
    quote = {'bidp': 67900, 'askp': 68000}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    class Quotes:
        def call_tool(self, tool, arguments):
            assert (tool, arguments) == ('get_stock_price', {'stock_code': SYMBOL})
            return {'status': 'ok', 'data': {'rsp_cd': '00000', 'Output_0': {
                'iem_cd': SYMBOL, 'market_status': '1', 'hoga_bsop_hour': now.strftime('%H:%M:%S'), **quote,
            }}}

    monkeypatch.setattr(paper, 'datetime', Clock)
    monkeypatch.setattr(paper, 'order_session', lambda at: True)
    monkeypatch.setattr(paper, 'buy_paused', lambda symbol: False)
    broker_path = tmp_path / 'virtual.sqlite3'
    orders_path = tmp_path / 'orders.sqlite3'
    market_path = tmp_path / 'trading-ledger.sqlite3'
    broker = VirtualBroker(broker_path, Quotes(), cash=1_500_000, clock=lambda: now)
    db = paper.connect_journal(orders_path, paper.account_hash(ACCOUNT))

    def submit(side, qty, limit, *, cycle=None, trigger=None, check=lambda: True):
        return paper.submit(db, broker, ACCOUNT, DAY, SYMBOL, side, qty, limit, cycle_id=cycle,
                            sell_trigger=trigger, etf7=True, allowed={SYMBOL}, signal_check=check,
                            deadline_ms=2**52)

    def settle():
        row = db.execute("SELECT * FROM intents WHERE status!='terminal'").fetchone()
        return paper.reconcile(db, broker, ACCOUNT, row, stopping=True)

    submit('BUY', 10, quote['askp'])
    assert settle()
    now = now.replace(hour=9, minute=33, second=47)
    quote.update(bidp=69300, askp=69400)
    submit('SELL', 5, quote['bidp'], trigger='take_profit')
    assert settle()

    cycle = 'a' * 32
    now = now.replace(hour=9, minute=49, second=54)
    quote.update(bidp=71700, askp=71800)
    submit('SELL', 5, quote['bidp'], cycle=cycle, trigger='risk')
    with sqlite3.connect(market_path) as ledger:
        ledger.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        ledger.execute('INSERT INTO events_v2 VALUES(?,?,?)', ('2026-11-30T09:48:53+09:00', 'v2_risk_exit',
                       json.dumps({'symbol': SYMBOL, 'cycle_id': cycle, 'reason': 'trailing_stop'})))
    assert confirmed_stop(db, market_path, SYMBOL, now)['status'] == 'open'
    assert settle()
    assert paper.owned_positions(db) == {}
    assert confirmed_stop(db, market_path, SYMBOL, now)['reason'] == 'trailing_stop'

    now = now.replace(hour=11, minute=49, second=10)
    quote.update(bidp=72000, askp=72100)
    market = {'time': '2026-11-30T11:48:02+09:00', 'index_intraday': {'markets': {'KOSDAQ': {
        'as_of': '11:49', 'last_30': [['11:45', 732.20], ['11:46', 732.97], ['11:47', 733.06],
                                     ['11:48', 732.94], ['11:49', 732.88]],
    }}}}

    def decision():
        return entry_guard(db, tmp_path, SYMBOL, 'jev', {SYMBOL: 71700}, quote['askp'],
                           now, {}, '코스닥', snapshot=market)[0]

    allowed = decision()
    assert (allowed.reason, allowed.size_fraction) == ('market_recovered', .25)
    qty = int(8 * allowed.size_fraction)
    # A moving ask leaves the entire limit order resting. Settled zero-fill cancellation consumes no reentry.
    _, cancelled = submit('BUY', qty, 72000)
    assert not settle()
    with pytest.raises(ValueError, match='previous submission requires reconciliation'):
        submit('BUY', qty, 72000)
    assert settle()
    assert broker.db.execute('SELECT filled,cancelled FROM orders WHERE number=?', (cancelled,)).fetchone() == (0, qty)
    assert decision().status == 'allowed'

    _, partial = submit('BUY', qty, 72000)
    # The virtual book has full-fill semantics. Inject a broker partial into its order-history surface.
    with broker.db:
        broker.db.execute('UPDATE orders SET filled=1,fill_price=72000 WHERE number=?', (partial,))
        broker.db.execute("UPDATE account SET value=value-72000 WHERE name='cash'")
    assert not settle()
    db.close()
    broker.db.close()
    db = paper.connect_journal(orders_path, paper.account_hash(ACCOUNT))
    broker = VirtualBroker(broker_path, Quotes(), clock=lambda: now)
    try:
        with pytest.raises(ValueError, match='previous submission requires reconciliation'):
            submit('BUY', qty, 72000)
        assert settle()
        assert broker.db.execute('SELECT filled,cancelled FROM orders WHERE number=?', (partial,)).fetchone() == (1, 1)
        positions = paper.owned_positions(db)
        assert positions == {SYMBOL: 1}
        balance = paper.paper_pages(broker, 'krstockInquiryBalance', {'act_no': ACCOUNT}, 'Output_1')
        paper.verify_positions(balance['Output_1'], positions, etf7=True)
        now += timedelta(seconds=1)
        submit('SELL', 1, 72000, trigger='model')
        assert settle()
        assert decision().reason == 'daily_reentry_limit'
        assert db.execute("SELECT COUNT(*) FROM intents WHERE status!='terminal'").fetchone() == (0,)
        assert broker.db.execute('SELECT COUNT(*) FROM orders').fetchone() == (6,)
    finally:
        broker.db.close()
        db.close()
