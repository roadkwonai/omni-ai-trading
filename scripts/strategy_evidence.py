"""Read the selected flow's recorded cases from one explicitly chosen ledger root."""
import json
import re
import sqlite3
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from etf_universe import CODE_PATTERN, SYMBOLS
from sqlite_ro import database_revision, ro_connect

KST = ZoneInfo('Asia/Seoul')
QUESTION = {'jev_shadow': 'candidate', 'jev_holding_decision': 'holding',
            'careful_reentry_review': 'reentry', 'oversold_signal': 'oversold'}
RECORD_LIMIT = 25


def local_time(stamp):
    try:
        value = datetime.fromisoformat(stamp)
        return value.astimezone(KST) if value.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


@lru_cache(maxsize=64)
def _recent(path, day, events, event_filter, revision):
    placeholders = ','.join('?' for _ in events)
    field, value = event_filter or (None, None)
    with ro_connect(path, timeout=0.25) as db:
        rows = db.execute(
            f"""SELECT rowid,time,event,data FROM events_v2 WHERE event IN ({placeholders}) AND time>=? AND time<?
            AND CASE WHEN json_valid(data) THEN json_type(data)='object'
                AND (? IS NULL OR json_extract(data,?)=?) ELSE 0 END
            ORDER BY time DESC, event, rowid DESC LIMIT ?""", (*events, day.isoformat(),
                   (day + timedelta(days=1)).isoformat(), field, f'$.{field}', value, RECORD_LIMIT))
        return tuple(_event(data, stamp, event, record_id)
                     for record_id, stamp, event, data in rows if (at := local_time(stamp)) and at.date() == day)


def _event(data, stamp, event, record_id):
    row = json.loads(data)
    symbol, cycle = row.get('symbol'), row.get('cycle_id')
    if not isinstance(symbol, str) or not re.fullmatch(CODE_PATTERN, symbol):
        row.pop('symbol', None)
    if not isinstance(cycle, str) or not cycle:
        row.pop('cycle_id', None)
    return {**row, 'time': stamp, 'event': event, 'record_id': record_id}


def recent(root, day, events, event_filter=None):
    if not events:
        return '이 화면에 연결된 사건 유형 없음', []
    path = (Path(root) / 'trading-ledger.sqlite3').resolve()
    try:
        revision = database_revision(path)
        if revision[0] is None:
            return '원장 없음', []
        rows = [dict(row) for row in _recent(path, day, tuple(events), event_filter, revision)]
    except (OSError, ValueError, sqlite3.Error):
        return '원장 읽기 실패', []
    return ('기록 확인' if rows else '이 거래일에 해당 기록 없음'), rows


def _model_input(root, day, row, at):
    question = QUESTION.get(row.get('event'))
    digest = row.get('input_digest') or row.get('jev_input_digest')
    if not question or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
        return None
    path = (root / 'market-research.sqlite3').resolve()
    revision = database_revision(path)
    symbol = row.get('symbol')
    if symbol is not None and (not isinstance(symbol, str) or not re.fullmatch(CODE_PATTERN, symbol)):
        return None
    stamp = _archived_input_time(path, digest, question, symbol, revision)
    recorded = local_time(stamp)
    response_at = local_time(row.get('model_response_time') or row.get('jev_response_time'))
    if not recorded or recorded.date() != day or recorded > at or (response_at and response_at > recorded):
        return None
    return {'time': stamp, 'question': question, 'digest': digest}


@lru_cache(maxsize=128)
def _archived_input_time(path, digest, question, symbol, revision):
    with ro_connect(path, timeout=0.25) as db:
        matches = db.execute('SELECT time,inputs FROM model_inputs WHERE digest=? AND engine=? AND question=? LIMIT 2',
                             (digest, 'jev', question)).fetchall()
    if len(matches) != 1:
        return None
    stamp, payload = matches[0]
    state = json.loads(payload)
    if question != 'candidate':
        if (state.get('state') or {}).get('position', {}).get('symbol') != symbol or not symbol:
            return None
    elif symbol:
        criteria = state.get('criteria') or {}
        if not isinstance(criteria, dict) or not any(SYMBOLS.get(key, key) == symbol for key in criteria):
            return None
    return stamp


def round_evidence(root, day, row):
    """IDs are scoped by root and date. Only verified intents with a matching order link can supply a fill."""
    root = Path(root)
    result = {'input': None, 'orders': [], 'input_status': '연결 미확인', 'order_status': '연결 미확인'}
    at = local_time(row.get('time'))
    if not at or at.date() != day:
        return result
    try:
        result['input'] = _model_input(root, day, row, at)
        if result['input']:
            result['input_status'] = '기록 확인'
    except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error):
        result['input_status'] = '입력 원장 확인 실패'
    symbol, cycle = row.get('symbol'), row.get('cycle_id')
    if not (isinstance(symbol, str) and re.fullmatch(CODE_PATTERN, symbol)
            and isinstance(cycle, str) and cycle):
        return result
    try:
        path = (root / 'orders.sqlite3').resolve()
        revision = database_revision(path)
        result['orders'] = [dict(item) for item in _paper_orders(path, day, symbol, cycle, revision)]
        if result['orders']:
            result['order_status'] = '기록 확인'
    except (OSError, sqlite3.Error):
        result['order_status'] = '주문 원장 확인 실패'
    return result


@lru_cache(maxsize=128)
def _paper_orders(path, day, symbol, cycle, revision):
    with ro_connect(path, timeout=0.25) as db:
        db.execute('BEGIN')
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT i.id AS order_id,i.side,i.qty,i.price,i.status,
                   f.quantity AS filled_qty,f.price AS filled_price,f.time AS filled_at
            FROM decision_order_links l JOIN intents i ON i.id=l.order_id
            LEFT JOIN fills f ON f.order_id=i.id AND f.symbol=i.symbol AND f.side=i.side
                AND f.time>=? AND f.time<?
            WHERE l.cycle_id=? AND i.day=? AND i.symbol=?
            ORDER BY i.id LIMIT ?""",
            (day.isoformat(), (day + timedelta(days=1)).isoformat(), cycle, day.strftime('%Y%m%d'),
             symbol, RECORD_LIMIT)).fetchall()
        cancels = None
        if rows and db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='cancels'").fetchone():
            ids = tuple(item['order_id'] for item in rows)
            placeholders = ','.join('?' for _ in ids)
            cancels = {item[0] for item in db.execute(
                f'SELECT order_id FROM cancels WHERE order_id IN ({placeholders})', ids)}
    orders = []
    for item in map(dict, rows):
        stamp = local_time(item['filled_at'])
        if not stamp or stamp.date() != day:
            item.update(filled_qty=None, filled_price=None, filled_at=None)
        item['cancel_requested'] = None if cancels is None else item['order_id'] in cancels
        orders.append(item)
    return tuple(orders)


def live_fills(root, account, day):
    """A confirmed-fill view scoped to one mirror account, with no inferred paper order link."""
    from live_fills import NAME

    path = (Path(root) / NAME).resolve()
    try:
        revision = database_revision(path)
        if revision[0] is None:
            return '원장 없음', []
        rows = [dict(row) for row in _live_fills(path, account, day, revision)]
    except (OSError, sqlite3.Error):
        return '원장 읽기 실패', []
    return ('기록 확인' if rows else '이 거래일에 해당 기록 없음'), rows


@lru_cache(maxsize=64)
def _live_fills(path, account, day, revision):
    with ro_connect(path, timeout=0.25) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""SELECT time,symbol,side,quantity,price FROM fills
            WHERE account=? AND day=? ORDER BY order_no DESC LIMIT ?""",
                          (account, day.strftime('%Y%m%d'), RECORD_LIMIT)).fetchall()
    return tuple({**dict(row), 'time': '시각 미확인' if 'T00:00:00' in row['time'] else row['time']}
                 for row in rows if (at := local_time(row['time'])) and at.date() == day)


def watchlist_snapshots(root, day, *, preopen_only=False):
    """Use the archive's kind/time index for a selected trading day."""
    path = (Path(root) / 'market-research.sqlite3').resolve()
    try:
        revision = database_revision(path)
        if revision[0] is None:
            return '원장 없음', []
        rows = [dict(row) for row in _watchlist_snapshots(path, day, preopen_only, revision)]
    except (OSError, ValueError, sqlite3.Error):
        return '원장 읽기 실패', []
    return ('기록 확인' if rows else '이 거래일에 해당 기록 없음'), rows


@lru_cache(maxsize=32)
def _watchlist_snapshots(path, day, preopen_only, revision):
    with ro_connect(path, timeout=0.25) as db:
        rows = db.execute("""
            SELECT time, json_extract(payload,'$.selected'), CASE
                WHEN json_type(payload,'$.preopen')='true' THEN '장전'
                WHEN json_type(payload,'$.preopen') IS NULL AND date(time,'+09:00')=?
                    AND time(time,'+09:00')>='08:50:00' AND time(time,'+09:00')<'09:00:00'
                    THEN '장전 추정 · 구버전'
                ELSE '장중' END AS period
            FROM snapshots WHERE kind='watchlist' AND time>=? AND time<?
                AND CASE WHEN json_valid(payload) THEN json_type(payload,'$.selected')='array' ELSE 0 END
                AND (?=0 OR period!='장중')
            ORDER BY time DESC LIMIT ?
        """, (day.isoformat(), day.isoformat(), (day + timedelta(days=1)).isoformat(),
              preopen_only, RECORD_LIMIT)).fetchall()
    return tuple({'선정 시각': stamp, '구간': period,
                  '선정 종목': ', '.join(code for code in json.loads(codes)
                                     if isinstance(code, str) and re.fullmatch(CODE_PATTERN, code))}
                 for stamp, codes, period in rows if (at := local_time(stamp)) and at.date() == day)
