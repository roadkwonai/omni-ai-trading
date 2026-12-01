from datetime import datetime

from pullback_split import WEIGHTS, recovery, stage_quantity


def test_quantity_obeys_all_limits_and_never_rounds_up():
    kw = dict(ask_qty=30, cash_krw=800_000, risk_room_krw=10_000, stop_price=9_000)
    assert stage_quantity(1_000_000, 13, 10_000, 200_000, 150_000, **kw) == 10
    assert stage_quantity(1_000_000, 13, 200_000, 200_000, 150_000, **kw) == 0
    assert stage_quantity(1_000_000, 13, 10_000, 200_000, 150_000, **{**kw, 'ask_qty': None}) == 0
    assert sum(WEIGHTS['six']) == 100


def test_quantity_reserves_cost_and_slippage_in_loss():
    qty = stage_quantity(1_000_000, 100, 10_000, 1_000_000, 1_000_000,
                         ask_qty=100, cash_krw=1_000_000, risk_room_krw=10_000,
                         stop_price=9_000, fee_pct=0.2, slippage_pct=1.0)
    assert qty == 8


def test_recovery_requires_new_completed_dip_and_recovery():
    bars = [
        dict(time='2026-12-01T09:02:00+09:00', open=10000, high=10010, low=9900, close=9940),
        dict(time='2026-12-01T09:03:00+09:00', open=9940, high=10060, low=9920, close=10020),
    ]
    now = datetime.fromisoformat('2026-12-01T09:03:10+09:00')
    fill = datetime.fromisoformat('2026-12-01T09:01:00+09:00')
    assert recovery(bars, fill, 10000, now, 10020) == bars[-1]['time']
    assert recovery(bars, fill, 10000, now, 10100) is None
    assert recovery(bars, now, 10000, now, 10020) is None
    assert recovery(bars, fill, 10000, datetime.fromisoformat('2026-12-01T09:02:30+09:00'), 10020) is None
    assert recovery([bars[0], {**bars[1], 'low': 9890}], fill, 10000, now, 10020) is None


def test_invalid_limits_and_nonfinite_values_fail_closed():
    kw = dict(ask_qty=10, cash_krw=100_000, risk_room_krw=10_000, stop_price=9_000)
    for changes in ({'ask_qty': 1.5}, {'risk_room_krw': float('nan')}, {'stop_price': 10000},
                    {'cash_krw': -1}, {'fee_pct': -1}):
        assert stage_quantity(100_000, 35, 10_000, 100_000, 100_000, **{**kw, **changes}) == 0


def test_latest_bar_only_and_invalid_bar_data_do_not_trigger():
    fill = '2026-12-01T09:01:00+09:00'
    bars = [
        dict(time='2026-12-01T09:02:00+09:00', open=10000, high=10010, low=9900, close=9940),
        dict(time='2026-12-01T09:03:00+09:00', open=9940, high=10060, low=9920, close=10020),
        dict(time='2026-12-01T09:04:00+09:00', open=10020, high=10030, low=10000, close=10010),
    ]
    assert recovery(bars, fill, 10000, '2026-12-01T09:04:30+09:00', 10020) is None
    assert recovery(bars[:2], fill, 10000, '2026-12-01T09:03:30', 10020) is None
    assert recovery([bars[0], {**bars[1], 'high': 10000}], fill, 10000,
                    '2026-12-01T09:03:30+09:00', 10020) is None


def test_stale_or_nonconsecutive_bars_do_not_trigger():
    dip = dict(time='2026-12-01T09:02:00+09:00', open=10000, high=10010, low=9900, close=9940)
    rebound = dict(time='2026-12-01T09:03:00+09:00', open=9940, high=10060, low=9920, close=10020)
    fill = '2026-12-01T09:00:00+09:00'
    assert recovery([dip, rebound], fill, 10000, '2026-12-01T09:06:00+09:00', 10020) is None
    assert recovery([{**dip, 'time': '2026-12-01T09:01:00+09:00'}, rebound],
                    fill, 10000, '2026-12-01T09:03:30+09:00', 10020) is None


def test_plan_preview_falls_back_by_executable_whole_share_stages():
    from pullback_split import plan_preview

    assert plan_preview(840_000, 67_400, 840_000, 'six')['stages'] == 6
    assert plan_preview(840_000, 124_300, 840_000, 'six')['stages'] == 3
    assert plan_preview(840_000, 280_000, 840_000, 'six')['stages'] == 1
    assert plan_preview(840_000, 310_500, 840_000, 'six')['stages'] == 0
    assert plan_preview(840_000, 67_400, 50_000, 'six')['stages'] == 0
