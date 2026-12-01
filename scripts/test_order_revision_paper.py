from unittest.mock import patch
from datetime import datetime

import pytest

import nh_paper_isolated as paper


def test_paper_replacement_honors_cash_then_links_only_the_confirmed_remainder(tmp_path, monkeypatch):
    from manual_order_cancel import revision_history
    from order_revision import register

    now = datetime(2026, 12, 1, 11, 0, tzinfo=paper.KST)
    monkeypatch.setattr(paper, 'datetime', type('Clock', (), {'now': staticmethod(lambda _: now)}))
    monkeypatch.setattr(paper, 'ensure_trading_open', lambda *_: None)
    monkeypatch.setattr(paper, 'order_session', lambda *_: True)
    monkeypatch.setattr(paper, 'fresh_quote', lambda *args: {'bidp': 122800, 'askp': 122900})
    monkeypatch.setattr(paper, 'etf7_protective_deadline', lambda *args: int(now.timestamp() * 1000 + 1000))
    monkeypatch.setattr(paper, 'buy_paused', lambda _: False)
    account, day = '50001000002', '20261201'
    path = tmp_path / 'orders.sqlite3'

    def original(db, intent, number):
        db.execute('INSERT INTO intents VALUES (?,?,?,?,?,?,?,?,?)',
                   (intent, day, '005930', 'BUY', 3, 123000, 'terminal', number, 0))
        db.execute('INSERT INTO fills VALUES (?,?,?,?,?,?)',
                   (intent, '005930', 'BUY', 2, 123000, now.isoformat()))
        register(db, intent, 2, 122900)

    class Reader:
        def call_tool(self, *_):
            return {'status': 'ok', 'data': {}}

    class Broker:
        sends = []

        def call_tool(self, _tool, args, *, order_intent_id, pre_reserve_check, pre_send_check, **kwargs):
            assert pre_reserve_check() and pre_send_check()
            self.sends.append(args['input']['orr_qty'])
            return {'status': 'ok', 'data': {'rsp_cd': '00048', 'rsp_msg': '매수 완료',
                                            'Output_0': {'mkt_orr_no': 789}}}

    broker = Broker()
    db = paper.connect_journal(path, paper.account_hash(account))
    original(db, 'a' * 32, 41)
    assert paper.replace_paper_order(db, Reader(), broker, account, tmp_path, day, {'005930': 2}, 1, 10) == 'revision_blocked'
    assert broker.sends == []
    assert revision_history(tmp_path, 'paper', account, day)[0][3] == 'no_order'
    original(db, 'b' * 32, 42)
    db.close()
    db = paper.connect_journal(path, paper.account_hash(account))
    assert paper.replace_paper_order(db, Reader(), broker, account, tmp_path, day, {'005930': 4}, 1_000_000, 10) == 'buy'
    assert broker.sends == [1]
    assert db.execute('SELECT o.order_number, c.order_number FROM order_revisions r '
                      'JOIN intents o ON r.original=o.id JOIN intents c ON r.child=c.id').fetchall() == [(42, 789)]
    assert revision_history(tmp_path, 'paper', account, day)[0] == ('005930', 42, 789, 'attempted', 2, 122900)
    assert revision_history(tmp_path, 'paper', '12345678901', day) is None
    db.close()
    db = paper.connect_journal(path, paper.account_hash(account))
    assert paper.replace_paper_order(db, Reader(), broker, account, tmp_path, day, {'005930': 4}, 1_000_000, 10) is None
    assert broker.sends == [1]
    db.close()


def test_revision_link_is_committed_with_original_child_before_transport(tmp_path):
    db = paper.connect_journal(tmp_path / 'orders.sqlite3', paper.account_hash('50001000002'))
    db.execute('CREATE TABLE revisions(original TEXT PRIMARY KEY, child TEXT)')
    db.execute("INSERT INTO revisions VALUES ('original', NULL)")
    db.commit()

    class Broker:
        def call_tool(self, *args, order_intent_id, **kwargs):
            with paper.sqlite3.connect(tmp_path / 'orders.sqlite3') as check:
                assert check.execute('SELECT child FROM revisions').fetchone() == (order_intent_id,)
                assert check.execute('SELECT status FROM intents WHERE id=?', (order_intent_id,)).fetchone() == ('uncertain',)
            raise RuntimeError('response lost')

    def link(db, original, child):
        db.execute('UPDATE revisions SET child=? WHERE original=?', (child, original))

    with patch.object(paper, 'order_session', return_value=True), \
         patch('order_revision.link', side_effect=link):
        with pytest.raises(RuntimeError, match='response lost'):
            paper.submit(db, Broker(), '50001000002', '20261201', '005930', 'BUY', 1, 122900,
                         allowed={'005930'}, revision_of='original')
    assert db.execute('SELECT child FROM revisions').fetchone()[0]
    db.close()


def test_paper_runner_registers_change_before_cancelling_then_keeps_partial_fill(tmp_path):
    from manual_order_cancel import queue
    from order_revision import select
    from test_manual_order_cancel_paper import Broker, history, setup_order

    now, db, original = setup_order(tmp_path)
    broker = Broker()
    account = '50001000002'
    intent, day, symbol, number = original[0], original[1], original[2], original[7]
    queue(tmp_path, 'paper', account, day, symbol, number, intent, quantity=2, price=122900)
    with patch.object(paper, 'ENTRY_CUTOFF', '23:59'), patch.object(
            paper, 'paper_pages', side_effect=[history(1, 2, 0), history(2, 0, 1)]):
        assert paper.cycle(db, None, broker, account, tmp_path, True, now, etf7=True) == 'pending'
        assert select(db, 'paper', day) is None
        assert paper.cycle(db, None, broker, account, tmp_path, True, now, etf7=True) == 'reconciled'
    assert [item[1]['operationId'] for item in broker.calls] == ['krstockOrderCancel']
    db.close()
    db = paper.connect_journal(tmp_path / 'orders.sqlite3', paper.account_hash(account))
    assert select(db, 'paper', day).quantity == 1
    assert db.execute('SELECT quantity FROM fills WHERE order_id=?', (intent,)).fetchone() == (2,)
    db.close()


def test_paper_does_not_accelerate_cancel_if_window_expires_during_history_read(tmp_path):
    from test_manual_order_cancel_paper import Broker, history, setup_order

    _, db, original = setup_order(tmp_path)
    broker = Broker()
    with patch.object(paper, 'paper_pages', return_value=history(1, 2, 0)):
        assert not paper.reconcile(db, broker, '50001000002', original, accelerate_cancel=lambda: False)
    assert broker.calls == []
    db.close()
