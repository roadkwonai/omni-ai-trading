from datetime import datetime, timezone
from pathlib import Path

from dateutil.rrule import rrulestr

from schedule_codex_plan import KST, plan, rule_for
from schedules import _codex_calendar


def test_weekday_cron_keeps_korean_wall_clock():
    rule = rule_for('20 9-15 * * 1-5')
    monday = datetime(2026, 11, 30, tzinfo=KST)
    hits = rrulestr(rule, dtstart=monday)[:7]
    assert [(hit.hour, hit.minute) for hit in hits] == [(hour, 20) for hour in range(9, 16)]


def test_heartbeat_calendar_respects_partial_final_hour():
    rule = ('DTSTART:20261130T000000Z\nRRULE:FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR;'
            'BYHOUR=0,1;BYMINUTE=0,10,20;BYSETPOS=1,2,3,-3,-2;BYSECOND=0')
    calendar, label, _, times = _codex_calendar(rule, {}, {})
    assert times == [(9, 0), (9, 10), (9, 20), (10, 0), (10, 10)]
    assert '10:20' not in label
    assert [(hit.hour, hit.minute) for hit in (at.astimezone(KST) for at in list(calendar[:5]))] == times


def test_calendar_rules_match_the_app_utc_month_and_year_fields():
    start = datetime(2026, 11, 29, tzinfo=timezone.utc)
    for rule, expected in [
        (rule_for('10 17 1 * *'), datetime(2026, 12, 1, 17, 10, tzinfo=KST)),
        (rule_for('20 8 1 * *'), datetime(2026, 12, 1, 8, 20, tzinfo=KST)),
        (rule_for(None, '2026-11-30T15:40:00+09:00'), datetime(2026, 11, 30, 15, 40, tzinfo=KST)),
    ]:
        rendered = rrulestr(rule, dtstart=start)
        assert rendered[0].astimezone(KST) == expected
        calendar, label, _, _ = _codex_calendar(rule, {}, {'kind': 'cron', 'created_at': start.timestamp() * 1000})
        assert calendar[0].astimezone(KST) == expected
        assert f'{expected:%H:%M}' in label
        if 'COUNT=1' in rule:
            assert '한 번' in label
            assert len(list(rendered)) == 1


def test_plan_preserves_paused_status_and_excludes_expired_work(tmp_path):
    path = tmp_path / Path('ops/scheduled-tasks/example/SKILL.md')
    path.parent.mkdir(parents=True)
    path.write_text('portable instructions')
    rows = plan({
        'example': {'title': '예제', 'cron': '35 9 * * 1-5', 'enabled': False},
        'old': {'title': '종료', 'schedule': '2026-11-26T12:00:00+09:00'},
    }, tmp_path, datetime(2026, 11, 29, 12, tzinfo=KST))
    assert [row['status'] for row in rows] == ['PAUSED', 'expired']
    assert 'ops/scheduled-tasks/example/SKILL.md' in rows[0]['prompt']
