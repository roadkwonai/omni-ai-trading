from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reentry_market_recovery import market_recovered

KST = ZoneInfo('Asia/Seoul')
NOW = datetime(2026, 11, 30, 10, 15, 30, tzinfo=KST)


def sample():
    return {'time': NOW.isoformat(), 'index_intraday': {'markets': {
        'KOSPI': {'as_of': '10:15', 'last_30': [['10:12', 99], ['10:13', 100],
                                                  ['10:14', 101], ['10:15', 102]]}}}}


def test_uses_two_consecutive_completed_market_moves():
    assert market_recovered({}, '코스피', NOW, snapshot=sample())
    assert not market_recovered({}, '코스닥', NOW, snapshot=sample())


def test_rejects_missing_invalid_stale_future_gaps_and_out_of_order():
    import copy
    for mutate in (
        lambda x: x.update(time=(NOW - timedelta(minutes=6)).isoformat()),
        lambda x: x.update(time=(NOW + timedelta(seconds=1)).isoformat()),
        lambda x: x.update(time='2026-11-29T10:15:30+09:00'),
        lambda x: x['index_intraday']['markets']['KOSPI'].update(last_30=[['10:12', 99], ['10:14', 100], ['10:15', 101]]),
        lambda x: x['index_intraday']['markets']['KOSPI'].update(last_30=[['10:13', 99], ['10:15', 101], ['10:14', 100]]),
        lambda x: x['index_intraday']['markets']['KOSPI'].update(last_30=[['10:13', 99], ['10:14', 101], ['10:15', 100]]),
        lambda x: x['index_intraday']['markets']['KOSPI'].update(last_30=[['10:13', 99], ['10:14', True], ['10:15', 101]]),
        lambda x: x['index_intraday']['markets']['KOSPI'].update(as_of='10:14'),
    ):
        data = copy.deepcopy(sample())
        mutate(data)
        assert not market_recovered({}, '코스피', NOW, snapshot=data)


def test_forming_or_future_minutes_are_not_used():
    data = sample()
    data['index_intraday']['markets']['KOSPI']['last_30'].append(['10:16', 200])
    assert not market_recovered({}, '코스피', NOW, snapshot=data)


def test_toss_next_minute_bar_does_not_hide_earlier_completed_recovery():
    data = sample()
    market = data['index_intraday']['markets']['KOSPI']
    market.update(as_of='10:16', last_30=market['last_30'] + [['10:16', 10]])
    assert market_recovered({}, '코스피', NOW, snapshot=data)
    market.update(as_of='10:17', last_30=market['last_30'] + [['10:17', 200]])
    assert not market_recovered({}, '코스피', NOW, snapshot=data)
    data = sample()
    data['index_intraday']['markets']['KOSPI'].update(
        as_of='10:16', last_30=[['10:13', 101], ['10:14', 100], ['10:15', 99], ['10:16', 200]])
    assert not market_recovered({}, '코스피', NOW, snapshot=data)


def test_naive_now_and_missing_raw_snapshot_fail_closed():
    assert not market_recovered({}, '코스피', NOW.replace(tzinfo=None), snapshot=sample())
    assert not market_recovered({}, '코스피', NOW)


def test_bar_still_forming_when_snapshot_was_captured_stays_ineligible():
    captured = NOW.replace(minute=14, second=10)
    data = sample()
    data['time'] = captured.isoformat()
    data['index_intraday']['markets']['KOSPI'].update(
        as_of='10:14', last_30=[['10:12', 99], ['10:13', 100], ['10:14', 102]])
    assert not market_recovered({}, '코스피', NOW, snapshot=data)
