from copy import deepcopy
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from early_candidate_scan import discover
from market_movers import include_early_candidate

KST = ZoneInfo('Asia/Seoul')
NOW = datetime(2026, 11, 30, 9, 35, tzinfo=KST)


def row(code='011070', **kw):
    return {'code': code, 'name': code, 'index': 'KOSPI200', 'price': 294000,
            'change_pct': 6.72, 'volume': 1000, 'value_mil': 10000, 'source': 'kiwoom', **kw}


def snapshots():
    previous = {'time': (NOW - timedelta(minutes=5)).isoformat(), 'rows': {'011070': row()}}
    current = {'time': NOW.isoformat(), 'rows': {'011070': row(price=297500, change_pct=7.99,
                                                                volume=1500, value_mil=12893)}}
    return previous, current


def test_new_candidate_keeps_first_price_through_subsequent_pullback():
    previous, current = snapshots()
    result = discover(previous, current)
    found = result['011070']
    assert (found['first_seen'], found['first_price'], found['observed_at']) == (current['time'], 297500, current['time'])
    assert (found['volume_delta'], found['value_delta_mil']) == (500, 2893)
    assert found['market_change_pct'] is None and found['sector_change_pct'] is None
    following = {'time': (NOW + timedelta(minutes=5)).isoformat(),
                 'rows': {'011070': row(price=296000, change_pct=7.4, volume=1700, value_mil=13500)}}
    retained = discover({**current, 'early_candidates': result}, following)
    assert retained['011070']['first_seen'] == current['time']
    assert retained['011070']['first_price'] == 297500
    assert retained['011070']['price'] == 296000


def test_rejects_stale_inconsistent_or_unusable_snapshots():
    previous, current = snapshots()
    for left, right in (({**previous, 'time': (NOW - timedelta(minutes=16)).isoformat()}, current),
                        ({**previous, 'time': (NOW + timedelta(seconds=1)).isoformat()}, current),
                        ({**previous, 'time': '2026-11-27T15:00:00+09:00'}, current),
                        (previous, {**current, 'time': '2026-11-30T08:59:00+09:00'})):
        assert discover(left, right) == {}
    for change in ({'price': 290000}, {'change_pct': 25}, {'volume': 999},
                   {'value_mil': 9999}, {'source': 'nh'}, {'price': float('nan')}):
        altered = deepcopy(current)
        altered['rows']['011070'].update(change)
        assert discover(previous, altered) == {}


def test_does_not_replace_candidates_unless_explicitly_enabled():
    previous, current = snapshots()
    early = discover(previous, current)
    candidate = {'000001': row('000001'), '000002': row('000002')}
    before = deepcopy(candidate)
    assert include_early_candidate(candidate, current['rows'], early) == before
    offered = include_early_candidate(candidate, current['rows'], early, enable_early=True)
    assert list(offered) == ['000001', '011070']
    assert offered['011070']['early_candidate']['first_price'] == 297500
    assert candidate == before


def test_relative_acceleration_beats_large_but_slow_turnover():
    previous, current = snapshots()
    previous['rows']['000660'] = row('000660', price=100000, volume=100000, value_mil=500000, change_pct=8)
    current['rows']['000660'] = row('000660', price=100100, volume=100100, value_mil=510000, change_pct=8.1)
    result = discover(previous, current)
    assert list(result)[0] == '011070'


def test_turnover_acceleration_uses_three_comparable_scans():
    from early_candidate_scan import discover_accelerating

    previous, current = snapshots()
    oldest = {'time': (NOW - timedelta(minutes=10)).isoformat(),
              'rows': {'011070': row(value_mil=9000, volume=900)}}
    found = discover_accelerating(oldest, previous, current)['011070']
    assert found['previous_value_per_min_mil'] == 200
    assert found['value_per_min_mil'] == 578.6
    assert found['value_acceleration_ratio'] == 2.893
    unlabelled = deepcopy(current)
    del unlabelled['rows']['011070']['source']
    assert discover_accelerating(oldest, previous, {**unlabelled, 'quote_source': 'kiwoom'}) == {}
    oldest['rows']['011070']['source'] = 'nh'
    assert discover_accelerating(oldest, previous, current) == {}
    assert discover_accelerating({**previous, 'time': current['time']}, previous, current) == {}


def test_eligible_slot_count_never_increases():
    previous, current = snapshots()
    early = discover(previous, current)
    candidates = {'000001': row('000001'), '000002': row('000002'), '000003': row('000003')}
    eligible = lambda code, row: code in {'000001', '011070'}  # noqa: E731
    assert include_early_candidate(candidates, current['rows'], early, enable_early=True, eligible=eligible) == candidates


def test_frozen_anchor_expires_and_stale_market_context_is_unknown():
    previous, current = snapshots()
    result = discover(previous, current, {'time': (NOW - timedelta(minutes=9)).isoformat(),
                                          'indices': {'KOSPI': {'change_pct': 9}}})
    assert result['011070']['market_change_pct'] is None
    result['011070']['first_seen'] = (NOW - timedelta(minutes=26)).isoformat()
    following = {'time': (NOW + timedelta(minutes=5)).isoformat(),
                 'rows': {'011070': row(price=296000, change_pct=7.4, volume=1700, value_mil=13500)}}
    assert discover({**current, 'early_candidates': result}, following) == {}


def test_corrupt_market_snapshot_never_breaks_candidate_scan():
    previous, current = snapshots()
    market = {'time': current['time'], 'themes': [1], 'indices': {'KOSPI': [2]}}
    result = discover(previous, current, market)
    assert result['011070']['market_change_pct'] is None


def test_sector_relative_strength_reuses_the_previous_scans_confirmed_membership():
    previous, current = snapshots()
    previous['theme_picks'] = [{'code': '011070', 'group': '전자부품'}]
    market = {'time': previous['time'], 'indices': {'KOSPI': {'change_pct': 2.0}},
              'themes': {'groups': [{'group': '전자부품', 'change_pct': 3.0}]}}
    found = discover(previous, current, market)['011070']
    assert (found['market_relative_pp'], found['sector_relative_pp']) == (5.99, 4.99)
    market['time'] = (NOW - timedelta(minutes=9)).isoformat()
    assert discover(previous, current, market)['011070']['sector_relative_pp'] is None


def test_existing_candidate_keeps_early_metadata_after_nh_requote(monkeypatch):
    import market_movers

    previous, current = snapshots()
    early = discover(previous, current)
    candidates = include_early_candidate({'011070': {**row(), 'reasons': ['급상승']}}, current['rows'], early,
                                          enable_early=True)
    monkeypatch.setattr(market_movers, 'scan', lambda *args, **kwargs: [row(price=297000)])
    by_code = {'011070': row()}
    market_movers.nh_candidates(None, {'011070': {}}, candidates, by_code)
    assert candidates['011070']['early_candidate'] == early['011070']
    assert candidates['011070']['price'] == 297000
