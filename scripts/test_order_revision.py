import sqlite3

import pytest


def test_repeated_registration_does_not_rewrite_the_original_request():
    from order_revision import register

    with sqlite3.connect(':memory:') as db:
        register(db, 'original', 2, 122900)
        statements = []
        db.set_trace_callback(statements.append)
        register(db, 'original', 1, 122800)
        db.set_trace_callback(None)
        assert db.execute('SELECT quantity,price FROM order_revisions').fetchone() == (2, 122900)
    assert len(statements) == 1
    assert statements[0].lstrip().startswith('SELECT')


def test_revision_uses_confirmed_cancelled_remainder_and_links_one_child(tmp_path):
    from order_revision import claim, link, register, select

    path = tmp_path / 'orders.sqlite3'
    original, child = 'a' * 32, 'b' * 32
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE intents(id, day, symbol, side, qty, status, order_number)')
        db.execute('CREATE TABLE fills(order_id, quantity)')
        db.execute('INSERT INTO intents VALUES (?, ?, ?, ?, ?, ?, ?)',
                   (original, '20261201', '005930', 'BUY', 5, 'acknowledged', 1234))
        register(db, original, 4, 122900)
        assert select(db, 'paper', '20261201') is None
        db.execute("UPDATE intents SET status='terminal'")
        db.execute('INSERT INTO fills VALUES (?, ?)', (original, 3))

    with sqlite3.connect(path) as db:
        assert select(db, 'paper', '20261202') is None
        revision = select(db, 'paper', '20261201')
        assert (revision.original, revision.number, revision.quantity, revision.price) == (original, 1234, 2, 122900)
        assert claim(db, original)
    with sqlite3.connect(path) as db:
        assert select(db, 'paper', '20261201') is None
        assert not claim(db, original)
        link(db, original, child)
        with pytest.raises(ValueError, match='revision'):
            link(db, original, 'c' * 32)
        assert db.execute('SELECT child FROM order_revisions').fetchone() == (child,)


def test_cancel_and_revision_cannot_queue_against_the_same_original(tmp_path, monkeypatch):
    import manual_order_cancel as requests

    original = 'a' * 32
    args = (tmp_path, 'paper', '12345678901', '20261201', '005930', 1234, original)
    marker_args = (tmp_path, original, '20261201', '005930', 1234)
    monkeypatch.setattr(requests, 'managed', lambda *_: {('005930', 1234): original})

    with pytest.raises(ValueError):
        requests.queue(*args, quantity=0, price=122900)
    requests.queue(*args, quantity=2, price=122900)
    requests.queue(*args, quantity=2, price=122900)
    assert requests.revision(*marker_args) == (2, 122900)
    assert not requests.requested(*marker_args)
    with pytest.raises(ValueError):
        requests.queue(*args)
    with pytest.raises(ValueError):
        requests.queue(*args, quantity=2, price=122800)


@pytest.mark.parametrize(('status', 'expected'), [('terminal', 'no_order'), ('uncertain', 'attempted')])
def test_revision_history_distinguishes_proven_presend_abort_from_unknown(status, expected):
    from order_revision import claim, link, register, report

    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE intents(id, day, symbol, status, order_number)')
        db.executemany('INSERT INTO intents VALUES (?, ?, ?, ?, ?)', [
            ('original', '20261201', '005930', 'terminal', 42),
            ('child', '20261201', '005930', status, None),
        ])
        register(db, 'original', 2, 122900)
        assert claim(db, 'original')
        link(db, 'original', 'child')
        assert report(db, 'paper', '20261201') == [('005930', 42, None, expected, 2, 122900)]
