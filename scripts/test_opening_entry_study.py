import json
import sqlite3
from datetime import datetime


def at(clock):
    return datetime.fromisoformat(f'2026-12-01T{clock}+09:00')


def test_only_previously_seen_candidates_with_same_cycle_depth_can_enter():
    from opening_entry_study import compare_entries

    candidates = {'272210': at('09:03:10'), '005930': at('09:01:00')}
    base = {'symbol': '272210', 'time': at('09:05:00').isoformat(), 'opening': 'pass', 'pullback': 'pass',
            'opening_breakout': 'pass', 'ask': 10000, 'ask_qty': 7, 'quote_time': at('09:04:59').isoformat(),
            'pullback_signal_time': at('09:04:00').isoformat(), 'breakout_signal_time': at('09:04:00').isoformat(),
            'cycle_id': 'a', 'quote_state': 'observed'}
    observations = [dict(base, time=at('09:02:00').isoformat()), dict(base, symbol='005930', ask_qty=None),
                    dict(base, cycle_id='before', pullback_signal_time=at('09:02:00').isoformat(), opening_breakout='wait'), base]
    result = compare_entries(candidates, observations, at('09:00:00'))
    assert result['005930'] == {}
    assert result['272210']['pullback']['cycle_id'] == 'a'
    assert result['272210']['breakout']['ask_qty'] == 7
    assert len(result['272210']) == 2


def test_cost_adjusted_horizons_and_minute_coverage():
    from opening_entry_study import checkpoint_returns

    bars = {at(f'09:{minute:02d}:00'): (10100, 9900) for minute in range(6, 26)}
    result = checkpoint_returns('272210', 10000, at('09:05:20'), bars)
    assert result['5']['net_krw'] == 77
    assert result['20']['return_pct'] > 0
    assert result['20']['drawdown_pct'] > 1
    del bars[at('09:11:00')]
    assert checkpoint_returns('272210', 10000, at('09:05:20'), bars)['10'] is None


def test_checkpoint_excludes_candle_that_closes_after_target():
    from opening_entry_study import checkpoint_returns

    bars = {at(f'09:{minute:02d}:00'): (10100, 9900) for minute in range(6, 26)}
    bars[at('09:10:00')] = (20000, 19000)
    result = checkpoint_returns('272210', 10000, at('09:05:20'), bars)
    assert result['5']['net_krw'] == 77


def test_actual_checkpoint_preserves_realized_sales_and_excludes_reentry():
    from opening_entry_study import actual_checkpoints

    fills = [{'time': at(t).isoformat(), 'side': side, 'quantity': q, 'price': p}
             for t, side, q, p in [('09:05:20', 'BUY', 2, 10000), ('09:06:00', 'SELL', 1, 10100),
                                    ('09:07:00', 'SELL', 1, 10200), ('09:08:00', 'BUY', 1, 5000)]]
    result = actual_checkpoints('272210', fills, {})
    assert result['5']['net_krw'] == 253
    assert result['20']['net_krw'] == 253
    assert result['5']['drawdown_pct'] is None
    premature = actual_checkpoints('272210', fills, {}, as_of=at('09:09:00'))
    assert premature == {'5': None, '10': None, '20': None}


def test_completed_marks_skips_corrupt_events_and_wrong_session(tmp_path):
    from opening_entry_study import completed_marks

    ledger = tmp_path / 'ledger.sqlite3'
    with sqlite3.connect(ledger) as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        stamp = at('09:10:00').isoformat()
        db.execute('INSERT INTO events_v2 VALUES(?,?,?)', (stamp, 'market_context', '{bad'))
        payload = {'market_bars': {'272210': [None, {'bsop_time': '090600', 'bsop_date': '20261130',
                    'stck_prpr': '10000', 'stck_lwpr': '9900'}, {'bsop_time': '090700',
                    'stck_prpr': '10100', 'stck_lwpr': '9900'}]}}
        db.execute('INSERT INTO events_v2 VALUES(?,?,?)', (stamp, 'market_context', json.dumps(payload)))
    assert completed_marks(ledger, at('09:00:00'), {'272210'})['272210'] == {at('09:07:00'): (10100, 9900)}


def test_priority_rechecks_count_each_fresh_completed_bar_once():
    from opening_entry_study import priority_rechecks

    candidates = {'272210': at('09:03:10')}
    rows = [{'symbol': '272210', 'cycle_id': f'c{i}', 'time': at(now).isoformat(),
             'latest_bar_time': at(bar).isoformat()}
            for i, (now, bar) in enumerate((('09:04:59', '09:04:00'), ('09:05:20', '09:04:00'),
                                            ('09:08:00', '09:05:00'), ('09:08:04', '09:07:00')))]
    result = priority_rechecks(candidates, rows, at('09:00:00'))['272210']
    assert result['completed_bars_checked'] == 2
    assert result['first_cycle_id'] == 'c0'
    assert result['first_check_delay_seconds'] == 109


def test_study_reads_selected_and_untraded_candidates_from_an_isolated_ledger(tmp_path):
    from opening_entry_study import study

    code = '272210'
    selected_at = at('09:01:00').isoformat()
    observed_at = at('09:07:05').isoformat()
    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE snapshots(time TEXT,kind TEXT,payload TEXT)')
        db.execute('INSERT INTO snapshots VALUES(?,?,?)', (selected_at, 'watchlist', json.dumps({
            'time': selected_at, 'selected': [code], 'stocks': {code: {}},
        })))
        for minute, price, volume, value in ((1, 10000, 100, 1), (2, 10010, 200, 2), (3, 10020, 500, 5)):
            captured = at(f'09:0{minute}:20').isoformat()
            db.execute('INSERT INTO snapshots VALUES(?,?,?)', (captured, 'movers', json.dumps({
                'time': captured, 'early_scan_time': captured, 'quote_source': 'kiwoom',
                'early_scan_rows': {code: {'price': price, 'volume': volume, 'value_mil': value,
                                           'change_pct': minute, 'index': 'KOSPI200'}},
            })))
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE fills(order_id TEXT,symbol TEXT,side TEXT,quantity INTEGER,price REAL,time TEXT)')
        db.execute('CREATE TABLE decision_order_links(order_id TEXT,cycle_id TEXT)')
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        bars = [{'time': at(f'09:0{minute}:00').isoformat(), 'received_at': observed_at,
                 'open': 10000, 'low': 9950 if minute < 6 else 9990,
                 'high': 10020 if minute < 6 else 10100, 'close': 10000 if minute < 6 else 10100,
                 'volume': 500 if minute < 6 else 700} for minute in (3, 4, 5, 6)]
        row = {'symbol': code, 'time': observed_at, 'cycle_id': 'a' * 32, 'market_open': at('09:00:00').isoformat(),
               'open_price': 10000, 'ask': 10100, 'ask_qty': 12, 'quote_time': observed_at,
               'market_relative_pct': 3, 'bars': bars}
        db.execute('INSERT INTO events_v2 VALUES(?,?,?)', (observed_at, 'pullback_entry_observation', json.dumps(row)))
    report = study(tmp_path, at('09:00:00').date())
    item = report['symbols'][code]
    assert item['baseline'] is None
    assert item['first_momentum_candidate']['value_acceleration_ratio'] == 3
    assert item['momentum_vs_jev_lead_seconds'] == -140
    assert item['rechecks']['completed_bars_checked'] == 1
    assert set(item['alternatives']) == {'breakout', 'pullback'}
    assert item['alternatives']['breakout']['ask_qty'] == 12
    assert item['alternatives']['breakout']['checkpoints'] == {'5': None, '10': None, '20': None}
    assert report['orders_placed'] is False
