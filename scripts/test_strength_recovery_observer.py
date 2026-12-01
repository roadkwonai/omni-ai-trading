import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from strength_recovery_observer import observe

KST = ZoneInfo('Asia/Seoul')


def test_recovery_reads_exact_first_ask_from_same_symbol_and_cycle_without_an_order(tmp_path, monkeypatch):
    import nh_paper_isolated as runner

    start = datetime(2026, 12, 1, 12, 0, tzinfo=KST)
    now = start

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(runner, 'datetime', Clock)
    code, other = '272210', '005930'
    cycles = [f'{i:032x}' for i in range(4)]
    for i, why in enumerate(('trend_not_rising', 'volume_not_rising', 'eligible', 'eligible')):
        now = start + timedelta(minutes=i, seconds=5)
        runner.journal_event(tmp_path, 'strength_priority_review', symbol=code, cycle_id=cycles[i],
                             bar_end=(now.replace(second=0) - timedelta(minutes=1)).isoformat(),
                             why=why, price=10000 + i * 10)
    gate_time = now
    now += timedelta(seconds=2)
    raw = {'askp1': 10030, 'askp_rsqn1': 41, 'hoga_bsop_hour': '12:03:06'}
    runner.journal_event(tmp_path, 'v2_execution_gate', symbol=other, cycle_id=cycles[3],
                         permitted=False, reason='order_guard_refused',
                         entry_timing=runner.entry_timing_context({**raw, 'askp_rsqn1': 99}, 10030, [], gate_time))
    runner.journal_event(tmp_path, 'v2_execution_gate', symbol=code, cycle_id=cycles[2],
                         permitted=False, reason='order_guard_refused',
                         entry_timing=runner.entry_timing_context({**raw, 'askp_rsqn1': 98}, 10030, [], gate_time))
    runner.journal_event(tmp_path, 'v2_execution_gate', symbol=code, cycle_id=cycles[3],
                         permitted=False, reason='order_guard_refused',
                         entry_timing=runner.entry_timing_context(raw, 10030, [], gate_time))
    report = observe(tmp_path, start, now + timedelta(seconds=1))
    first, recovered = report['observations'][-2:]
    assert first['shadow']['status'] == 'wait'
    assert first['recovery_quote'] is None
    assert recovered['shadow']['status'] == 'permit'
    assert recovered['recovery_quote'] == {'ask': 10030, 'ask_qty': 41, 'quote_time': '2026-12-01T12:03:06+09:00'}
    assert recovered['actual']['reason'] == 'order_guard_refused'
    assert report['orders_placed'] is False
    assert 'ask_qty' not in runner.entry_timing_context(raw, 10040, [], gate_time)


def test_live_observation_uses_only_earlier_evidence_and_same_cycle_gate(tmp_path):
    path = tmp_path / 'trading-ledger.sqlite3'
    events = [
        ('12:00:05', 'strength_priority_review', {'symbol': '039490', 'cycle_id': 'a', 'bar_end': '2026-11-30T11:59:00+09:00', 'why': 'volume_not_rising', 'price': 100}),
        ('12:01:05', 'strength_priority_review', {'symbol': '039490', 'cycle_id': 'b', 'bar_end': '2026-11-30T12:00:00+09:00', 'why': 'trend_not_rising', 'price': 100}),
        ('12:02:05', 'strength_priority_review', {'symbol': '039490', 'cycle_id': 'c', 'bar_end': '2026-11-30T12:01:00+09:00', 'why': 'eligible', 'price': 101}),
        ('12:02:07', 'v2_entry_gate', {'cycle_id': 'c', 'choice': 'WAIT', 'reason': 'jev_low_confidence'}),
        ('12:03:05', 'strength_priority_review', {'symbol': '039490', 'cycle_id': 'd', 'bar_end': '2026-11-30T12:02:00+09:00', 'why': 'eligible', 'price': 102}),
        ('12:03:07', 'watchlist_strength', {'cycle_id': 'd', 'symbol': '039490'}),
        ('12:03:08', 'v2_entry_gate', {'cycle_id': 'd', 'source': 'watchlist_strength', 'choice': '039490', 'reason': 'entry_conditions_met', 'permitted': True}),
        ('12:03:09', 'submitted', {'cycle_id': 'd', 'symbol': '039490', 'source': 'watchlist_strength'}),
        ('12:04:05', 'strength_priority_review', {'symbol': '005930', 'cycle_id': 'e', 'bar_end': '2026-11-30T12:03:00+09:00', 'why': 'eligible', 'price': 500}),
        ('12:04:05', 'strength_priority_review', {'symbol': '039490', 'cycle_id': 'e', 'bar_end': '2026-11-30T12:03:00+09:00', 'why': 'held', 'price': 101}),
    ]
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        for stamp, event, data in events:
            db.execute('INSERT INTO events_v2 VALUES(?,?,?)', (f'2026-11-30T{stamp}+09:00', event, json.dumps(data)))
    start = datetime(2026, 11, 30, 12, 2, tzinfo=KST)
    end = datetime(2026, 11, 30, 12, 3, 6, tzinfo=KST)
    report = observe(tmp_path, start, end)
    assert [r['shadow']['status'] for r in report['observations']] == ['wait', 'permit']
    assert report['observations'][0]['actual']['reason'] == 'jev_low_confidence'
    assert report['observations'][1]['actual']['status'] == 'unavailable'
    assert report['observations'][1]['symbol'] == '039490'
    assert report['orders_placed'] is False
    assert len(report['observations']) == 2
    later = observe(tmp_path, start, datetime(2026, 11, 30, 12, 4, 6, tzinfo=KST))
    assert later['observations'][1]['actual']['reason'] == 'entry_conditions_met'
    assert later['observations'][2]['shadow']['status'] == 'not_applicable'
    assert later['observations'][3]['shadow'] == {'status': 'not_applicable', 'reason': 'already_held', 'observations': []}


def test_naive_or_reversed_ranges_and_missing_db_fail_closed(tmp_path):
    aware = datetime(2026, 11, 30, 12, tzinfo=KST)
    with pytest.raises(ValueError):
        observe(tmp_path, aware.replace(tzinfo=None), aware)
    with pytest.raises(ValueError):
        observe(tmp_path, aware, aware)
    with pytest.raises(sqlite3.Error):
        observe(tmp_path, aware, aware.replace(hour=13))
