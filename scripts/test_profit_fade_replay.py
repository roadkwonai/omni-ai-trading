import json
import sqlite3
from datetime import datetime

from profit_fade_replay import load_observations

DAY = '2026-11-30'


def test_same_cycle_quote_and_completed_bars_only_and_decision_history(tmp_path):
    path = tmp_path / 'ledger.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        db.execute('CREATE INDEX events_v2_event_time ON events_v2(event,time)')
        def add(time, event, data):
            db.execute('INSERT INTO events_v2 VALUES (?,?,?)',
                       (f'{DAY}T{time}+09:00', event, json.dumps(data)))
        add('10:00:00', 'holding_quote', {'cycle_id': 'a', 'symbol': '005930', 'bid': 101, 'avg': 100, 'peak': 102, 'qty': 2})
        add('10:00:01', 'market_context', {'cycle_id': 'a', 'symbol': '005930', 'context': 'holding', 'market_bars': {
            '005930': [{'bsop_time': '095900', 'stck_lwpr': '99', 'stck_hgpr': '102'},
                       {'bsop_time': '095800', 'stck_lwpr': '100', 'stck_hgpr': '103'}]}})
        add('10:00:02', 'jev_holding_decision', {'cycle_id': 'a', 'symbol': '005930', 'choice': 'SELL'})
        add('10:01:00', 'holding_quote', {'cycle_id': 'b', 'symbol': '005930', 'bid': 100, 'avg': 100, 'qty': 2})
        add('10:01:01', 'market_context', {'cycle_id': 'b', 'symbol': '005930', 'context': 'holding', 'market_bars': {
            '005930': [{'bsop_time': '100200', 'stck_lwpr': '98', 'stck_hgpr': '101'},
                       {'bsop_time': '095900', 'stck_lwpr': '99', 'stck_hgpr': '102'}]}})
        add('10:01:02', 'jev_holding_decision', {'cycle_id': 'b', 'symbol': '005930', 'choice': 'SELL'})
    rows = load_observations(path, DAY, '005930')
    assert len(rows) == 2
    assert rows[0]['bars']['lower_low'] is True and rows[0]['bars']['lower_high'] is True
    assert rows[0]['sells'] == [datetime.fromisoformat(f'{DAY}T10:00:02+09:00').timestamp()]
    assert rows[1]['bars'] is None
    assert len(rows[1]['sells']) == 2


def test_hold_breaks_consecutive_sell_and_late_quote_is_excluded(tmp_path):
    path = tmp_path / 'ledger.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        def add(t, event, data):
            db.execute('INSERT INTO events_v2 VALUES (?,?,?)', (f'{DAY}T{t}+09:00', event, json.dumps(data)))
        add('10:00:00', 'jev_holding_decision', {'cycle_id': 'old', 'symbol': '005930', 'choice': 'SELL'})
        add('10:01:00', 'jev_holding_decision', {'cycle_id': 'h', 'symbol': '005930', 'choice': 'HOLD'})
        add('10:02:00', 'jev_holding_decision', {'cycle_id': 'x', 'symbol': '005930', 'choice': 'SELL'})
        add('10:02:01', 'holding_quote', {'cycle_id': 'x', 'symbol': '005930', 'bid': 100, 'avg': 100, 'qty': 2})
    assert load_observations(path, DAY, '005930') == []


def test_quote_only_events_are_available_for_price_risk_without_model_response(tmp_path):
    path = tmp_path / 'ledger.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        db.execute('INSERT INTO events_v2 VALUES (?,?,?)',
                   (f'{DAY}T10:01:00+09:00', 'holding_quote',
                    json.dumps({'cycle_id': 'risk', 'symbol': '005930', 'bid': 98, 'avg': 100, 'qty': 2})))
    rows = load_observations(path, DAY, '005930', include_quotes=True)
    assert rows[0]['bid'] == 98
    assert rows[0]['bars'] is None and rows[0]['choice'] is None


def test_replay_uses_recorded_position_stop_only_for_matching_symbol(tmp_path):
    from profit_fade_replay import load_recorded_stops

    dbfile = tmp_path / 'research.sqlite3'
    with sqlite3.connect(dbfile) as db:
        db.execute('CREATE TABLE model_inputs(digest TEXT, inputs TEXT, engine TEXT, question TEXT, time TEXT)')
        for digest, state in [
            ('samsung', {'position': {'symbol': '005930', 'stop_pct': -1.0},
                         'market_regime_themes_global': {'코스피': {'regime': '상승장'}}}),
            ('other', {'position': {'symbol': '000660', 'stop_pct': -1.5}}),
            ('missing', {'position': {'symbol': '005930'},
                         'market_regime_themes_global': {'코스피': {'regime': '하락장'}}}),
            ('bad', {'position': {'symbol': '005930', 'stop_pct': True}}),
        ]:
            db.execute('INSERT INTO model_inputs VALUES (?,?,?,?,?)',
                       (digest, json.dumps({'state': state}), 'jev', 'holding', f'{DAY}T10:00:00+09:00'))
    assert load_recorded_stops(dbfile, DAY, '005930') == {'samsung': 1.0}
