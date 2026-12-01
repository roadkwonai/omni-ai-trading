from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pullback_entry_policy import evaluate_opening, evaluate_signal

KST = ZoneInfo('Asia/Seoul')
BASE = datetime(2026, 12, 1, 9, 0, tzinfo=KST)


def bar(minute, opening, high, low, close, volume=100, delay=0):
    end = BASE + timedelta(minutes=minute)
    return {'time': end.isoformat(), 'received_at': (end + timedelta(seconds=delay)).isoformat(),
            'open': opening, 'high': high, 'low': low, 'close': close, 'volume': volume}


def signal(bars, minute, ask, **kwargs):
    return evaluate_signal(bars, BASE + timedelta(minutes=minute, seconds=20), ask, 0.3, **kwargs)


def test_opening_zero_and_single_below_open_wait():
    now = BASE + timedelta(minutes=3)
    assert evaluate_opening(now, BASE, [], 11180, 11190)['reason'] == 'opening_no_bars'
    rows = [bar(1, 11190, 11630, 11100, 11220)]
    assert evaluate_opening(now, BASE, rows, 11180, 11190)['reason'] == 'opening_below_open'
    assert evaluate_opening(now, BASE, rows, 11200, 11190)['status'] == 'pass'
    assert evaluate_opening(BASE + timedelta(minutes=11), BASE, [bar(10, 11190, 11630, 11100, 11220)], 11180, 11190)['status'] == 'pass'


def test_recovery_checks_received_time_freshness_and_prices():
    bars = [bar(1, 100, 102, 95, 98), bar(2, 98, 105, 97, 103, 200)]
    assert signal(bars, 2, 103, kind='recovery', volume_mode='current')['status'] == 'pass'
    assert signal(bars, 2, 104, kind='recovery', volume_mode='current')['reason'] == 'quote_too_high'
    assert signal(bars, 5, 103, kind='recovery', volume_mode='current')['reason'] == 'bar_stale'
    bars[-1]['received_at'] = (BASE + timedelta(minutes=4)).isoformat()
    assert signal(bars, 2, 103, kind='recovery', volume_mode='current')['reason'] == 'data_unavailable'


def test_flat_and_breakout_and_market_comparison():
    bars = [bar(1,100,102,99,101), bar(2,101,103,100,102),
            bar(3,102,104,101,103), bar(4,103,106,102,105,150)]
    assert signal(bars, 4, 105, kind='flat', volume_mode='current')['status'] == 'pass'
    assert signal(bars, 4, 105, kind='breakout', volume_mode='current')['status'] == 'pass'
    assert evaluate_signal(bars, BASE + timedelta(minutes=4,seconds=20), 105, -0.1,
                           kind='breakout', volume_mode='current')['reason'] == 'market_not_strong'


def test_sanil_older_recovery_is_rechecked_on_new_closed_bar():
    old = [bar(2,123500,123900,123400,123800,886),
           bar(3,123800,124800,123800,124800,2319)]
    origin = signal(old, 3, 124700, kind='recovery', volume_mode='current')
    assert origin['status'] == 'pass'
    newer = old + [bar(4,124800,124800,124100,124700,741)]
    strict = signal(newer, 4, 124300, kind='recovery', volume_mode='current',
                    previous_signal=origin, invalidation='strict_close')
    level = signal(newer, 4, 124300, kind='recovery', volume_mode='current',
                   previous_signal=origin, invalidation='level_break')
    assert strict['reason'] == 'signal_close_weakened'
    assert level['status'] == 'pass'


def test_delayed_volume_confirmation_uses_new_bar_and_invalidates_lost_level():
    bars = [bar(1,100,102,95,98,100), bar(2,98,105,97,103,80)]
    assert signal(bars,2,103,kind='recovery',volume_mode='current')['reason'] == 'volume_not_recovered'
    waiting = signal(bars,2,103,kind='recovery',volume_mode='next')
    assert waiting['reason'] == 'volume_confirmation_pending'
    bars.append(bar(3,103,105,102,104,120))
    assert signal(bars,3,103,kind='recovery',volume_mode='next',previous_signal=waiting)['status'] == 'pass'
    bars[-1] = bar(3,103,104,99,101,120)
    assert signal(bars,3,101,kind='recovery',volume_mode='next',previous_signal=waiting,invalidation='level_break')['reason'] == 'signal_level_lost'


def test_invalid_data_and_unconfirmed_market_wait():
    bars = [bar(1,100,102,95,98),bar(2,98,105,97,103)]
    assert evaluate_signal(bars, BASE + timedelta(minutes=2,seconds=20),103,None,
                           kind='recovery',volume_mode='current')['reason'] == 'market_unavailable'
    bars[1]['volume'] = -1
    assert signal(bars,2,103,kind='recovery',volume_mode='current')['reason'] == 'data_unavailable'


def test_missing_or_naive_received_at_and_mismatched_dates_are_unavailable():
    bars = [bar(1,100,102,95,98),bar(2,98,105,97,103)]
    del bars[0]['received_at']
    assert signal(bars,2,103,kind='recovery',volume_mode='current')['status'] == 'unknown'
    bars[0]['received_at'] = '2026-12-01T09:01:00'
    assert signal(bars,2,103,kind='recovery',volume_mode='current')['status'] == 'unknown'
    bars[0]['received_at'] = '2026-11-30T09:01:00+09:00'
    bars[0]['time'] = '2026-11-30T09:01:00+09:00'
    assert signal(bars,2,103,kind='recovery',volume_mode='current')['status'] == 'unknown'


def test_prior_signal_unavailable_after_eviction_and_quote_below_recovery_level():
    bars = [bar(1,100,102,95,98),bar(2,98,105,97,103)]
    confirmed = signal(bars,2,103,kind='recovery',volume_mode='current')
    assert signal(bars,2,101,kind='recovery',volume_mode='current')['reason'] == 'quote_below_level'
    newer = [bar(3,103,105,102,104),bar(4,104,106,103,105)]
    assert signal(newer,4,105,kind='recovery',volume_mode='current',
                  previous_signal=confirmed)['reason'] == 'signal_unavailable'


def test_zero_volume_cannot_be_misclassified_as_recovered():
    bars = [bar(1,100,102,95,98,0),bar(2,98,105,97,103,0)]
    assert signal(bars,2,103,kind='recovery',volume_mode='current')['reason'] == 'volume_unavailable'


def test_delayed_volume_confirmation_rejects_intrabar_loss_of_signal_level():
    bars = [bar(1,100,102,95,98,100), bar(2,98,105,97,103,80)]
    waiting = signal(bars, 2, 103, kind='recovery', volume_mode='next')
    bars.append(bar(3,103,105,101,104,120))
    result = signal(bars, 3, 103, kind='recovery', volume_mode='next',
                    previous_signal=waiting, invalidation='level_break')
    assert result['reason'] == 'signal_level_lost'


def test_flat_signal_window_must_all_end_after_last_fill():
    bars = [bar(1,100,102,99,101), bar(2,101,103,100,102),
            bar(3,102,104,101,103), bar(4,103,106,102,105,150)]
    result = signal(bars, 4, 105, kind='flat', volume_mode='current', reference_time=bars[1]['time'])
    assert result['reason'] == 'signal_before_reference'


def test_delayed_signal_window_must_remain_after_reference():
    bars = [bar(1,100,102,95,98,100), bar(2,98,105,97,103,80)]
    waiting = signal(bars, 2, 103, kind='recovery', volume_mode='next')
    bars.extend([bar(3,103,105,102,104,120), bar(4,104,106,103,105,140)])
    result = signal(bars, 4, 103, kind='recovery', volume_mode='next',
                    previous_signal=waiting, reference_time=bars[1]['time'])
    assert result['reason'] == 'signal_before_reference'


def test_gap_outside_required_signal_window_does_not_reject_recovery():
    rows = [bar(1,100,102,95,98), bar(4,100,102,95,98),
            bar(5,98,105,97,103)]
    assert signal(rows, 5, 103, kind='recovery', volume_mode='current')['status'] == 'pass'
    rows[-1]['time'] = (BASE + timedelta(minutes=6)).isoformat()
    rows[-1]['received_at'] = rows[-1]['time']
    assert signal(rows, 6, 103, kind='recovery', volume_mode='current')['reason'] == 'bar_gap'
