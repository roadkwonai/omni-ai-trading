import unittest
from unittest.mock import patch

import restrictions
import restrictions_view as rv
from strategy_settings import DEFAULTS, LABELS, LIMITS, problems


class RestrictionTests(unittest.TestCase):
    def test_every_switch_is_a_valid_on_by_default_setting(self):
        for key in restrictions.SWITCHES:
            self.assertEqual((DEFAULTS[key], LIMITS[key]), (1, (0, 1)))
            self.assertIn(key, LABELS)
        for key in restrictions.VALUES:
            self.assertIn(key, DEFAULTS)
        self.assertEqual(rv.change_text('flatten_hhmm', 1500), '장 마감 정리 시각 15:00')
        self.assertEqual(rv.change_text('rising_check', 0), '최근 분봉 상승 확인 끔')
        self.assertEqual(problems({**DEFAULTS, 'reentry_guard': 0}), [])
        self.assertTrue(problems({**DEFAULTS, 'reentry_guard': 0.5}))
        switches = [r[4] for r in restrictions.RULES if r[3] == 'switch']
        self.assertEqual(sorted(switches), sorted(restrictions.SWITCHES))
        self.assertTrue(all(r[1] in restrictions.GROUPS for r in restrictions.RULES))

    def test_counts_read_entry_and_strength_reasons_of_the_day(self):
        events = [{'time': '2026-11-13T12:30:00', 'event': 'v2_entry_gate', 'permitted': False, 'reason': 'jev_wait',
                   'strength_reason': 'reentry_below_last_exit'},
                  {'time': '2026-11-13T12:31:00', 'event': 'v2_execution_gate', 'permitted': False, 'reason': 'order_guard_refused'},
                  {'time': '2026-11-13T12:32:00', 'event': 'v2_entry_gate', 'permitted': True, 'reason': 'entry_conditions_met'},
                  {'time': '2026-11-12T12:30:00', 'event': 'v2_entry_gate', 'permitted': False, 'reason': 'volume_not_rising'}]
        found = rv.counts(events, '2026-11-13')
        self.assertEqual((found['reentry'], found['order_guard'], found['volume']), (1, 1, 0))

    def test_value_text_and_live_rows(self):
        self.assertEqual(rv.value_text('volume', {'entry_volume_ratio': 0}), '꺼짐')
        self.assertEqual(rv.value_text('overnight', {'overnight_max_manwon': 300}), '300만 원')
        record = {'kind': 'live', 'budget': {'capital_krw': 1_000_000, 'daily_loss_krw': 20_000, 'order_price_max_krw': 10_000}}
        rows = restrictions.live_rules(record)
        self.assertEqual(rows[0]['지금 값'], '꺼짐(계획만 기록)')
        self.assertIn('운용금', [r['항목'] for r in rows])

    def test_quantity_limits_show_enabled_and_disabled(self):
        with patch('tunables.setting', side_effect=lambda key: {'paper_max_order_qty': 0, 'paper_max_total_qty': 1000}[key]):
            self.assertEqual(rv.value_text('qty', {}), '1회 제한 없음 · 전체 1,000주')


if __name__ == '__main__':
    unittest.main()


def test_reentry_study_reports_empty_stale_and_malformed(tmp_path):
    import json
    import os
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    now = datetime(2026, 11, 30, 10, 20, tzinfo=ZoneInfo('Asia/Seoul'))
    path = tmp_path / 'adaptive-reentry-2026-11-30.json'
    assert rv.load_reentry_study(tmp_path, '2026-11-30', now)['status'] == 'missing'
    path.write_text('{bad')
    assert rv.load_reentry_study(tmp_path, '2026-11-30', now)['status'] == 'invalid'
    path.write_text(json.dumps({'day': '2026-11-29', 'results': []}))
    assert rv.load_reentry_study(tmp_path, '2026-11-30', now)['status'] == 'invalid'
    path.write_text(json.dumps({'day': '2026-11-30', 'results': []}))
    os.utime(path, (now.timestamp(), now.timestamp()))
    assert rv.load_reentry_study(tmp_path, '2026-11-30', now)['status'] == 'empty'
    old = now - timedelta(minutes=66)
    os.utime(path, (old.timestamp(), old.timestamp()))
    assert rv.load_reentry_study(tmp_path, '2026-11-30', now)['status'] == 'stale'


def test_reentry_study_summarizes_unknown_separately_and_protects_candidate_fields():
    results = [{'symbol': '005930', 'time': '2026-11-30T09:30:00+09:00', 'policies': {
        'off': {'status': 'allowed', 'reason': 'price_floor_off', 'size_fraction': 1},
        'on': {'status': 'blocked', 'reason': 'below_exit', 'size_fraction': None},
        'adaptive': {'status': 'unknown', 'reason': 'missing_market', 'size_fraction': None},
    }}]
    summary, rows = rv.reentry_study_rows(results)
    assert summary == {'허용': 0, '차단': 0, '확인 불가': 1, '대상 아님': 0}
    assert rows[0]['종목'] == '005930'
    assert rows[0]['제한 끔'] == '허용'
    assert rows[0]['제한 켬'] == '차단'
    assert rows[0]['상황별'] == '확인 불가'
    assert rows[0]['상황별 사유'] == '시황 자료 부족'
    assert rows[0]['상황별 매수 크기'] == '미확인'


def _study_view():
    import restrictions_view
    restrictions_view.render_reentry_study('2026-11-30')


def test_reentry_study_view_shows_count_reason_and_no_controls():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from streamlit.testing.v1 import AppTest

    report = {'status': 'ok', 'updated_at': datetime(2026, 11, 30, 10, 20, tzinfo=ZoneInfo('Asia/Seoul')),
              'report': {'day': '2026-11-30', 'results': [
                  {'time': '2026-11-30T10:15:00+09:00', 'symbol': '005930', 'policies': {
                      'off': {'status': 'allowed'}, 'on': {'status': 'blocked'},
                      'adaptive': {'status': 'unknown', 'reason': 'missing_market'}}}]}}
    with patch.object(rv, 'load_reentry_study', return_value=report):
        view = AppTest.from_function(_study_view).run()
    assert not view.exception
    assert any('확인 불가 1건' in item.value for item in view.caption)
    assert view.dataframe[0].value.iloc[0]['상황별 사유'] == '시황 자료 부족'
    assert not view.button
