import json
import sqlite3
from datetime import datetime
from types import SimpleNamespace

import pytest

from early_pullback_replay import replay


def test_point_in_time_observation_links_actual_fills_without_future_bars(tmp_path, monkeypatch):
    root = tmp_path
    with sqlite3.connect(root / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE snapshots(kind TEXT,time TEXT,payload TEXT)')
        for stamp, price in (('09:30:00', 100), ('09:35:00', 102)):
            data = {'time': f'2026-11-30T{stamp}+09:00', 'rows': {'011070': {'price': price}}}
            db.execute('INSERT INTO snapshots VALUES(?,?,?)', ('movers', data['time'], json.dumps(data)))
        market = {'time': '2026-11-30T09:31:10+09:00', 'indices': {'KOSPI': {'change_pct': 2}}}
        db.execute('INSERT INTO snapshots VALUES(?,?,?)', ('market_context', market['time'], json.dumps(market)))
        data = {'time': '2026-11-30T09:36:00+09:00', 'stocks': {'011070': {}}, 'selected': ['011070']}
        db.execute('INSERT INTO snapshots VALUES(?,?,?)', ('watchlist', data['time'], json.dumps(data)))
    with sqlite3.connect(root / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        for stamp, event, data in [
            ('09:34:00', 'market_context', {'market_bars': {'011070': [{'bsop_time': '093200'}]}}),
            ('09:34:10', 'entry_market_check', {'market_tone_v1': {'as_of': '2026-11-30T09:31:00+09:00'}}),
            ('09:37:00', 'market_context', {'market_bars': {'011070': [{'bsop_time': '093600'}]}}),
            ('09:38:00', 'submitted', {'symbol': '011070', 'cycle_id': 'cycle', 'source': 'watchlist_strength'}),
        ]:
            db.execute('INSERT INTO events_v2 VALUES(?,?,?)', (f'2026-11-30T{stamp}+09:00', event, json.dumps(data)))
    with sqlite3.connect(root / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE fills(order_id TEXT,symbol TEXT,side TEXT,quantity INTEGER,price REAL,time TEXT)')
        db.execute('CREATE TABLE decision_order_links(order_id TEXT,cycle_id TEXT)')
        db.execute('INSERT INTO fills VALUES(?,?,?,?,?,?)', ('order', '011070', 'BUY', 1, 103, '2026-11-30T09:39:00+09:00'))
        db.execute('INSERT INTO decision_order_links VALUES(?,?)', ('order', 'cycle'))
    calls = []

    markets = []

    def discover(previous, current, market=None):
        markets.append(market)
        return {'011070': {'first_seen': previous['time'], 'first_price': 100, 'observed_at': current['time']}}

    def evaluate(candidate, rows, now, *, ask=None, observation_only=False):
        calls.append((candidate, rows, now, ask))
        return {'status': 'unknown', 'reason': 'quote_unavailable'}

    monkeypatch.setitem(__import__('sys').modules, 'early_candidate_scan', SimpleNamespace(discover=discover))
    monkeypatch.setitem(__import__('sys').modules, 'early_pullback', SimpleNamespace(evaluate=evaluate))
    report = replay(root, '2026-11-30')
    item = report['symbols']['011070']
    assert item['first_ranked']['time'].endswith('09:30:00+09:00')
    assert item['first_offered']['time'].endswith('09:36:00+09:00')
    assert item['first_selected']['time'].endswith('09:36:00+09:00')
    assert item['first_early_candidate']['observed_at'].endswith('09:35:00+09:00')
    assert item['fills'][0]['price'] == 103
    assert item['observations'][0]['status'] == 'unknown'
    assert item['observations'][0]['ask'] is None
    assert len(calls) == 1
    assert markets == [market]
    assert calls[0][1] == [{'bsop_time': '093600'}, {'bsop_time': '093200'}]
    assert calls[0][2] == datetime.fromisoformat('2026-11-30T09:37:00+09:00')
    assert report['orders_placed'] is False


def test_interval_end_excludes_later_events(tmp_path, monkeypatch):
    for name in ('early_candidate_scan', 'early_pullback'):
        monkeypatch.setitem(__import__('sys').modules, name, SimpleNamespace(discover=lambda *a, **k: {}, evaluate=lambda *a, **k: {}))
    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE snapshots(kind TEXT,time TEXT,payload TEXT)')
        data = {'time': '2026-11-30T12:00:00+09:00', 'rows': {'011070': {'price': 100}}}
        db.execute('INSERT INTO snapshots VALUES(?,?,?)', ('movers', data['time'], json.dumps(data)))
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE fills(order_id TEXT,symbol TEXT,side TEXT,quantity INTEGER,price REAL,time TEXT)')
        db.execute('CREATE TABLE decision_order_links(order_id TEXT,cycle_id TEXT)')
        db.execute('INSERT INTO fills VALUES(?,?,?,?,?,?)', ('o', '011070', 'BUY', 1, 100, '2026-11-30T12:05:00+09:00'))
    report = replay(tmp_path, '2026-11-30', until=datetime.fromisoformat('2026-11-30T12:01:00+09:00'))
    assert report['symbols']['011070']['fills'] == []


def test_replay_prefers_recorded_candidates_even_when_ranking_rows_omit_them(tmp_path, monkeypatch):
    import early_candidate_scan
    import early_pullback

    first = '2026-11-30T12:00:00+09:00'
    latest = '2026-11-30T12:05:00+09:00'
    candidate = {'first_seen': first, 'observed_at': first, 'first_price': 100}
    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE snapshots(kind TEXT,time TEXT,payload TEXT)')
        for stamp, batch in ((first, {'011070': candidate}), (latest, {})):
            db.execute('INSERT INTO snapshots VALUES(?,?,?)', ('movers', stamp, json.dumps({
                'time': stamp, 'rows': {}, 'early_candidates': batch,
            })))
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        for minute in (1, 6):
            db.execute('INSERT INTO events_v2 VALUES(?,?,?)', (f'2026-11-30T12:0{minute}:00+09:00', 'market_context',
                       json.dumps({'market_bars': {'011070': []}})))
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE fills(order_id TEXT,symbol TEXT,side TEXT,quantity INTEGER,price REAL,time TEXT)')
        db.execute('CREATE TABLE decision_order_links(order_id TEXT,cycle_id TEXT)')
    detected = []
    monkeypatch.setattr(early_candidate_scan, 'discover', lambda *args, **kwargs: detected.append(args) or {})
    monkeypatch.setattr(early_pullback, 'evaluate', lambda *args, **kwargs: {'status': 'unknown'})
    item = replay(tmp_path, '2026-11-30')['symbols']['011070']
    assert detected == []
    assert item['first_early_candidate']['first_price'] == 100
    assert len(item["observations"]) == 2


@pytest.mark.parametrize('origin', ['blocked_entry_quote', 'submitted', 'holding_quote'])
def test_observed_ask_must_match_the_symbol_cycle_and_close_time(tmp_path, monkeypatch, origin):
    import early_pullback

    def stamp(clock):
        return f'2026-11-30T{clock}+09:00'

    candidate = {'first_seen': stamp('12:00:00'), 'observed_at': stamp('12:05:00'), 'first_price': 100}
    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE snapshots(kind TEXT,time TEXT,payload TEXT)')
        db.execute('INSERT INTO snapshots VALUES(?,?,?)', ('movers', stamp('12:05:00'), json.dumps({
            'time': stamp('12:05:00'), 'early_candidates': {'011070': candidate},
        })))
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        rows = []
        for cycle, clock, quote_clock, status in (('ok', '12:06:01', '12:06:03', 'observed'),
                                                  ('old', '12:07:01', '12:06:03', 'outside_window')):
            rows.append((stamp(clock), 'market_context', {'cycle_id': cycle, 'context': 'holding' if origin == 'holding_quote' else 'entry', 'market_bars': {'011070': []}}))
            quote = {
                'cycle_id': cycle, 'symbol': '011070', 'ask_price': 102, 'market': 'KRX',
                'gate_time': stamp(clock), 'quote_time_kst': stamp(quote_clock), 'quote_status': status,
            }
            if origin == 'submitted':
                quote = {**quote, 'source': 'watchlist_strength',
                         'entry_timing': {'order_ask': 102, 'quote_time_kst': quote_clock}}
            if origin == 'holding_quote':
                quote.update(ask=102, quote_time='12:06:00')
            rows.append((stamp(clock[:6] + '06'), origin, quote))
        db.executemany('INSERT INTO events_v2 VALUES(?,?,?)', [(at, kind, json.dumps(value)) for at, kind, value in rows])
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE fills(order_id TEXT,symbol TEXT,side TEXT,quantity INTEGER,price REAL,time TEXT)')
        db.execute('CREATE TABLE decision_order_links(order_id TEXT,cycle_id TEXT)')
    monkeypatch.setattr(early_pullback, 'evaluate', lambda *args, **kwargs: {'status': 'ready'})
    item = replay(tmp_path, '2026-11-30', symbols=None)['symbols']['011070']
    assert [row['ask'] for row in item['observations']] == [102, None]
    assert item['observations'][0]['quote_at'] == stamp('12:06:00' if origin == 'holding_quote' else '12:06:03')
    assert item['observations'][0]['quote_source'] == origin
    assert item['first_valid_observation']['ask'] == 102


def test_ledger_preserves_only_bounded_early_pullback_evidence():
    from trading_ledger import sanitize

    first = '2026-11-30T12:00:00+09:00'
    event = {'event': 'early_pullback_check', 'time': '2026-11-30T12:06:12+09:00',
             'symbol': '011070', 'status': 'ready', 'reason': 'first_pullback_recovered',
             'first_seen': first, 'first_price': 100, 'ask': 102, 'quote_time_kst': '12:06:11',
             'bar_at': '2026-11-30T12:04:00+09:00', 'pullback_at': '2026-11-30T12:02:00+09:00',
             'observed_at': '2026-11-30T12:09:00+09:00', 'untrusted': 'not audit data'}
    row = sanitize(event)
    assert row['status'] == 'ready' and row['first_seen'] == first and row['ask'] == 102
    assert row['quote_time_kst'] == '12:06:11' and row['pullback_at'] == event['pullback_at']
    assert 'untrusted' not in row and 'observed_at' not in row
