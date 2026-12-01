import sqlite3

import pytest


def test_cancel_request_is_bound_to_the_paper_account_day_and_original_order(tmp_path):
    from manual_order_cancel import managed, queue, requested
    from nh_paper_isolated import account_hash

    account = '12345678901'
    intent = 'a' * 32
    day = '20261201'
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE meta(name, value)')
        db.execute('INSERT INTO meta VALUES (?, ?)', ('account_sha256', account_hash(account)))
        db.execute('CREATE TABLE intents(id, day, symbol, order_number, status, side)')
        db.execute('CREATE TABLE cancels(order_id)')
        db.execute('INSERT INTO intents VALUES (?, ?, ?, ?, ?, ?)',
                   (intent, day, '005930', 1234, 'acknowledged', 'BUY'))

    assert managed(tmp_path, 'paper', account, day) == {('005930', 1234): intent}
    with pytest.raises(ValueError):
        queue(tmp_path, 'paper', '98765432101', day, '005930', 1234, intent)
    assert not requested(tmp_path, intent, day, '005930', 1234)
    queue(tmp_path, 'paper', account, day, '005930', 1234, intent)
    queue(tmp_path, 'paper', account, day, '005930', 1234, intent)
    assert requested(tmp_path, intent, day, '005930', 1234)
    assert not requested(tmp_path, intent, '20261202', '005930', 1234)
    assert not requested(tmp_path, intent, day, '005930', 1235)
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute("UPDATE intents SET status='terminal'")
    with pytest.raises(ValueError):
        queue(tmp_path, 'paper', account, day, '005930', 1234, intent)


def test_live_managed_orders_are_scoped_to_account_and_never_include_cancel_intents(tmp_path):
    from manual_order_cancel import managed
    from src.tools.nhplug_live_guard import LiveOrderGuard

    account = '12345678901'
    guard = LiveOrderGuard(account, tmp_path)
    day = '20261201'
    with guard._db() as db:
        rows = [
            ('a' * 64, guard.scope, day, 'krstockOrderCashBuy', '005930', 2, 1234, 'acknowledged'),
            ('b' * 64, guard.scope, day, 'krstockOrderCancel', '005930', 2, 1234, 'uncertain'),
            ('c' * 64, 'other_scope', day, 'krstockOrderCashSell', '005930', 2, 4321, 'acknowledged'),
        ]
        db.executemany('INSERT INTO live_intents VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)', rows)

    assert managed(tmp_path, 'live', account, day) == {}
    with guard._db() as db:
        db.execute("DELETE FROM live_intents WHERE operation='krstockOrderCancel'")
    assert managed(tmp_path, 'live', account, day) == {('005930', 1234): 'a' * 64}
    assert managed(tmp_path, 'live', '98765432101', day) == {}
