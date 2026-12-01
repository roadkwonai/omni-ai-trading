from datetime import datetime
from zoneinfo import ZoneInfo

from nh_paper_isolated import pullback_split_observation

KST = ZoneInfo('Asia/Seoul')
NOW = datetime(2026, 12, 1, 9, 10, 30, tzinfo=KST)


def test_observation_uses_only_completed_same_day_bars_and_preserves_unknown_judgment():
    plan = {'profile': 'defensive', 'entry_source': 'watchlist_strength',
            'opened': '2026-12-01T09:03:00+09:00'}
    quote = {'askp': 10000, 'bidp': 9990, 'askp1': 10000, 'askp_rsqn1': 20,
             'hoga_bsop_hour': '09:10:29'}
    rows = [
        {'bsop_date': '20261201', 'bsop_time': '090900', 'stck_oprc': '9990',
         'stck_hgpr': '10020', 'stck_lwpr': '9980', 'stck_prpr': '10000'},
        {'bsop_date': '20261130', 'bsop_time': '153000', 'stck_oprc': '9000',
         'stck_hgpr': '9000', 'stck_lwpr': '9000', 'stck_prpr': '9000'},
    ]
    event = pullback_split_observation('417200', 'cycle', plan, quote, rows, {}, NOW, False)
    assert event['position_opened'] == plan['opened']
    assert event['holding_ok'] is None
    assert event['ask_qty'] == 20
    assert event['bars'] == [{'time': '2026-12-01T09:09:00+09:00',
                             'open': 9990, 'high': 10020, 'low': 9980, 'close': 10000}]


def test_observation_excludes_old_positions_and_special_profiles():
    quote = {'askp': 10000, 'bidp': 9990}
    for plan in ({'profile': 'ipo', 'entry_source': 'jev', 'opened': NOW.isoformat()},
                 {'profile': 'defensive', 'entry_source': 'oversold', 'opened': NOW.isoformat()},
                 {'profile': 'trend', 'entry_source': 'jev', 'opened': '2026-11-30T10:00:00+09:00'}):
        assert pullback_split_observation('417200', 'cycle', plan, quote, [], {}, NOW, False) is None


def test_split_observation_keeps_four_completed_bars_and_volume_in_ledger():
    from trading_ledger import sanitize

    plan = {'profile': 'trend', 'entry_source': 'watchlist_strength', 'opened': '2026-12-01T09:01:00+09:00'}
    rows = [{'bsop_time': f'09{n:02d}00', 'stck_oprc': '9990', 'stck_hgpr': '10020',
             'stck_lwpr': '9980', 'stck_prpr': '10000', 'vol': str(n * 10)} for n in range(5, 11)]
    added = pullback_split_observation('417200', 'a' * 32, plan, {}, rows, {}, NOW, False)
    stored = sanitize({'event': 'pullback_split_observation', 'time': NOW.isoformat(), **added})
    assert [bar['volume'] for bar in stored['bars']] == [60, 70, 80, 90]


def test_split_fade_support_roundtrips_sanitized_same_cycle_evidence(tmp_path):
    import json
    from nh_paper_isolated import journal_event
    from sqlite_ro import ro_connect

    cycle = 'a' * 32
    support = {'status': 'confirmed', 'reason': 'confirmed', 'market_relative_pp': 2.5,
               'sector_relative_pp': 1.2, 'turnover_ratio': 1.4, 'support_price': 123400,
               'bar_at': '2026-12-01T09:08:00+09:00', 'market_at': '2026-12-01T09:09:00+09:00',
               'ranking_at': '2026-12-01T09:07:00+09:00', 'quote_at': '2026-12-01T09:10:29+09:00',
               'untrusted': 'discard'}
    from trading_ledger import sanitize
    row = sanitize({'time': NOW.isoformat(), 'event': 'pullback_split_observation', 'cycle_id': cycle,
                    'symbol': '417200', 'exit_required': True, 'exit_reason': 'fade_exit',
                    'hard_exit': False, 'fade_support': support})
    assert row['cycle_id'] == cycle and row['exit_reason'] == 'fade_exit' and row['hard_exit'] is False
    assert row['fade_support'] == {key: value for key, value in support.items() if key != 'untrusted'}
    journal_event(tmp_path, 'pullback_split_observation', symbol='417200', cycle_id=cycle,
                  exit_required=True, exit_reason='fade_exit', hard_exit=False, fade_support=support)
    journal_event(tmp_path, 'v2_entry_gate', cycle_id=cycle, choice='WAIT', permitted=False)
    with ro_connect(tmp_path / 'trading-ledger.sqlite3') as db:
        records = db.execute("SELECT data FROM events_v2 WHERE event='pullback_split_observation'").fetchall()
    stored = json.loads(records[0][0])
    assert stored['cycle_id'] == cycle and stored['fade_support']['turnover_ratio'] == 1.4


def test_bad_fade_evidence_never_becomes_confirmed():
    from trading_ledger import sanitize

    event = {'time': NOW.isoformat(), 'event': 'pullback_split_observation', 'exit_reason': 'fade_exit',
             'hard_exit': True, 'fade_support': {'status': 'confirmed', 'reason': 'confirmed',
                'market_relative_pp': float('nan'), 'sector_relative_pp': 2.0,
                'turnover_ratio': 1.3, 'support_price': 10000, 'bar_at': NOW.isoformat(),
                'market_at': NOW.isoformat(), 'ranking_at': NOW.isoformat(), 'quote_at': NOW.isoformat()}}
    row = sanitize(event)
    assert row['hard_exit'] is True
    assert row['fade_support']['status'] == 'unknown'


def test_split_observation_preserves_only_matching_best_bid_depth():
    from trading_ledger import sanitize

    plan = {'profile': 'trend', 'entry_source': 'jev', 'opened': '2026-12-01T09:01:00+09:00'}
    quote = {'askp': 10000, 'bidp': 9990, 'bidp1': 9990, 'bidp_rsqn1': 14}
    event = pullback_split_observation('417200', 'a' * 32, plan, quote, [], {}, NOW, False)
    stored = sanitize({'event': 'pullback_split_observation', 'time': NOW.isoformat(), **event})
    assert stored['bid_qty'] == 14
    quote['bidp1'] = 9980
    assert pullback_split_observation('417200', 'a' * 32, plan, quote, [], {}, NOW, False).get('bid_qty') is None


def test_cycle_observes_fade_without_changing_sell_or_adding_quotes(monkeypatch):
    import json
    from datetime import timedelta
    from unittest.mock import patch
    import fade_support
    import nh_paper_isolated as runner
    from test_nh_paper_isolated import MultiSymbolTests, NOW as CYCLE_NOW

    test = MultiSymbolTests()
    test.setUp()
    try:
        holdings = test.own(K200=10)
        plan = {**runner.new_plan('069500', 'defensive'), 'entry_source': 'watchlist_strength',
                'opened': (CYCLE_NOW - timedelta(minutes=5)).isoformat()}
        (test.root / 'exit-plans.json').write_text(json.dumps({'069500': plan}))
        weak = {'코스피': {'regime': '하락장', 'today_tone': '약세'}}
        data = {'rsp_cd': '00000', 'Output_0': {'iem_cd': '069500'}, 'Output_1': []}
        chart = {'status': 'ok', 'data': data, 'bars_requested_at': CYCLE_NOW.isoformat()}
        chart_calls = []

        def minute_bars(*args, **kwargs):
            chart_calls.append(args[1])
            return chart

        evidence = {'status': 'unknown', 'reason': 'market_unavailable'}
        with patch.object(runner, 'market_view', return_value=weak), \
             patch.object(runner, 'minute_bars', side_effect=minute_bars), \
             patch.object(runner, 'fade_candidate', return_value=True), \
             patch.object(runner, 'fade_exit', return_value='fade_exit'), \
             patch.object(fade_support, 'evaluate_fade_support', return_value=evidence) as evaluate:
            monkeypatch.delenv('VIBE_PULLBACK_SPLIT_OBSERVE', raising=False)
            _, baseline, _, _ = test.run_cycle(test.root, test.db, holdings, bids={'069500': 1311})
            original_calls = len(chart_calls)
            chart_calls.clear()
            (test.root / 'exit-plans.json').write_text(json.dumps({'069500': plan}))
            monkeypatch.setenv('VIBE_PULLBACK_SPLIT_OBSERVE', '1')
            _, observed, _, events = test.run_cycle(test.root, test.db, holdings, bids={'069500': 1311})
        assert [c.args[4:7] for c in baseline.call_args_list] == [c.args[4:7] for c in observed.call_args_list]
        assert len(chart_calls) == original_calls
        row = next(c.kwargs for c in events.call_args_list if c.args[1] == 'pullback_split_observation')
        assert row['exit_reason'] == 'fade_exit' and row['hard_exit'] is False
        assert row['fade_support'] == evidence and evaluate.call_count == 1
    finally:
        test.tearDown()


def test_jev_sell_is_never_interpreted_as_hold():
    plan = {'profile': 'defensive', 'entry_source': 'jev', 'opened': NOW.isoformat()}
    quote = {'askp': 10000, 'bidp': 9990}
    context = {'jev_time': NOW.isoformat(), 'jev_choice': 'SELL'}
    event = pullback_split_observation('417200', 'cycle', plan, quote, [], context, NOW, True)
    assert event['holding_ok'] is False
    assert event['exit_required'] is True


def test_regular_jev_entry_is_tagged_only_when_observation_is_enabled(tmp_path, monkeypatch):
    from nh_paper_isolated import exit_plans, save_exit_plan

    monkeypatch.delenv('VIBE_PULLBACK_SPLIT_OBSERVE', raising=False)
    save_exit_plan(tmp_path, '417200', source='jev')
    assert 'entry_source' not in exit_plans(tmp_path)['417200']
    monkeypatch.setenv('VIBE_PULLBACK_SPLIT_OBSERVE', '1')
    save_exit_plan(tmp_path, '417200', source='jev')
    assert exit_plans(tmp_path)['417200']['entry_source'] == 'jev'
