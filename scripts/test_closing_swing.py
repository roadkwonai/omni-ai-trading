from datetime import date, datetime
import sqlite3

import pytest

import closing_swing as C


def at(clock):
    return datetime.fromisoformat(f'2026-11-30T{clock}+09:00')


def quote(clock='15:09:55', **changes):
    return {'symbol': '005930', 'session': 'KRX_CONTINUOUS', 'traded_at': at(clock).isoformat(),
            'received_at': at('15:10:00').isoformat(), 'source': 'NH', 'bid': 199, 'ask': 200,
            'bid_size': 5, 'ask_size': 3, **changes}


def test_quote_requires_session_both_timestamps_and_actual_size():
    assert C.valid_quote(quote(), '005930', 'KRX_CONTINUOUS', at('15:10:00'))
    for invalid in (quote('15:09:44'), quote('15:10:01'), quote(session='NXT_AFTER'), quote(ask=198),
                    quote(received_at=at('15:10:01').isoformat()), quote(source='')):
        assert not C.valid_quote(invalid, '005930', 'KRX_CONTINUOUS', at('15:10:00'))


def test_current_nh_price_cannot_replace_confirmed_close():
    quote_data = {'symbol': '005930', 'session': 'KRX_CLOSE', 'day': '2026-11-30', 'source': 'NH',
                  'kind': 'quote', 'price': 190200, 'received_at': at('19:29:00').isoformat()}
    official = {**quote_data, 'kind': 'official_close', 'source': 'KRX', 'price': 191700}
    assert C.reference_close(quote_data, '005930', at('19:30:00')) is None
    assert C.reference_close(official, '005930', at('19:30:00')) == 191700
    assert C.reference_close(official, '005930', at('15:10:00')) is None


def test_candidate_states_and_rank_are_deterministic():
    assert C.evaluate({'flow': True}, ('flow', 'price')) == 'unknown'
    assert C.evaluate({'flow': False}, ('flow', 'price')) == 'blocked'
    row = {'relative': 1, 'value_ratio': 2, 'spread': 0.1, 'status': 'ready'}
    assert C.pick([{**row, 'symbol': '069500'}, {**row, 'symbol': '005930'}]) == '005930'


def test_outcome_prices_depth_and_costs():
    assert C.outcome(200, None, 1, 3, 1) == ('unknown', None)
    assert C.outcome(200, quote(bid_size=0), 1, 3, 1) == ('unfilled', None)
    assert C.outcome(200, quote(bid_size=1), 2, 3, 1) == ('partial', None)
    assert C.outcome(200, quote(bid=210, ask=211), 2, 3, 1) == ('simulated', 16)


def test_concurrent_or_repeated_replay_keeps_evidence_and_rolls_back_conflicts(tmp_path):
    db = tmp_path / 'market-research.sqlite3'
    row = {'slot': '15:10', 'route': 'krx_entry', 'symbol': '005930', 'status': 'ready', 'selected': True,
           'observed_at': at('15:10:00').isoformat(), 'evidence': {'price': 200}}
    C.save(db, '2026-11-30', 'replay', [row])
    C.save(db, '2026-11-30', 'replay', [row])
    with pytest.raises(sqlite3.IntegrityError):
        C.save(db, '2026-11-30', 'replay', [{**row, 'symbol': '069500'}])
    with pytest.raises(ValueError):
        C.save(db, '2026-11-30', 'replay', [{**row, 'evidence': {'price': 201}}])
    assert len(C.read_report(db, '2026-11-30')[0]) == 1
    assert C.read_report(db, '2026-11-30')[0][0]['evidence'] == {'price': 200}


def test_replay_excludes_later_snapshot_and_pairs_nxt_price_by_decision_day(tmp_path):
    from closing_swing_replay import replay
    research = tmp_path / 'paper'
    nxt = tmp_path / 'nxt'
    research.mkdir()
    nxt.mkdir()
    payload = {'indices': {'KOSPI': {'regime': {'label': '횡보장'}, 'flow': '강세'}}}
    with sqlite3.connect(research / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE snapshots(id INTEGER PRIMARY KEY, kind, time, payload)')
        db.execute('INSERT INTO snapshots(kind,time,payload) VALUES (?,?,?)',
                   ('market_context', at('14:44:00').isoformat(), C.encode(payload)))
        db.execute('INSERT INTO snapshots(kind,time,payload) VALUES (?,?,?)',
                   ('market_context', at('15:30:00').isoformat(), C.encode({'indices': {'KOSPI': {'flow': '약세'}}})))
    with sqlite3.connect(nxt / 'nxt.sqlite3') as db:
        db.execute('CREATE TABLE events(id INTEGER PRIMARY KEY, day TEXT, time TEXT, event TEXT, symbol TEXT, data TEXT)')
        db.execute("INSERT INTO events(day,time,event,symbol,data) VALUES (?,?,?,?,?)",
                   ('20261130', at('19:30:10').isoformat(), 'nxt_decision', '005930',
                    C.encode({'features': {'krx_close': 190200}, 'decision_price': 190200, 'reasons': []})))
        db.execute("INSERT INTO events(day,time,event,symbol,data) VALUES (?,?,?,?,?)",
                   ('20261201', '2026-12-01T08:05:09+09:00', 'nxt_outcome', '005930',
                    C.encode({'decision_day': '20261130', 'at': '08:05', 'price': 194500, 'market': 'NXT'})))
        db.execute("INSERT INTO events(day,time,event,symbol,data) VALUES (?,?,?,?,?)",
                   ('20261201', '2026-12-01T09:05:09+09:00', 'nxt_outcome', '005930',
                    C.encode({'decision_day': '20261130', 'at': '09:05', 'price': 195000, 'market': 'NXT'})))
    rows, outcomes = replay(research, nxt, '2026-11-30')
    sample = next(r for r in rows if r['slot'] == '14:45' and r['symbol'] == '005930')
    assert sample['evidence']['market']['flow'] == '강세'
    assert sample['status'] == 'unknown'
    assert not any(r.get('selected') for r in rows)
    assert len(outcomes) == 1 and outcomes[0]['status'] == 'reference_only'
    assert outcomes[0]['net_krw'] is None


def test_validated_observation_keeps_first_pick_and_rejects_future_or_missing_evidence():
    from closing_swing_replay import validated_candidates
    def evidence(symbol, relative, **changes):
        return {'symbol': symbol, 'source': 'archive', 'available_at': at('15:10:00').isoformat(),
                'checks': {key: True for key in ('market', 'vwap', 'flow', 'volume', 'value', 'news', 'asset')},
                'relative': relative, 'value_ratio': 2, 'quote': quote(symbol=symbol), **changes}

    candidates = [evidence('005930', 1), evidence('000660', 2)]
    rows = validated_candidates(candidates, at('15:10:00'), '005930')
    assert [r['symbol'] for r in rows if r['selected']] == ['005930']
    assert not validated_candidates([evidence('005930', 1, available_at=at('15:10:01').isoformat())],
                                    at('15:10:00'), '005930')


def test_non_watchlist_carry_preserves_actual_exit(tmp_path):
    from closing_swing_replay import replay
    C.save(tmp_path / 'market-research.sqlite3', '2026-11-30', 'replay', [])
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        db.execute('INSERT INTO events_v2 VALUES (?,?,?)', (at('15:02:00').isoformat(), 'overnight_hold',
                   C.encode({'symbol': '011070', 'cycle_id': 'carry', 'permitted': False, 'reason': 'regime_not_rising'})))
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript('CREATE TABLE fills(order_id TEXT PRIMARY KEY,symbol,time,side,quantity,price);'
                         'CREATE TABLE decision_order_links(order_id TEXT PRIMARY KEY,cycle_id TEXT);')
        db.execute('INSERT INTO fills VALUES (?,?,?,?,?,?)', ('close', '011070', at('15:03:00').isoformat(), 'SELL', 1, 317500))
        db.execute('INSERT INTO decision_order_links VALUES (?,?)', ('close', 'carry'))
    rows, _ = replay(tmp_path, tmp_path, '2026-11-30')
    carried = next(r for r in rows if r['route'] == 'carry')
    assert carried['symbol'] == '011070'
    assert carried['evidence']['actual_exits'][0]['price'] == 317500


def test_simulated_exit_requires_observed_bid_and_protects_against_wrong_market():
    from closing_swing_replay import compare_exit
    probe = {'slot': '15:10', 'route': 'krx_entry', 'symbol': '005930', 'observed_at': at('15:10:00').isoformat()}
    next_at = datetime.fromisoformat('2026-12-01T09:05:00+09:00')
    exit_quote = quote(traded_at=next_at.isoformat(), received_at=next_at.isoformat(), bid=220, ask=221)
    result = compare_exit(probe, quote(), exit_quote, next_at, 2, 3, 1, '09:05', 'cost-v1', next_session=date(2026, 12, 1))
    assert result['net_krw'] == 36
    result = compare_exit(probe, quote(), {**exit_quote, 'session': 'NXT_PRE'}, next_at, 2, 3, 1, '09:05', 'cost-v1', next_session=date(2026, 12, 1))
    assert result['status'] == 'unknown'


def test_parallel_writers_of_same_replay_share_one_row(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    db = tmp_path / 'research.sqlite3'
    C.save(db, '2026-11-30', 'replay', [])
    row = {'slot': '15:10', 'route': 'krx_entry', 'symbol': '005930', 'status': 'unknown',
           'observed_at': at('15:10:00').isoformat(), 'evidence': {}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(C.save, db, '2026-11-30', 'replay', [row]) for _ in range(2)]
        for future in futures:
            future.result()
    assert len(C.read_report(db, '2026-11-30')[0]) == 1


@pytest.mark.parametrize('exit_time,slot', [
    ('2026-11-30T15:11:00+09:00', '09:05'),
    ('2026-12-01T10:00:00+09:00', '09:05'),
    ('2026-12-03T09:05:00+09:00', '09:05'),
    ('2026-12-01T09:05:00+09:00', '시가'),
    ('2026-12-01T09:05:00+09:00', 'invalid'),
])
def test_exit_time_must_match_confirmed_next_session_and_slot(exit_time, slot):
    from closing_swing_replay import compare_exit
    entry = {'slot': '15:10', 'route': 'krx_entry', 'symbol': '005930', 'observed_at': at('15:10:00').isoformat()}
    exit_at = datetime.fromisoformat(exit_time)
    exit_quote = quote(traded_at=exit_time, received_at=exit_time, bid=220, ask=221)
    result = compare_exit(entry, quote(), exit_quote, exit_at, 1, 0, 0, slot, 'cost-v1', next_session=date(2026, 12, 1))
    assert result['status'] == 'unknown'
    assert result['net_krw'] is None


def test_carry_does_not_count_unrelated_same_symbol_sell(tmp_path):
    from closing_swing_replay import replay
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        db.execute('INSERT INTO events_v2 VALUES (?,?,?)', (at('15:02:00').isoformat(), 'overnight_hold',
                   C.encode({'symbol': '011070', 'cycle_id': 'carry-round', 'permitted': False})))
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript('CREATE TABLE fills(order_id TEXT PRIMARY KEY,symbol,time,side,quantity,price);'
                         'CREATE TABLE decision_order_links(order_id TEXT PRIMARY KEY,cycle_id TEXT);')
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?)',
                       [('close', '011070', at('15:03:00').isoformat(), 'SELL', 1, 317500),
                        ('other', '011070', at('15:04:00').isoformat(), 'SELL', 1, 320000)])
        db.executemany('INSERT INTO decision_order_links VALUES (?,?)', [('close', 'carry-round'), ('other', 'other-round')])
    rows, _ = replay(tmp_path, tmp_path, '2026-11-30')
    assert [fill['price'] for entry in rows if entry['route'] == 'carry'
            for fill in entry['evidence']['actual_exits']] == [317500]


def test_replay_version_preserves_previous_evidence(tmp_path):
    db = tmp_path / 'research.sqlite3'
    row = {'slot': '15:10', 'route': 'krx_entry', 'symbol': '005930', 'status': 'unknown',
           'observed_at': at('15:10:00').isoformat(), 'evidence': {'price': 100}}
    C.save(db, '2026-11-30', 'replay', [row], version='v1')
    C.save(db, '2026-11-30', 'replay', [{**row, 'evidence': {'price': 200}}], version='v1.1')
    assert {r['version']: r['evidence']['price'] for r in C.read_report(db, '2026-11-30')[0]} == {'v1': 100, 'v1.1': 200}


def test_latest_decodes_only_selected_snapshots(monkeypatch):
    from closing_swing_replay import latest
    import json
    original = json.loads
    decoded = []
    def tracked(value):
        decoded.append(value)
        return original(value)
    monkeypatch.setattr(json, 'loads', tracked)
    rows = [{'kind': 'movers', 'time': at(f'14:{minute}:00').isoformat(), 'payload': f'{{"minute": {minute}}}'}
            for minute in (41, 42, 43, 44, 46)]
    assert latest(rows, at('14:45:00'))['movers'][1] == {'minute': 44}
    assert len(decoded) == 1


def test_bundle_requires_unique_candidates_and_finite_json():
    from closing_swing_replay import parse_bundle
    with pytest.raises(ValueError, match='중복'):
        parse_bundle('{"14:45":[{"symbol":"005930"},{"symbol":"005930"}]}')
    with pytest.raises(ValueError, match='유한'):
        parse_bundle('{"14:45":[{"symbol":"005930","relative":NaN}]}')
