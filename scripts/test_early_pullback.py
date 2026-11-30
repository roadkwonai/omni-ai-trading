from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from early_pullback import evaluate


KST = ZoneInfo('Asia/Seoul')
NOW = datetime(2026, 11, 30, 10, 6, 30, tzinfo=KST)
CANDIDATE = {'first_seen': '2026-11-30T10:00:10+09:00',
             'observed_at': '2026-11-30T10:05:00+09:00', 'first_price': 1000}


def row(minute, high, low, close):
    return {'bsop_time': f'10{minute:02d}00', 'stck_oprc': close, 'stck_hgpr': high,
            'stck_lwpr': low, 'stck_prpr': close, 'vol': 100}


@pytest.fixture
def bars():
    return [row(4, 1022, 1013, 1020), row(3, 1017, 1012, 1014),
            row(2, 1020, 1007, 1015), row(1, 1010, 1001, 1008)]


def test_first_recovery_after_early_observation_is_ready(bars):
    result = evaluate(CANDIDATE, bars, NOW, ask=1020)
    assert result['status'] == 'ready'
    assert result['trigger_price'] == 1020
    assert result['bar_at'] == '2026-11-30T10:04:00+09:00'


def test_observation_keeps_flat_zero_volume_minute_without_using_it_as_recovery(bars):
    bars[2] = {**row(2, 1010, 1010, 1010), 'vol': '0'}
    assert evaluate(CANDIDATE, bars, NOW, observation_only=True)['reason'] == 'recovery_unconfirmed'
    assert evaluate(CANDIDATE, bars, NOW)['reason'] == 'bars_invalid'
    bars[2]['stck_hgpr'] = 1011
    assert evaluate(CANDIDATE, bars, NOW, observation_only=True)['reason'] == 'bars_invalid'


@pytest.mark.parametrize('change', [
    lambda rows: rows.pop(1),
    lambda rows: rows.append(rows[-1]),
    lambda rows: rows[1].update(bsop_date='20261127'),
    lambda rows: rows[1].update(market='NXT'),
    lambda rows: rows[1].update(stck_lwpr=float('nan')),
    lambda rows: rows[1].update(stck_hgpr=1000),
])
def test_invalid_or_nonconsecutive_history_never_enters(bars, change):
    change(bars)
    assert evaluate(CANDIDATE, bars, NOW)['status'] != 'ready'


def test_open_current_or_previous_bar_is_never_complete(bars):
    bars.insert(0, row(5, 1040, 1030, 1035))
    result = evaluate(CANDIDATE, bars, NOW)
    assert result['status'] == 'ready'
    assert result['trigger_price'] == 1020
    bars.insert(0, row(7, 1040, 1030, 1035))
    assert evaluate(CANDIDATE, bars, NOW)['status'] == 'unknown'


def test_gap_between_observation_and_available_bars_cannot_prove_first_pullback(bars):
    bars.pop()
    assert evaluate(CANDIDATE, bars, NOW)['status'] == 'unknown'


def test_waits_for_first_post_detection_bar_to_be_usable(bars):
    early = NOW.replace(minute=2)
    candidate = {**CANDIDATE, 'observed_at': early.isoformat()}
    assert evaluate(candidate, [], early) == {'status': 'wait', 'reason': 'first_completed_bar_pending'}
    assert evaluate(candidate, [], early + timedelta(minutes=1))['reason'] == 'bars_unavailable'


def test_late_stale_future_and_wrong_day_candidates_fail_closed(bars):
    assert evaluate(CANDIDATE, bars, NOW + timedelta(minutes=20))['status'] == 'expired'
    assert evaluate({**CANDIDATE, 'observed_at': '2026-11-30T09:59:00+09:00'}, bars, NOW)['status'] == 'unknown'
    assert evaluate({**CANDIDATE, 'first_seen': '2026-11-29T10:00:10+09:00'}, bars, NOW)['status'] == 'unknown'
    assert evaluate({**CANDIDATE, 'observed_at': '2026-11-30T10:07:00+09:00'}, bars, NOW)['status'] == 'unknown'


def test_decline_weak_recovery_or_extended_ask_do_not_enter(bars):
    below_peak = [dict(r) for r in bars]
    below_peak[0].update(stck_prpr=1016, stck_oprc=1016)
    assert evaluate(CANDIDATE, below_peak, NOW)['status'] == 'wait'
    assert evaluate(CANDIDATE, bars, NOW, ask=1040)['status'] == 'wait'
    assert evaluate(CANDIDATE, bars, NOW, ask=0)['status'] == 'unknown'


def test_incomplete_evidence_has_no_order_price(bars):
    result = evaluate(CANDIDATE, bars[1:], NOW)
    assert result['status'] in ('unknown', 'wait')
    assert 'trigger_price' not in result


def test_a_second_recovery_does_not_reuse_the_first_signal(bars):
    later = [row(6, 1024, 1013, 1021), row(5, 1022, 1012, 1015), *bars]
    result = evaluate(CANDIDATE, later, NOW.replace(minute=8), ask=1021)
    assert (result['status'], result['reason'], result['bar_at']) == ('expired', 'first_recovery_passed', '2026-11-30T10:04:00+09:00')


def test_deep_decline_and_old_snapshot_end_the_opportunity(bars):
    deep = [dict(row_) for row_ in bars]
    deep[1]['stck_lwpr'] = 995
    assert evaluate(CANDIDATE, deep, NOW)['reason'] == 'pullback_too_deep'
    stale = {**CANDIDATE, 'observed_at': CANDIDATE['first_seen']}
    assert evaluate(stale, bars, NOW.replace(minute=9))['status'] == 'expired'


def test_unvalidated_time_and_market_are_never_ready(bars):
    assert evaluate(CANDIDATE, bars, NOW.replace(tzinfo=None))['status'] == 'unknown'
    assert evaluate({**CANDIDATE, 'first_seen': '2026-11-30T10:00:10'}, bars, NOW)['status'] == 'unknown'
    assert evaluate({**CANDIDATE, 'first_price': True}, bars, NOW)['status'] == 'unknown'


def test_recovery_and_ask_cannot_chase_more_than_two_percent_from_first_observation(bars):
    assert evaluate(CANDIDATE, bars, NOW, ask=1021)['reason'] == 'anchor_extension'
    assert evaluate(CANDIDATE, bars, NOW, ask=1020)['status'] == 'ready'
    extended = [dict(row_) for row_ in bars]
    extended[0].update(stck_prpr=1021, stck_oprc=1021)
    assert evaluate(CANDIDATE, extended, NOW)['reason'] == 'anchor_extension'
