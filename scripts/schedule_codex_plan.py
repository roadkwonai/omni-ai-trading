"""Read a portable schedule manifest and preview a local Codex migration."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from schedules import KST, REPO, codex_migrations, cron_job
from state_sync import app_schedules, app_stores

TASKS = Path('ops/scheduled-tasks')
DAYS = ('MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU')
LIGHT = {'ndx-intraday-alert', 'trading-intraday-report', 'trading-close-report'}
LEGACY = {'premarket-analysis-daily': 'automation-2', 'intraday-audit-hourly': 'automation',
          'longterm-ops-audit-daily': 'automation-3', 'ndx-intraday-alert': '100-20'}
GUARD = (
    '이 작업은 이 저장소에서 독립 실행한다. AGENTS.md를 먼저 읽고 한국어와 Asia/Seoul 시각을 사용한다. '
    'Claude 전용 도구 이름은 같은 목적의 Codex 파일 읽기와 scripts/ro 실행으로 대체한다. '
    '승인이 필요하거나 자료를 읽지 못하면 이유를 남긴다. 주문·취소, 거래 실행기와 보호 설정 변경, 코드 반영, '
    '외부 메시지 전송은 하지 않는다. 결함은 재현 근거와 수정 제안으로 보고한다. '
    '검수된 보고서와 작업 지침에서 허용한 분석 기록만 저장한다. '
    '늦게 시작했으면 원래 대상 기간의 기록을 확인하고 같은 산출물을 중복으로 발행하지 않는다.'
)
NDX = (
    '저장소에서 `PYTHONPATH=agent:scripts .venv/bin/python scripts/ndx_intraday_alert.py`를 한 번 실행한다. '
    '한국시간 밤 22:20부터 다음 날 아침 07:55까지의 창에 속할 때만 조회한다. 스크립트의 미국 거래시간 판정과 중복 방지를 따른다. '
    '돌파가 확인되면 거래일과 시각, 저가, 낙폭을 이 실행 결과로만 보고한다. '
    '자료 실패는 미도달로 쓰지 않는다. 다른 채팅이나 외부 채널에는 보내지 않는다.'
)


def rule_for(cron, one_time=None):
    if one_time:
        at = datetime.fromisoformat(one_time).astimezone(timezone.utc)
        return (f'FREQ=YEARLY;BYMONTH={at.month};BYMONTHDAY={at.day};BYHOUR={at.hour};'
                f'BYMINUTE={at.minute};BYSECOND={at.second};COUNT=1')
    spec = cron_job(cron)
    hours, minutes = map(sorted, map(set, zip(*spec['times'])))
    rule = ['FREQ=DAILY']
    if spec['date']:
        month, day = spec['date']
        raise ValueError(f'{month:02}-{day:02}: 날짜 고정 cron은 연도를 명시한 일회성 시각으로 이식하세요.')
    elif spec['monthday'] is not None:
        if spec['days'] or min(hours) < 9 <= max(hours):
            raise ValueError('요일이나 UTC 날짜가 섞인 월간 cron은 따로 나누어 이식하세요.')
        day = spec['monthday']
        utc_hours = sorted((hour - 9) % 24 for hour in hours)
        if min(hours) < 9:
            day = day - 1 if day > 1 else -1
        hours = utc_hours
        rule = ['FREQ=MONTHLY', f'BYMONTHDAY={day}']
    if spec['days'] and len(spec['days']) != 7:
        rule.append('BYDAY=' + ','.join(DAYS[d] for d in sorted(spec['days'])))
    rule.extend(('BYHOUR=' + ','.join(map(str, hours)), 'BYMINUTE=' + ','.join(map(str, minutes)), 'BYSECOND=0'))
    return ';'.join(rule)


def plan(entries, root, now):
    rows = []
    for key, task in sorted(entries.items()):
        cron, at = task.get('cron'), task.get('schedule')
        if at and datetime.fromisoformat(at) <= now:
            rows.append({'source': key, 'status': 'expired', 'title': task['title'], 'at': at})
            continue
        relative = TASKS / key / 'SKILL.md'
        if not (root / relative).is_file() or not (cron or at):
            raise ValueError(f'{key}: 일정 또는 이식할 지침이 없습니다.')
        prompt = GUARD + f'\n\n작업별 지침은 {relative.as_posix()}의 본문을 읽는다. 이 메시지의 실행 범위를 우선한다.'
        if at:
            prompt += f'\n지정 시각은 {at}이다. 해당 한국 날짜의 예약 실행에서만 수행한다.'
        rule = rule_for(cron, at)
        if key == 'ndx-intraday-alert':
            rule = rule_for('0,10,20,30,40,50 0-7,22-23 * * 1-6')
            prompt = GUARD + '\n\n' + NDX
        rows.append({'source': key, 'legacy': LEGACY.get(key), 'name': task['title'],
                     'status': 'ACTIVE' if task.get('enabled', True) else 'PAUSED', 'rrule': rule,
                     'model': 'gpt-6.2-sol' if key in LIGHT else 'gpt-6.2-astra',
                     'reasoningEffort': 'low' if key in LIGHT else 'medium', 'prompt': prompt, 'at': at})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='read current Claude schedules instead of the backup')
    parser.add_argument('--reuse-registration', action='store_true', help='include known Codex IDs for the same installation')
    opts = parser.parse_args()
    if opts.live:
        entries, _ = app_schedules(app_stores())
        if entries is None:
            parser.error('현재 Claude 등록을 읽지 못했습니다.')
    else:
        folder = REPO / TASKS
        entries = {row['taskId']: row for row in json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))}
        for source, saved in codex_migrations().items():
            if source in entries:
                entries[source]['enabled'] = saved['status'] == 'ACTIVE'
    retired = {source for source, saved in codex_migrations().items() if saved.get('status') == 'RETIRED'}
    rows = plan({source: entry for source, entry in entries.items() if source not in retired}, REPO, datetime.now(KST))
    known = codex_migrations() if opts.reuse_registration else {}
    for row in rows:
        if row['status'] != 'expired':
            key = row['source']
            row['legacy'] = (known.get(key, {}).get('codex_id') or LEGACY.get(key)) if opts.reuse_registration else None
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
