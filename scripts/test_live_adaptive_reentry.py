from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from live_adaptive_reentry import classify_stop, judge_reentry

NOW = datetime(2026, 11, 30, 11, 0, tzinfo=ZoneInfo('Asia/Seoul'))


def test_trailing_stop_requires_terminal_full_exit_and_retains_reason():
    fills = [
        ('BUY', 10, 68000, '2026-11-30T09:28:10+09:00', None, None, 'terminal'),
        ('SELL', 5, 69300, '2026-11-30T09:33:47+09:00', 'take_profit', 'first', 'terminal'),
        ('SELL', 2, 71700, '2026-11-30T09:49:40+09:00', 'risk', 'trail', 'terminal'),
    ]
    reasons = {'trail': ('trailing_stop', '2026-11-30T09:48:53+09:00')}
    assert classify_stop(fills, reasons, NOW)['status'] == 'open'
    last = ('SELL', 3, 71700, '2026-11-30T09:49:54+09:00', 'risk', 'trail', 'terminal')
    assert classify_stop([*fills, (*last[:-1], 'acknowledged')], reasons, NOW)['status'] == 'unknown'
    stop = classify_stop([*fills, last], reasons, NOW)
    assert (stop['status'], stop['reason'], stop['exit_price'], stop['reentries']) == ('stop', 'trailing_stop', 71700, 0)
    assert stop['time'].isoformat() == last[3]


def test_verified_flat_stop_and_rebuy_count():
    fills = [
        ('BUY', 10, 100, '2026-11-30T10:40:00+09:00', None, None, 'terminal'),
        ('SELL', 10, 99, '2026-11-30T10:45:00+09:00', 'risk', 'cycle', 'terminal'),
    ]
    stop = classify_stop(fills, {'cycle': ('stop_loss', '2026-11-30T10:44:59+09:00')}, NOW)
    assert stop['status'] == 'stop'
    assert stop['reentries'] == 0 and stop['exit_price'] == 99
    assert judge_reentry(stop, NOW, 98.5, {'as_of': NOW.isoformat(), '코스피': {'regime': '하락장', 'today_tone': '약세'}, 'index_intraday': {'코스피': {'as_of': '10:59'}}}, '코스피').reason == 'rebound_evidence_unconfirmed'
    assert judge_reentry(stop, NOW, 99.5, {'as_of': NOW.isoformat(), '코스피': {'regime': '하락장', 'today_tone': '약세'}, 'index_intraday': {'코스피': {'as_of': '10:59'}}}, '코스피').reason == 'market_not_recovered'


def test_unverified_risk_sale_never_becomes_known_stop():
    fills = [('BUY', 1, 100, '2026-11-30T10:00:00+09:00', None, None, 'terminal'),
             ('SELL', 1, 99, '2026-11-30T10:10:00+09:00', 'risk', 'missing', 'terminal')]
    assert classify_stop(fills, {}, NOW)['status'] == 'unknown'


def test_reentry_after_a_prior_stop_is_limited_even_after_new_exit():
    fills = [('BUY', 1, 100, '2026-11-30T10:00:00+09:00', None, None, 'terminal'),
             ('SELL', 1, 99, '2026-11-30T10:10:00+09:00', 'risk', 'one', 'terminal'),
             ('BUY', 1, 100, '2026-11-30T10:20:00+09:00', None, None, 'terminal'),
             ('SELL', 1, 99, '2026-11-30T10:30:00+09:00', 'risk', 'two', 'terminal')]
    stop = classify_stop(fills, {'one': ('stop_loss', '2026-11-30T10:09:59+09:00'),
                                 'two': ('stop_loss', '2026-11-30T10:29:59+09:00')}, NOW)
    assert judge_reentry(stop, NOW, 100, {'as_of': NOW.isoformat(), '코스피': {'regime': '하락장', 'today_tone': '약세'}, 'index_intraday': {'코스피': {'as_of': '10:59'}}}, '코스피').reason == 'daily_reentry_limit'



def test_market_view_minute_timestamp_is_accepted_but_intraday_age_is_checked():
    stop = {'status': 'stop', 'time': NOW.replace(hour=10, minute=45), 'exit_price': 99, 'reentries': 0}
    view = {'as_of': '2026-11-30T11:00', '코스피': {'regime': '하락장', 'today_tone': '약세'},
            'index_intraday': {'코스피': {'as_of': '10:59'}}}
    assert judge_reentry(stop, NOW, 99.5, view, '코스피').reason == 'market_not_recovered'
    view['index_intraday']['코스피']['as_of'] = '10:30'
    assert judge_reentry(stop, NOW, 99.5, view, '코스피').status == 'unknown'


def test_unavailable_weak_market_is_not_treated_as_recovered():
    stop = {'status': 'stop', 'time': NOW.replace(hour=10, minute=45), 'exit_price': 99, 'reentries': 0}
    assert judge_reentry(stop, NOW, 105, None, '코스피').status == 'unknown'


def test_fresh_confirmed_exception_is_smaller_than_normal_entry():
    stop = {'status': 'stop', 'time': NOW.replace(hour=10, minute=45), 'exit_price': 99, 'reentries': 0}
    view = {'as_of': NOW.isoformat(), '코스피': {'regime': '하락장', 'today_tone': '약세'},
            'index_intraday': {'코스피': {'as_of': '10:59'}}}
    signal = {'rebound_bars': 2, 'vwap_recovered': True, 'volume_ratio': 1.2,
              'sector_support': True, 'catalyst': True, 'jev_choice': 'BUY',
              'jev_confidence': .6, 'jev_age_seconds': 30}
    decision = judge_reentry(stop, NOW, 98, view, '코스피', signal=signal)
    assert decision.status == 'allowed' and decision.size_fraction == .25
    signal['jev_age_seconds'] = 61
    assert judge_reentry(stop, NOW, 98, view, '코스피', signal=signal).reason == 'stale_jev'


def test_guard_limits_the_specified_route_and_preserves_other_entries(monkeypatch, tmp_path):
    import live_adaptive_reentry as live

    calls = []
    monkeypatch.setattr(live, 'confirmed_stop', lambda *args: calls.append(args[2]) or {
        'status': 'stop', 'time': NOW.replace(hour=10, minute=45), 'exit_price': 99, 'reentries': 0})
    view = {'as_of': NOW.isoformat(), '코스피': {'regime': '하락장', 'today_tone': '약세'},
            'index_intraday': {'코스피': {'as_of': '10:59'}}}
    assert live.entry_guard(None, tmp_path, '005930', 'new_listing', {'005930': 99}, 98, NOW, view, '코스피')[0].status == 'out_of_scope'
    assert live.entry_guard(None, tmp_path, '005930', 'watchlist_strength', {}, 98, NOW, view, '코스피')[0].status == 'out_of_scope'
    result, stop = live.entry_guard(None, tmp_path, '005930', 'watchlist_strength', {'005930': 99}, 98, NOW, view, '코스피')
    assert result.status == 'unknown' and stop['status'] == 'stop' and calls == ['005930']
    assert live.entry_guard(None, tmp_path, '005930', 'jev', {'005930': 99}, 100, NOW, view, '코스피')[0].reason == 'market_not_recovered'


def test_stop_lookup_requires_matching_risk_event_and_terminal_fill(tmp_path):
    import json
    import sqlite3
    from live_adaptive_reentry import confirmed_stop

    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript('CREATE TABLE fills(order_id TEXT,symbol TEXT,side TEXT,quantity INTEGER,price REAL,time TEXT);'
                         'CREATE TABLE sell_order_triggers(order_id TEXT,trigger TEXT);'
                         'CREATE TABLE decision_order_links(order_id TEXT,cycle_id TEXT);'
                         'CREATE TABLE intents(id TEXT,status TEXT);')
        db.executemany('INSERT INTO fills VALUES(?,?,?,?,?,?)', [
            ('buy', '005930', 'BUY', 2, 100, '2026-11-30T10:00:00+09:00'),
            ('sell', '005930', 'SELL', 2, 99, '2026-11-30T10:10:00+09:00')])
        db.execute("INSERT INTO sell_order_triggers VALUES ('sell','risk')")
        db.execute("INSERT INTO decision_order_links VALUES ('sell','c')")
        db.executemany("INSERT INTO intents VALUES (?,?)", [('buy', 'terminal'), ('sell', 'terminal')])
        ledger = tmp_path / 'trading-ledger.sqlite3'
        with sqlite3.connect(ledger) as events:
            events.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
            events.execute('INSERT INTO events_v2 VALUES(?,?,?)', ('2026-11-30T10:09:59+09:00', 'v2_risk_exit',
                           json.dumps({'symbol':'005930','cycle_id':'c','reason':'stop_loss'})))
        assert confirmed_stop(db, ledger, '005930', NOW)['status'] == 'stop'
        db.execute("UPDATE intents SET status='acknowledged' WHERE id='sell'")
        assert confirmed_stop(db, ledger, '005930', NOW)['status'] == 'unknown'


def test_missing_terminal_sale_reason_never_bypasses_stop_policy():
    fills = [('BUY', 1, 100, '2026-11-30T10:00:00+09:00', None, None, 'terminal'),
             ('SELL', 1, 99, '2026-11-30T10:10:00+09:00', None, None, 'terminal')]
    assert classify_stop(fills, {}, NOW)['status'] == 'unknown'


def test_daily_post_stop_reentry_limit_survives_subsequent_profit_exit():
    fills = [('BUY', 1, 100, '2026-11-30T10:00:00+09:00', None, None, 'terminal'),
             ('SELL', 1, 99, '2026-11-30T10:10:00+09:00', 'risk', 'one', 'terminal'),
             ('BUY', 1, 100, '2026-11-30T10:20:00+09:00', None, None, 'terminal'),
             ('SELL', 1, 104, '2026-11-30T10:30:00+09:00', 'take_profit', 'two', 'terminal')]
    stop = classify_stop(fills, {'one': ('stop_loss', '2026-11-30T10:09:59+09:00')}, NOW)
    view = {'as_of': NOW.isoformat(), '코스피': {'regime': '하락장', 'today_tone': '약세'},
            'index_intraday': {'코스피': {'as_of': '10:59'}}}
    assert judge_reentry(stop, NOW, 105, view, '코스피').reason == 'daily_reentry_limit'


def test_rebound_signal_requires_symbol_bound_post_stop_fresh_buy(monkeypatch):
    import profit_ladder_evidence
    from live_adaptive_reentry import rebound_signal
    from profit_ladder import StrengthEvidence

    calls = []
    monkeypatch.setattr(profit_ladder_evidence, 'evaluate_strength', lambda *args, **kwargs: (
        calls.append(args[1]) or StrengthEvidence(NOW.timestamp(), True, True, True, True, 1.3), 'confirmed'))
    stop = NOW - timedelta(minutes=6)
    fresh = {'choice': 'BUY', 'symbol': '005930', 'confidence': .65, 'at': (NOW - timedelta(seconds=35)).isoformat()}
    args = (NOW, '005930', stop, [{'bsop_time': '105900'}, {'bsop_time': '105800'}], {}, {}, {}, {})
    assert rebound_signal(*args, {**fresh, 'symbol': '000660'}) is None
    assert rebound_signal(*args, {**fresh, 'at': (NOW - timedelta(seconds=61)).isoformat()}) is None
    assert rebound_signal(*args, {**fresh, 'at': (stop - timedelta(seconds=1)).isoformat()}) is None
    assert not calls
    assert rebound_signal(*args, fresh)['jev_age_seconds'] == 35
    assert calls == ['005930']


def test_recovered_market_allows_above_floor_but_does_not_replace_stock_evidence():
    from live_adaptive_reentry import judge_reentry

    stop = {'status': 'stop', 'time': NOW - timedelta(minutes=8), 'exit_price': 100, 'reentries': 0}
    market = {'as_of': NOW.isoformat(), '코스피': {'regime': '상승장', 'today_tone': '강세'},
              'index_intraday': {'코스피': {'as_of': '10:59'}}}
    snapshot = {'time': NOW.isoformat(), 'index_intraday': {'markets': {'KOSPI': {
        'as_of': '10:59', 'last_30': [['10:57', 100], ['10:58', 101], ['10:59', 102]],
    }}}}
    assert judge_reentry(stop, NOW, 99, market, '코스피').status == 'unknown'
    assert judge_reentry(stop, NOW, 99, market, '코스피', snapshot=snapshot).reason == 'rebound_evidence_unconfirmed'
    decision = judge_reentry(stop, NOW, 101, market, '코스피', snapshot=snapshot)
    assert (decision.reason, decision.size_fraction) == ('market_recovered', .25)
    assert judge_reentry(stop, NOW, 101, market, '코스피', snapshot=snapshot, existing_gate=False).reason == 'existing_gate_blocked'
