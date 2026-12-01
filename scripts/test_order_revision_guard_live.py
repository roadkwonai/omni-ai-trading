import pytest
from src.tools.nhplug_live_guard import LiveOrderGuard, LiveOrderBlocked
from test_nh_live_broker import A, NOW, FIELDS, FakeReader
from nh_live_broker import collect_snapshots


def test_revision_links_once_and_checks_remaining_and_price(tmp_path, monkeypatch):
    monkeypatch.setattr('src.tools.nhplug_live_guard.halt_flag_set', lambda *_: False)
    guard = LiveOrderGuard(A, tmp_path)
    snapshots = collect_snapshots(FakeReader(), A, NOW, sleep=lambda _: None)
    original = guard.reserve('krstockOrderCashBuy', FIELDS, now=NOW, **snapshots)
    with guard._db() as db:
        db.execute("UPDATE live_intents SET state='terminal',order_number=42,filled=0 WHERE fingerprint=?", (original,))
        db.execute('CREATE TABLE order_revisions(original TEXT PRIMARY KEY, quantity INTEGER NOT NULL, price INTEGER NOT NULL, state TEXT NOT NULL, child TEXT UNIQUE)')
        db.execute('INSERT INTO order_revisions VALUES (?,?,?,?,NULL)', (original, 1, 1400, 'attempted'))
    with pytest.raises(LiveOrderBlocked):
        guard.reserve('krstockOrderCashBuy', {**FIELDS, 'orr_pr': 1399}, now=NOW, revision_of=original, **snapshots)
    with pytest.raises(LiveOrderBlocked, match='single order limit'):
        guard.reserve('krstockOrderCashBuy', FIELDS, now=NOW, revision_of=original, order_max=1000, **snapshots)
    child = guard.reserve('krstockOrderCashBuy', FIELDS, now=NOW, revision_of=original, **snapshots)
    with guard._db() as db:
        assert db.execute('SELECT child FROM order_revisions').fetchone()[0] == child
    with pytest.raises(LiveOrderBlocked):
        guard.reserve('krstockOrderCashBuy', FIELDS, now=NOW, revision_of=original, **snapshots)


@pytest.mark.parametrize('response_lost', [False, True])
def test_live_replacement_acknowledgment_and_reconciliation_survive_restarts(tmp_path, monkeypatch, response_lost):
    from order_revision import claim, register, report
    from nh_live_follow import revision_step
    import nh_guarded_live

    monkeypatch.setattr('src.tools.nhplug_live_guard.halt_flag_set', lambda *_: False)
    monkeypatch.setattr(nh_guarded_live, 'halt_flag_set', lambda *_: False)
    monkeypatch.setattr(nh_guarded_live, 'datetime', type('Clock', (), {'now': staticmethod(lambda _: NOW)}))
    monkeypatch.setattr('nh_live_follow.datetime', type('Clock', (), {'now': staticmethod(lambda _: NOW)}))
    monkeypatch.setattr('accounts.order_allowed', lambda *_args, **_kwargs: True)
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path))
    guard = LiveOrderGuard(A, tmp_path / 'nhplug')
    snapshots = collect_snapshots(FakeReader(), A, NOW, sleep=lambda _: None)
    original = guard.reserve('krstockOrderCashBuy', {**FIELDS, 'orr_qty': 3}, now=NOW, **snapshots)
    guard.acknowledge(original, {'rsp_cd': '00048', 'rsp_msg': '매수 완료', 'Output_0': {'mkt_orr_no': 42}})
    with guard._db() as db:
        register(db, original, 2, 1400)
    parent_closed = {'itg_orr_no': 42, 'iem_cd': '114800', 'sby_dit_cd_nm': '현금매수',
                     'orr_qty': 3, 'tot_cns_qty': 2, 'ny_cns_qty': 0, 'can_qty': 1}
    confirmed = {**snapshots['history'], 'rsp_cd': '00166', 'rsp_msg': '조회가 완료되었습니다.',
                 'Output_0': [parent_closed]}
    assert guard.reconcile(original, confirmed) == {'filled': 2, 'cancelled': 1}
    snapshots['history'] = confirmed
    monkeypatch.setattr(nh_guarded_live, 'collect_snapshots', lambda *_args, **_kwargs: snapshots)
    sent = []

    def transport(_creds, operation, fields, *, pre_send_check):
        assert pre_send_check()
        sent.append((operation, fields['orr_qty'], fields['orr_pr']))
        if response_lost:
            raise LiveOrderBlocked('broker write outcome unknown; reconcile without retry')
        return {'rsp_cd': '00048', 'rsp_msg': '매수 완료', 'Output_0': {'mkt_orr_no': 43}}

    monkeypatch.setattr(nh_guarded_live, '_transport', transport)
    restarted = LiveOrderGuard(A, guard.root)
    result = revision_step(None, restarted, {}, A, {'connected_at': 'fixture'}, 'live-1', NOW, execute_orders=True)
    assert sent == [('krstockOrderCashBuy', 1, 1400)]
    final = LiveOrderGuard(A, guard.root)
    if response_lost:
        assert result['execution'] == 'BLOCKED'
        with final._db() as db:
            child = db.execute('SELECT child FROM order_revisions WHERE original=?', (original,)).fetchone()[0]
            assert db.execute('SELECT state,order_number FROM live_intents WHERE fingerprint=?',
                              (child,)).fetchone() == ('uncertain', None)
            assert report(db, 'live', NOW.strftime('%Y%m%d'), final.scope) == [('114800', 42, None, 'attempted', 2, 1400)]
        with pytest.raises(LiveOrderBlocked, match='intent identity unavailable'):
            final.reconcile(child, confirmed)
        assert revision_step(None, final, {}, A, {'connected_at': 'fixture'}, 'live-1', NOW, execute_orders=True) is None
        assert len(sent) == 1
        return
    child_closed = {**parent_closed, 'itg_orr_no': 43, 'orr_qty': 1, 'tot_cns_qty': 1, 'can_qty': 0}
    assert final.reconcile(result['intent'], {**confirmed, 'Output_0': [parent_closed, child_closed]}) == {
        'filled': 1, 'cancelled': 0,
    }
    with final._db() as db:
        assert report(db, 'live', NOW.strftime('%Y%m%d'), final.scope) == [('114800', 42, 43, 'attempted', 2, 1400)]
        assert not claim(db, original)
    assert revision_step(None, final, {}, A, {'connected_at': 'fixture'}, 'live-1', NOW, execute_orders=True) is None
    assert len(sent) == 1


def test_cancel_proven_unsent_can_retry_but_uncertain_cannot(tmp_path, monkeypatch):
    monkeypatch.setattr('src.tools.nhplug_live_guard.halt_flag_set', lambda *_: False)
    snapshots = collect_snapshots(FakeReader(), A, NOW, sleep=lambda _: None)
    guard = LiveOrderGuard(A, tmp_path)
    buy = guard.reserve('krstockOrderCashBuy', FIELDS, now=NOW, **snapshots)
    guard.acknowledge(buy, {'rsp_cd': '00048', 'rsp_msg': '매수 완료', 'Output_0': {'mkt_orr_no': 42}})
    snapshots['history'] = {**snapshots['history'], 'rsp_cd': '00166', 'rsp_msg': '조회가 완료되었습니다.',
        'Output_0': [{'itg_orr_no': 42, 'iem_cd': '114800', 'orr_qty': 1, 'tot_cns_qty': 0,
                      'ny_cns_qty': 1, 'can_qty': 0, 'sby_dit_cd_nm': '현금매수'}]}
    fields = {'act_no': A, 'iem_cd': '114800', 'org_mkt_orr_no': 42, 'all_pat_dit_cd': '1'}
    first = guard.reserve('krstockOrderCancel', fields, now=NOW, **snapshots)
    guard.abort_before_send(first)
    retry = guard.reserve('krstockOrderCancel', fields, now=NOW, **snapshots)
    assert retry != first
    guard.mark_send_attempted(retry)
    with pytest.raises(LiveOrderBlocked):
        guard.abort_before_send(retry)
    with pytest.raises(LiveOrderBlocked):
        guard.reserve('krstockOrderCancel', fields, now=NOW, **snapshots)
