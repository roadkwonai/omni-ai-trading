"""Exercise the recovery comparison with isolated virtual books and no remote services."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import nh_paper_isolated as paper
from src.tools.nhplug_loss import check_loss
from strength_entry_replay import recovery_review
from virtual_paper_broker import VirtualBroker

KST = ZoneInfo('Asia/Seoul')
ACCOUNT = '00000000000'
SYMBOL = '039490'
GATE_AT = datetime(2026, 11, 30, 12, 3, 13, tzinfo=KST)


def observation(stamp, bar, reason, price):
    return {'time': f'2026-11-30T{stamp}+09:00', 'bar_end': f'2026-11-30T{bar}+09:00',
            'why': reason, 'price': price}


KIWOOM = [
    observation('11:59:37', '11:58:00', 'volume_not_rising', 260500),
    observation('12:00:47', '11:59:00', 'trend_not_rising', 260000),
    observation('12:01:57', '12:00:00', 'trend_not_rising', 260000),
    observation('12:03:09', '12:02:00', 'eligible', 260500),
]


class Quotes:
    def __init__(self):
        self.calls = 0

    def call_tool(self, tool, arguments):
        assert tool == 'get_stock_price'
        assert arguments == {'stock_code': SYMBOL}
        self.calls += 1
        return {'status': 'ok', 'data': {'rsp_cd': '00000', 'Output_0': {
            'iem_cd': SYMBOL, 'market_status': '1',
            'hoga_bsop_hour': datetime.now(KST).strftime('%H:%M:%S'),
            'bidp': 260500, 'askp': 261000,
        }}}


@pytest.fixture
def books(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path))
    monkeypatch.setattr(paper, 'order_session', lambda now: True)
    monkeypatch.setattr(paper, 'buy_paused', lambda symbol: False)
    accounts = []

    def create(name, *, limits=None):
        folder = tmp_path / name
        folder.mkdir()
        reader = Quotes()
        broker = VirtualBroker(folder / 'virtual.sqlite3', reader, cash=1_000_000, limits=limits)
        db = paper.connect_journal(folder / 'orders.sqlite3', paper.account_hash(ACCOUNT))
        accounts.append((db, broker))
        return db, broker, reader

    yield create
    for db, broker in accounts:
        db.close()
        broker.db.close()


def submit(db, broker, *, price=261000, check=lambda: True):
    return paper.submit(db, broker, ACCOUNT, datetime.now(KST).strftime('%Y%m%d'), SYMBOL, 'BUY', 1, price,
                        etf7=True, allowed={SYMBOL}, signal_check=check, deadline_ms=2**52)


def settle(db, broker):
    pending = db.execute("SELECT id,day,symbol,side,qty,price,status,order_number,created "
                         "FROM intents WHERE status!='terminal'").fetchone()
    return paper.reconcile(db, broker, ACCOUNT, pending, stopping=True)


def test_kiwoom_baseline_fill_and_shadow_wait_are_separate_virtual_books(books):
    baseline_db, baseline_broker, _ = books('baseline')
    shadow_db, shadow_broker, shadow_quotes = books('shadow')
    assert recovery_review(KIWOOM, GATE_AT)['reason'] == 'recovery_unconfirmed'
    submit(baseline_db, baseline_broker)
    assert settle(baseline_db, baseline_broker)
    assert baseline_db.execute('SELECT side,quantity,price FROM fills').fetchall() == [('BUY', 1, 261000)]

    with pytest.raises(paper.PaperOrderNotSent):
        submit(shadow_db, shadow_broker, check=lambda: recovery_review(KIWOOM, GATE_AT)['status'] == 'permit')
    assert shadow_quotes.calls == 0
    assert shadow_broker.db.execute('SELECT COUNT(*) FROM orders').fetchone() == (0,)
    assert paper.owned_positions(shadow_db) == {}


def test_consecutive_recovery_protects_duplicate_and_reconciles_cancel(books):
    db, broker, _ = books('recovery')
    observations = KIWOOM + [observation('12:04:10', '12:03:00', 'eligible', 261000)]
    gate_at = GATE_AT.replace(minute=4, second=15)
    def check():
        return recovery_review(observations, gate_at)['status'] == 'permit'
    assert check()
    _, number = submit(db, broker, price=260500, check=check)
    with pytest.raises(ValueError, match='previous submission requires reconciliation'):
        submit(db, broker, price=260500, check=check)
    assert not settle(db, broker)
    assert settle(db, broker)
    assert broker.db.execute('SELECT filled,cancelled FROM orders WHERE number=?', (number,)).fetchone() == (0, 1)
    assert db.execute("SELECT COUNT(*) FROM intents WHERE status!='terminal'").fetchone() == (0,)
    assert paper.owned_positions(db) == {}


def test_order_amount_and_daily_loss_protect_the_recovered_candidate(books, monkeypatch):
    import src.tools.nhplug_order_guard as order_guard

    observations = KIWOOM + [observation('12:04:10', '12:03:00', 'eligible', 261000)]
    gate_at = GATE_AT.replace(minute=4, second=15)
    assert recovery_review(observations, gate_at)['status'] == 'permit'
    db, broker, reader = books('limits', limits={'order_krw': 260999})
    with pytest.raises(paper.PaperOrderGuardRefused, match='single order limit'):
        submit(db, broker)
    assert broker.db.execute('SELECT COUNT(*) FROM orders').fetchone() == (0,)

    monkeypatch.setattr(order_guard, 'paper_limits', lambda: {'daily_loss_krw': 300000})
    snapshot = {'status': 'ok', 'data': {'rsp_cd': '00000', 'rsp_msg': '조회가 완료되었습니다',
                'Output_0': {'sby_pls_amt': -300000, 'sdr_xps': 0, 'eal_pls_amt': 0}}}
    loss = check_loss(snapshot, gate_at, 'isolated')
    assert not loss['allowed'] and loss['latched']
    before = reader.calls
    with pytest.raises(paper.PaperOrderNotSent):
        submit(db, broker, check=lambda: loss['allowed'])
    assert reader.calls == before
    assert broker.db.execute('SELECT COUNT(*) FROM orders').fetchone() == (0,)


def test_early_pullback_uses_guarded_virtual_order_path(books):
    from early_pullback import evaluate

    observed = datetime(2026, 11, 30, 12, 7, 20, tzinfo=KST)
    candidate = {'first_seen': '2026-11-30T12:00:00+09:00', 'first_price': 260000,
                 'observed_at': '2026-11-30T12:05:00+09:00'}
    prices = [(260100, 260300, 259900, 260200), (260200, 261500, 260200, 261300),
              (261300, 261300, 260500, 260700), (260700, 260800, 260300, 260500),
              (260500, 261050, 260400, 261000)]
    rows = [{'bsop_time': f'120{minute}00', 'bsop_date': '20261130', 'market': 'KRX',
             'stck_oprc': opened, 'stck_hgpr': high, 'stck_lwpr': low, 'stck_prpr': close, 'vol': 100}
            for minute, (opened, high, low, close) in reversed(list(enumerate(prices, start=1)))]
    assert evaluate(candidate, rows, observed, ask=261000)['status'] == 'ready'

    db, broker, quotes = books('early_pullback_chase')
    with pytest.raises(paper.PaperOrderNotSent):
        submit(db, broker, price=263000,
               check=lambda: evaluate(candidate, rows, observed, ask=263000)['status'] == 'ready')
    assert quotes.calls == 0
    assert broker.db.execute('SELECT COUNT(*) FROM orders').fetchone() == (0,)

    db, broker, quotes = books('early_pullback_fill')
    submit(db, broker, check=lambda: evaluate(candidate, rows, observed, ask=261000)['status'] == 'ready')
    with pytest.raises(ValueError, match='previous submission requires reconciliation'):
        submit(db, broker)
    assert settle(db, broker)
    assert db.execute('SELECT side,quantity,price FROM fills').fetchall() == [('BUY', 1, 261000)]

    db, broker, _ = books('early_pullback_order_cap', limits={'order_krw': 260999})
    with pytest.raises(paper.PaperOrderGuardRefused, match='single order limit'):
        submit(db, broker, check=lambda: evaluate(candidate, rows, observed, ask=261000)['status'] == 'ready')
    assert broker.db.execute('SELECT COUNT(*) FROM orders').fetchone() == (0,)
