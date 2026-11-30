"""Verified NH external flows for account performance, in integer hundredths of KRW."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from live_fills import KST
from sqlite_ro import ro_connect
from src import file_lock
from src.tools.private_db import private_file

DB = 'cash-flow.sqlite3'
REFRESH_SECONDS = 300
RETRY_SECONDS = 60
SYNC_IN_PROGRESS = '다른 화면에서 입출금 확인 중'
DAY = timedelta(days=1)
INFLOWS = {'입금', '현금입금', '이체입금', '타행입금', '은행이체입금', '계좌이체입금', '전자금융입금'}
OUTFLOWS = {'출금', '현금출금', '이체출금', '타행출금', '은행이체출금', '계좌이체출금', '전자금융출금'}
INVESTMENT = {'배당금입금', '배당금', '이자', '이자입금', '수수료', '제세금', '매매대금결제', '매수결제', '매도결제'}
SCHEMA = """
CREATE TABLE IF NOT EXISTS cash_flow_day (
    account TEXT NOT NULL, day TEXT NOT NULL, deposits INTEGER NOT NULL, withdrawals INTEGER NOT NULL,
    PRIMARY KEY(account, day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cash_flow_sync (
    account TEXT PRIMARY KEY, anchor TEXT NOT NULL, verified_through TEXT NOT NULL,
    checked TEXT, attempted TEXT NOT NULL, problem TEXT, observed TEXT
) WITHOUT ROWID;
"""


@dataclass(frozen=True)
class Adjustment:
    net: float
    today_net: float
    today_has_flows: bool
    recent_day: str | None
    recent_net: float | None
    checked: str


def anchor_of(record):
    try:
        return date.fromisoformat(record.get('principal_as_of') or '')
    except (TypeError, ValueError):
        return None


def _daily(start, end, payload):
    if not isinstance(payload, tuple) or len(payload) != 2 or any(not isinstance(rows, list) for rows in payload):
        raise ValueError('입출금 조회 결과 확인 필요')
    days = {start + i * DAY: [0, 0] for i in range((end - start).days + 1)}
    for direction, rows in enumerate(payload):
        for row in rows:
            raw_day = row['trd_dt']
            if not isinstance(raw_day, str) or len(raw_day) != 8 or not raw_day.isascii() or not raw_day.isdigit():
                raise ValueError('거래일 확인 필요')
            day = datetime.strptime(raw_day, '%Y%m%d').date()
            if day not in days:
                raise ValueError('조회 범위 밖의 거래일')
            kind = ''.join(row['act_trd_tp_nm'].split())
            if kind in INVESTMENT:
                continue
            if kind not in (INFLOWS, OUTFLOWS)[direction]:
                raise ValueError('미확인 입출금 유형')
            amount = Decimal(str(row['trd_amt']))
            if not amount.is_finite() or (direction == 0 and amount < 0):
                raise ValueError('입출금 방향 확인 필요')
            cents = abs(amount) * 100
            if cents != cents.to_integral_value() or cents >= 10**17:
                raise ValueError('입출금 금액 확인 필요')
            days[day][direction] += int(cents)
    return days


def _state(db, key):
    return db.execute('SELECT anchor, verified_through, checked, attempted, problem, observed FROM cash_flow_sync WHERE account=?',
                      (key,)).fetchone()


def sync(root, key, anchor, now, fetch, *, observe, force=False, clock=None):
    """Fetch one bounded range and atomically replace all its complete daily totals."""
    if anchor >= now.date():
        return '원금 기준일은 전일 이전으로 설정하세요'
    path = Path(root) / DB
    try:
        with path.with_suffix('.lock').open('a', encoding='utf-8') as lock:
            file_lock.lock(lock, blocking=False)
            private_file(path)
            with closing(sqlite3.connect(path)) as db:
                db.executescript(SCHEMA)
                state = _state(db, key)
                same_anchor = state and state[0] == anchor.isoformat()
                if same_anchor:
                    age = (now - datetime.fromisoformat(state[3])).total_seconds()
                    pending_history = state[1] < now.date().isoformat()
                    interval = RETRY_SECONDS if state[4] or force or pending_history else REFRESH_SECONDS
                    if age < interval:
                        return state[4]
                through = date.fromisoformat(state[1]) if same_anchor else anchor
                start = max(anchor + DAY, through - 6 * DAY)
                end = min(now.date(), start + 30 * DAY)
                observed = None
                try:
                    days = _daily(start, end, fetch(start, end))
                    if end == now.date():
                        observed = observe()
                        confirmation = _daily(end, end, fetch(end, end))
                        if confirmation[end] != days[end] or observed.date() != end:
                            raise ValueError('잔고 조회 중 입출금 변동')
                except (ValueError, KeyError, TypeError, InvalidOperation, OverflowError):
                    problem = '입출금 유형 또는 응답 확인 필요'
                except Exception:
                    problem = 'NH 입출금 조회 실패'
                else:
                    problem = None
                finished = (clock() if clock else now).isoformat()
                with db:
                    if not problem:
                        db.executemany(
                            'INSERT INTO cash_flow_day VALUES (?, ?, ?, ?) '
                            'ON CONFLICT(account, day) DO UPDATE SET '
                            'deposits=excluded.deposits, withdrawals=excluded.withdrawals '
                            'WHERE cash_flow_day.deposits <> excluded.deposits '
                            'OR cash_flow_day.withdrawals <> excluded.withdrawals',
                            ((key, day.isoformat(), *amounts) for day, amounts in days.items()),
                        )
                    checked = finished if not problem else (state[2] if same_anchor else None)
                    db.execute('INSERT OR REPLACE INTO cash_flow_sync VALUES (?, ?, ?, ?, ?, ?, ?)',
                               (key, anchor.isoformat(), (max(through, end) if not problem else through).isoformat(),
                                checked, finished, problem, observed.isoformat() if observed and not problem else None))
                return problem
    except BlockingIOError:
        return SYNC_IN_PROGRESS
    except (OSError, sqlite3.Error):
        return '입출금 조회 기록에 접근할 수 없습니다'


def adjustment(root, key, anchor, observed):
    """Only use cash flows verified for the balance's date and observation time."""
    observed = observed.astimezone(KST)
    end = observed.date().isoformat()
    try:
        with ro_connect(Path(root) / DB) as db:
            db.execute('BEGIN')
            state = _state(db, key)
            if not state or state[0] != anchor.isoformat() or state[1] < end or state[4] or not state[2]:
                return None
            if not state[5] or observed != datetime.fromisoformat(state[5]):
                return None
            net, count, today_in, today_out = db.execute(
                'SELECT COALESCE(SUM(deposits-withdrawals),0), COUNT(*), '
                'COALESCE(MAX(CASE WHEN day=? THEN deposits END),0), '
                'COALESCE(MAX(CASE WHEN day=? THEN withdrawals END),0) '
                'FROM cash_flow_day WHERE account=? AND day>? AND day<=?',
                (end, end, key, anchor.isoformat(), end),
            ).fetchone()
            if count != (observed.date() - anchor).days:
                return None
            recent = db.execute('SELECT day,deposits-withdrawals FROM cash_flow_day WHERE account=? '
                                'AND day>? AND day<=? AND (deposits<>0 OR withdrawals<>0) ORDER BY day DESC LIMIT 1',
                                (key, anchor.isoformat(), end)).fetchone()
    except sqlite3.Error:
        return None
    return Adjustment(net / 100, (today_in - today_out) / 100, bool(today_in or today_out),
                      recent[0] if recent else None, recent[1] / 100 if recent else None, state[2])
