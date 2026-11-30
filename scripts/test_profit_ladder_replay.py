import json
import sqlite3

from profit_ladder_replay import load_observations


def test_quotes_are_chronological_readonly_and_keep_missing_ask(tmp_path):
    dbfile = tmp_path / 'ledger.sqlite3'
    with sqlite3.connect(dbfile) as db:
        db.execute('CREATE TABLE events_v2 (time TEXT, event TEXT, data TEXT)')
        for stamp, bid in [('2026-11-27T09:02:00+09:00', 102), ('2026-11-27T09:01:00+09:00', 100)]:
            db.execute('INSERT INTO events_v2 VALUES (?,?,?)',
                       (stamp, 'holding_quote', json.dumps({'symbol': '005930', 'bid': bid, 'avg': 100, 'qty': 4})))
        db.execute('INSERT INTO events_v2 VALUES (?,?,?)', ('2026-11-27T09:03:00+09:00', 'holding_quote', '{bad'))
    rows = load_observations(dbfile, '2026-11-27', '2026-11-28')
    assert [row['bid'] for row in rows] == [100, 102]
    assert rows[0]['ask'] is None
    assert not (tmp_path / 'ledger.sqlite3-wal').exists()


def test_quotes_with_invalid_time_or_prices_are_rejected(tmp_path):
    dbfile = tmp_path / 'ledger.sqlite3'
    with sqlite3.connect(dbfile) as db:
        db.execute('CREATE TABLE events_v2 (time TEXT, event TEXT, data TEXT)')
        for stamp, bid in [('2026-11-27T09:01:00', 100), ('2026-11-27T09:02:00+09:00', 0),
                           ('2026-11-27T09:03:00+09:00', True)]:
            db.execute('INSERT INTO events_v2 VALUES (?,?,?)',
                       (stamp, 'holding_quote', json.dumps({'symbol': '005930', 'bid': bid, 'avg': 100, 'qty': 4})))
    assert load_observations(dbfile, '2026-11-27', '2026-11-28') == []


def test_recorded_comparison_stops_when_position_changes_and_does_not_infer_rebuy(monkeypatch):
    import sys
    from types import SimpleNamespace
    from profit_ladder_replay import compare

    observed = []

    class Position:
        @classmethod
        def open(cls, price, quantity, cost_bps=0):
            return SimpleNamespace(quantity=quantity, realized=0, average=price)

    class Policy:
        @classmethod
        def for_profile(cls, profile, stage):
            return (profile, stage)

    class Tick:
        def __init__(self, bid, ask, reload_ready):
            self.bid, self.reload_ready = bid, reload_ready

    def decide(position, policy, tick):
        observed.append((policy, tick.bid, tick.reload_ready))
        return None

    monkeypatch.setitem(sys.modules, 'profit_ladder', SimpleNamespace(
        Policy=Policy, Position=Position, Tick=Tick, decide=decide, apply_fill=lambda *args: None))
    base = {'symbol': '005930', 'avg': 100, 'qty': 4, 'ask': 101}
    rows = [{**base, 'time': f'2026-11-27T09:0{n}:00+09:00', 'bid': 100 + n, 'qty': qty}
            for n, qty in [(1, 4), (2, 4), (3, 2)]]
    results = compare(rows)
    assert len(results) == 4
    assert all(row['quotes'] == 2 and row['until'] == rows[1]['time'] for row in results)
    assert len(observed) == 8 and not any(reload for _, _, reload in observed)


def test_real_ladder_replay_records_cap_and_stops_after_full_sale():
    from profit_ladder_replay import compare

    prices = [100, 102, 107, 110]
    rows = [{'symbol': '005930', 'avg': 100, 'qty': 8, 'ask': bid + 0.1, 'bid': bid,
             'time': f'2026-11-27T09:0{i}:00+09:00'} for i, bid in enumerate(prices)]
    by_stage = {row['stage']: row for row in compare(rows)}
    assert [(item['reason'], item['quantity']) for item in by_stage['cap']['actions']] == [('first', 4), ('cap', 4)]
    assert by_stage['cap']['remaining'] == 0
    assert by_stage['cap']['actions'][-1]['time'] == rows[2]['time']
    assert len(by_stage['current']['actions']) == 1


def test_comparison_can_check_immediate_sale_against_timed_deferral():
    from datetime import datetime
    from profit_ladder import StrengthEvidence
    from profit_ladder_replay import compare

    rows = []
    for minute, bid in ((0, 100), (1, 102), (2, 104), (3, 106)):
        stamp = f'2026-11-27T09:0{minute}:00+09:00'
        evidence = StrengthEvidence(datetime.fromisoformat(stamp).timestamp(), True, True, True, True, 1.3)
        rows.append({'symbol': '005930', 'avg': 100, 'qty': 100, 'time': stamp, 'bid': bid, 'ask': None,
                     'strength': evidence})
    by_stage = {row['stage']: row for row in compare(rows, compare_defer=True)}
    assert [a['reason'] for a in by_stage['split']['actions']] == ['first', 'second', 'cap']
    assert [a['reason'] for a in by_stage['defer']['actions']] == ['first', 'cap']
    assert by_stage['defer']['second_deferral']['reason'] == 'cap'
    assert by_stage['defer']['estimated_total'] > by_stage['split']['estimated_total']


def test_threshold_coverage_joins_exact_cycles_and_does_not_infer_strength(tmp_path):
    from profit_ladder_replay import threshold_coverage

    path = tmp_path / 'ledger.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE events_v2 (time TEXT, event TEXT, data TEXT)')
        for cycle, stamp in [('a', '09:01:30'), ('b', '09:03:01')]:
            db.execute('INSERT INTO events_v2 VALUES (?,?,?)',
                       (f'2026-11-30T{stamp}+09:00', 'jev_holding_decision',
                        json.dumps({'symbol': '437730', 'cycle_id': cycle, 'choice': 'HOLD', 'input_digest': 'recorded'})))
        db.execute('INSERT INTO events_v2 VALUES (?,?,?)', (
            '2026-11-30T09:01:31+09:00', 'profit_ladder_evidence',
            json.dumps({'symbol': '437730', 'cycle_id': 'a', 'threshold_pct': 4,
                        'status': 'unavailable', 'reason': 'sector_mapping_stale', 'observed_at': '2026-11-30T09:01:31+09:00'})))
    base = {'symbol': '437730', 'avg': 100, 'qty': 10}
    rows = [{**base, 'time': '2026-11-30T09:01:00+09:00', 'bid': 104, 'cycle_id': 'a'},
            {**base, 'time': '2026-11-30T09:02:00+09:00', 'bid': 106, 'cycle_id': 'b'}]
    result = threshold_coverage(path, '2026-11-30', '2026-12-01', rows)
    assert [item['threshold_pct'] for item in result] == [4, 6]
    assert result[0]['holding_decision']['choice'] == 'HOLD'
    assert 'holding_decision' not in result[1]
    assert result[0]['strength_status'] == 'unavailable'
    assert result[0]['strength_reason'] == 'sector_mapping_stale'
    assert result[1]['strength_status'] == 'missing_synchronized_evidence'


def test_threshold_audit_does_not_attach_late_evidence_with_matching_cycle(tmp_path):
    from profit_ladder_replay import threshold_coverage

    path = tmp_path / 'ledger.sqlite3'
    stamp = '2026-11-30T09:02:01+09:00'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE events_v2 (time TEXT, event TEXT, data TEXT)')
        db.execute('INSERT INTO events_v2 VALUES (?,?,?)', (
            stamp, 'profit_ladder_evidence',
            json.dumps({'symbol': '437730', 'cycle_id': 'a', 'threshold_pct': 4,
                        'status': 'confirmed', 'observed_at': stamp})))
    quotes = [{'symbol': '437730', 'avg': 100, 'qty': 10,
               'time': '2026-11-30T09:01:00+09:00', 'bid': 104, 'cycle_id': 'a'}]
    result = threshold_coverage(path, '2026-11-30', '2026-12-01', quotes)[0]
    assert result['strength_status'] == 'missing_synchronized_evidence'
