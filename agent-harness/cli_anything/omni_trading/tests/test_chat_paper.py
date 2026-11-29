from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from cli_anything.omni_trading.core.chat_paper import PaperBook
from cli_anything.omni_trading.core.output import Refused


@pytest.fixture
def book(tmp_path):
    return PaperBook.create(tmp_path / 'simulation.sqlite3', cash=100_000,
                            quotes={'005930': {'bid': 990, 'ask': 1_000}},
                            holdings={'005930': 10}, clock=lambda: 1_000)


def test_buy_plan_approval_fill_and_replay_are_atomic(book):
    plan = book.plan('owner', 'request-1', symbol='005930', side='BUY', amount_krw=2_500)
    assert plan['mode'] == 'isolated_simulation' and plan['status'] == 'planned'
    assert plan['qty'] == 2 and plan['price'] == 1_000 and plan['fill'] is None
    assert book.plan('owner', 'request-1', symbol='005930', side='BUY', amount_krw=2_500) == plan
    with pytest.raises(Refused):
        book.plan('owner', 'request-1', symbol='005930', side='BUY', qty=1)
    with pytest.raises(Refused):
        book.approve('other', plan['plan_id'])
    filled = book.approve('owner', plan['plan_id'])
    assert filled['status'] == 'filled' and filled['fill']['qty'] == 2
    assert book.approve('owner', plan['plan_id']) == filled
    assert book.status('owner', plan['plan_id']) == filled
    assert book.snapshot('owner')['cash'] == 98_000
    assert book.snapshot('owner')['holdings'] == {'005930': 12}


def test_sell_limits_holdings_and_stale_plan_is_rejected(book):
    first = book.plan('owner', 'one', symbol='005930', side='SELL', amount_krw=100_000)
    assert first['qty'] == 10 and first['price'] == 990
    second = book.plan('owner', 'two', symbol='005930', side='SELL', qty=1)
    book.approve('owner', first['plan_id'])
    with pytest.raises(Refused, match='바뀌어'):
        book.approve('owner', second['plan_id'])
    assert book.status('owner', second['plan_id'])['fill'] is None
    assert book.snapshot('owner')['cash'] == 109_900


def test_expiry_and_quote_changes_never_fill(book):
    plan = book.plan('owner', 'q', symbol='005930', side='BUY', qty=1)
    with sqlite3.connect(book.path) as db:
        db.execute("UPDATE quotes SET ask=1100 WHERE symbol='005930'")
    with pytest.raises(Refused, match='호가'):
        book.approve('owner', plan['plan_id'])
    later = PaperBook(book.path, clock=lambda: 1_600)
    assert later.status('owner', plan['plan_id'])['status'] == 'expired'
    with pytest.raises(Refused, match='만료'):
        later.approve('owner', plan['plan_id'])


def test_duplicate_concurrent_approvals_record_one_fill(book):
    plan = book.plan('owner', 'same', symbol='005930', side='BUY', qty=1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: book.approve('owner', plan['plan_id']), range(4)))
    assert all(result['status'] == 'filled' for result in results)
    with sqlite3.connect(book.path) as db:
        assert db.execute('SELECT COUNT(*) FROM fills').fetchone()[0] == 1
        assert db.execute('SELECT cash FROM account').fetchone()[0] == 99_000


def test_concurrent_identical_requests_create_one_plan(book):
    with ThreadPoolExecutor(max_workers=4) as pool:
        plans = list(pool.map(lambda _: book.plan('owner', 'repeat', symbol='005930', side='BUY', qty=1), range(4)))
    assert len({plan['plan_id'] for plan in plans}) == 1
    assert all(plan['status'] == 'planned' for plan in plans)
    with sqlite3.connect(book.path) as db:
        assert db.execute('SELECT COUNT(*) FROM plans').fetchone()[0] == 1
        assert db.execute('SELECT COUNT(*) FROM fills').fetchone()[0] == 0


def test_non_planned_states_cannot_be_approved(book):
    plan = book.plan('owner', 'invalid-state', symbol='005930', side='BUY', qty=1)
    with sqlite3.connect(book.path) as db:
        db.execute("UPDATE plans SET state='cancelled' WHERE id=?", (plan['plan_id'],))
    before = book.snapshot('owner')
    with pytest.raises(Refused):
        book.approve('owner', plan['plan_id'])
    assert book.snapshot('owner') == before
    with sqlite3.connect(book.path) as db:
        assert db.execute('SELECT COUNT(*) FROM fills').fetchone()[0] == 0


@pytest.mark.parametrize('operation', ['status', 'approve'])
def test_filled_status_requires_matching_fill_evidence(book, operation):
    plan = book.plan('owner', 'fill-evidence', symbol='005930', side='BUY', qty=1)
    book.approve('owner', plan['plan_id'])
    with sqlite3.connect(book.path) as db:
        db.execute('DELETE FROM fills WHERE plan_id=?', (plan['plan_id'],))
    with pytest.raises(Refused, match='체결'):
        getattr(book, operation)('owner', plan['plan_id'])


def test_fill_write_failure_rolls_back_cash_and_holdings(book):
    plan = book.plan('owner', 'disk-failure', symbol='005930', side='BUY', qty=2)
    before = book.snapshot('owner')
    with sqlite3.connect(book.path) as db:
        db.execute("CREATE TRIGGER fail_fill BEFORE INSERT ON fills BEGIN SELECT RAISE(ABORT, 'failure'); END")
    with pytest.raises(Refused, match='저장하지 못했습니다'):
        book.approve('owner', plan['plan_id'])
    assert book.snapshot('owner') == before
    assert book.status('owner', plan['plan_id'])['status'] == 'planned'


def test_existing_file_never_becomes_a_simulation(tmp_path):
    path = tmp_path / 'orders.sqlite3'
    path.write_bytes(b'existing ledger')
    with pytest.raises(Refused):
        PaperBook.create(path, cash=10, quotes={})
    assert path.read_bytes() == b'existing ledger'
    with pytest.raises(Refused):
        PaperBook(path)


def test_book_rejects_a_file_replaced_after_open(book, tmp_path):
    replacement = tmp_path / 'other.sqlite3'
    with sqlite3.connect(replacement) as db:
        db.execute('CREATE TABLE account (id INTEGER, cash INTEGER)')
        db.execute('INSERT INTO account VALUES (1,123)')
    replacement.replace(book.path)
    with pytest.raises(Refused):
        book.snapshot('owner')
    with sqlite3.connect(book.path) as db:
        assert db.execute('SELECT cash FROM account').fetchone()[0] == 123


@pytest.mark.parametrize('kwargs', [
    {'side': 'BUY', 'qty': 0}, {'side': 'BUY', 'qty': 1, 'amount_krw': 1000},
    {'side': 'BUY', 'all_shares': True}, {'side': 'SELL', 'qty': 11},
    {'side': 'BUY', 'amount_krw': 1}, {'side': 'BUY', 'qty': 101},
])
def test_invalid_orders_do_not_change_ledger(book, kwargs):
    before = book.snapshot('owner')
    with pytest.raises(Refused):
        book.plan('owner', 'bad', symbol='005930', **kwargs)
    assert book.snapshot('owner') == before
