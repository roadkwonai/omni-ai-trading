from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
import sys
import time

import pytest
from manual_order_cancel import queue
import nh_paper_isolated as paper


def setup_order(tmp_path, *, age=0):
    now = datetime.now(paper.KST)
    db = paper.connect_journal(tmp_path / 'orders.sqlite3', paper.account_hash('50001000002'))
    order = ('e' * 32, now.strftime('%Y%m%d'), '005930', 'BUY', 3, 122900, 'acknowledged', 789, time.time() - age)
    db.execute('INSERT INTO intents VALUES (?,?,?,?,?,?,?,?,?)', order)
    db.commit()
    return now, db, order


def history(filled, remaining, cancelled):
    return {'Output_0': [{
        'itg_orr_no': 789, 'iem_cd': '005930', 'sby_dit_cd_nm': '현금매수',
        'orr_qty': 3, 'tot_cns_qty': filled, 'ny_cns_qty': remaining, 'can_qty': cancelled,
        'cns_avg_uit_pr': 122800,
    }]}


class Broker:
    def __init__(self, response=None):
        self.calls = []
        self.response = response or {'status': 'ok', 'data': {'rsp_cd': '00192', 'rsp_msg': '취소 완료'}}

    def call_tool(self, tool, params, *, order_intent_id):
        self.calls.append((tool, params, order_intent_id))
        return self.response


def cycle(db, tmp_path, now, broker, requested, execute=True):
    with patch.object(paper, 'paper_pages', return_value=history(1, 2, 0)):
        if requested is None:
            return paper.cycle(db, None, broker, '50001000002', tmp_path, execute, now)
        with patch.dict(sys.modules, {'manual_order_cancel': SimpleNamespace(read_request=lambda *args: 'cancel' if requested(*args) else None)}):
            return paper.cycle(db, None, broker, '50001000002', tmp_path, execute, now)


def test_requested_partial_order_is_cancelled_once_and_reconciled(tmp_path):
    now, db, order = setup_order(tmp_path)
    broker = Broker()
    queue(tmp_path, 'paper', '50001000002', order[1], order[2], order[7], order[0])
    assert cycle(db, tmp_path, now, broker, None) == 'pending'
    assert len(broker.calls) == 1
    assert broker.calls[0][1]['input']['all_pat_dit_cd'] == '1'
    assert broker.calls[0][1]['input']['org_mkt_orr_no'] == 789
    assert cycle(db, tmp_path, now, broker, None) == 'pending'
    assert len(broker.calls) == 1
    with patch.object(paper, 'paper_pages', return_value=history(1, 0, 2)):
        assert paper.reconcile(db, broker, '50001000002', order)
    assert db.execute('SELECT quantity, price FROM fills').fetchall() == [(1, 122800)]
    assert db.execute('SELECT status FROM intents').fetchone() == ('terminal',)
    db.close()


def test_missing_or_old_marker_and_disabled_execution_cannot_cancel_early(tmp_path):
    now, db, _ = setup_order(tmp_path)
    broker = Broker()
    requested = Mock(return_value=False)
    assert cycle(db, tmp_path, now, broker, requested) == 'pending'
    assert cycle(db, tmp_path, now, broker, Mock(return_value=True), execute=False) == 'pending'
    previous = now + timedelta(days=1)
    assert cycle(db, tmp_path, previous, broker, Mock(return_value=True)) == 'pending'
    assert broker.calls == []
    db.close()


def test_uncertain_cancel_is_never_resent(tmp_path):
    now, db, _ = setup_order(tmp_path)
    broker = Broker({'status': 'error'})
    with pytest.raises(ValueError, match='cancel outcome uncertain'):
        cycle(db, tmp_path, now, broker, Mock(return_value=True))
    assert cycle(db, tmp_path, now, broker, Mock(return_value=True)) == 'pending'
    assert len(broker.calls) == 1
    db.close()
