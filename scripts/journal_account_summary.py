"""Read-only, date-specific account totals for a trading journal."""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from live_fills import plausible
from sqlite_ro import ro_connect

KST = ZoneInfo('Asia/Seoul')


def _revision(path):
    try:
        stat = Path(path).stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns
    except OSError:
        return None


@lru_cache(maxsize=32)
def _snapshots(path, revision):
    rows = []
    try:
        with Path(path).open(encoding='utf-8') as source:
            for line in source:
                try:
                    row = json.loads(line)
                    stamp = datetime.fromisoformat(row['time'])
                    stamp = stamp.astimezone(KST) if stamp.tzinfo else stamp.replace(tzinfo=KST)
                    if plausible(row) and math.isfinite(row['total_assets']):
                        rows.append((stamp, row))
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
    except OSError:
        pass
    return tuple(sorted(rows, key=lambda item: item[0]))


def _snapshot(path, day):
    rows = _snapshots(str(path), _revision(path))
    return next(((stamp, row) for stamp, row in reversed(rows) if stamp.date() == day), None)


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _live_accounts(record):
    return tuple(key for key in (record.get('books') or {}) if key.startswith('live-'))


def _realized(record, keys):
    books = record.get('books') or {}
    if not keys or any(key not in books for key in keys):
        return None, None
    fills = [fill for key in keys for fill in books[key].get('fills', ())]
    sells = [fill for fill in fills if fill.get('side') == 'SELL']
    if any(_number(fill.get('pnl')) is None for fill in sells):
        return None, None
    profit = sum(fill['pnl'] for fill in sells)
    bought = sum(value for fill in fills if fill.get('side') == 'BUY'
                 if (value := _number(fill.get('amount'))) is not None and value > 0)
    buys = [fill for fill in fills if fill.get('side') == 'BUY']
    if any(_number(fill.get('amount')) is None for fill in buys):
        bought = 0
    return profit, (profit / bought * 100 if bought else None)


def _longterm_nav(runtime, day):
    path = Path(runtime) / 'vibe-longterm' / 'longterm.sqlite3'
    if not path.is_file():
        return None
    try:
        with ro_connect(path, timeout=.25) as conn:
            row = conn.execute("SELECT value FROM nav WHERE day = ? AND book = 'actual'", (day.isoformat(),)).fetchone()
            contribution = conn.execute("SELECT value FROM nav WHERE day = ? AND book = 'contributed'", (day.isoformat(),)).fetchone()
    except sqlite3.Error:
        return None
    if row is None or _number(row[0]) is None:
        return None
    return row[0], _number(contribution[0]) if contribution else None


@lru_cache(maxsize=16)
def _principal_changes(path, revision, wal_revision):
    try:
        with ro_connect(path, timeout=.25) as conn:
            rows = conn.execute("SELECT time, key, new FROM changes WHERE kind = 'accounts' AND key LIKE '%.principal_krw' ORDER BY time").fetchall()
    except sqlite3.Error:
        return ()
    values = []
    for stamp, key, raw in rows:
        try:
            at = datetime.fromisoformat(stamp)
            at = at.astimezone(KST) if at.tzinfo else at.replace(tzinfo=KST)
            values.append((at, key.removesuffix('.principal_krw'), _number(json.loads(raw)) if raw else None))
        except (TypeError, ValueError, OverflowError):
            continue
    return tuple(sorted(values, key=lambda row: row[0]))


def _principal(changes, account, observed):
    if not observed:
        return None
    return next((value for at, key, value in reversed(changes) if key == account and at <= observed), None)


def _balance_row(key, label, path, day, changes):
    stamp, snap = _snapshot(path, day) or (None, {})
    invested, evaluation = _number(snap.get('invested')), _number(snap.get('evaluation'))
    return {'key': key, 'label': label, 'assets': _number(snap.get('total_assets')),
            'stamp': stamp, 'invested': invested,
            'principal': _principal(changes, 'paper-shared' if key == 'paper' else key, stamp),
            'valuation': evaluation - invested if evaluation is not None and invested is not None else None}


def _principal_history(runtime):
    history = Path(runtime) / 'settings-history.sqlite3'
    return _principal_changes(str(history), _revision(history), _revision(str(history) + '-wal'))


def _group(rows, keys):
    selected = [row for row in rows if row['key'] in keys]
    found = [row for row in selected if row['assets'] is not None]
    assets = sum(row['assets'] for row in found) if found else None
    complete = len(found) == len(selected) and bool(selected)
    marked = [row for row in selected if row['valuation'] is not None and row['invested'] is not None]
    valuation = sum(row['valuation'] for row in marked) if len(marked) == len(selected) and selected else None
    invested = sum(row['invested'] for row in marked) if valuation is not None else None
    priced = [row for row in selected if row['assets'] is not None and row['principal'] is not None and row['principal'] > 0]
    principal = sum(row['principal'] for row in priced) if len(priced) == len(selected) and selected else None
    overall = assets - principal if complete and principal else None
    return {'assets': assets, 'found': len(found), 'expected': len(selected), 'complete': complete,
            'valuation': valuation, 'valuation_pct': valuation / invested * 100 if invested else None,
            'overall': overall, 'overall_pct': overall / principal * 100 if principal else None}


def live_summaries(record, *, runtime, keys):
    """Saved balances and results for the explicitly selected live books, including days without fills."""
    books = record.get('books') or {}
    selected = date.fromisoformat(record['day'])
    changes = _principal_history(runtime)
    runtime = Path(runtime)
    items = []
    for key in keys:
        if key not in books or not key.startswith('live-'):
            continue
        row = _balance_row(key, books[key].get('label') or key, runtime / f'live-balance-{key}.jsonl', selected, changes)
        totals = _group((row,), (key,))
        totals['realized'], totals['realized_pct'] = _realized(record, (key,))
        items.append((row, totals))
    return items


def live_asset_history(runtime, key, start, end):
    """Last valid saved total for each day in the inclusive range."""
    path = Path(runtime) / f'live-balance-{key}.jsonl'
    return {stamp.date(): row['total_assets'] for stamp, row in _snapshots(str(path), _revision(path))
            if start <= stamp.date() <= end}


@lru_cache(maxsize=8)
def _records(path, db_revision, wal_revision, day):
    try:
        with ro_connect(path, timeout=.25) as conn:
            rows = conn.execute("""SELECT day, data -> '$.system.trading_day', data -> '$.books'
                                   FROM days WHERE day < ? AND json_valid(data)
                                   ORDER BY day DESC LIMIT 180""", (day,)).fetchall()
    except sqlite3.Error:
        return ()
    result = []
    for key, trading, books in rows:
        try:
            result.append((date.fromisoformat(key), {'system': {'trading_day': json.loads(trading or 'null')},
                                                    'books': json.loads(books or '{}')}))
        except (ValueError, TypeError):
            continue
    return tuple(result)


def _streak(selected, keys, records):
    """Weekday gaps are unknown, so stop rather than infer exchange holidays."""
    if not keys:
        return None
    entries = dict(records)
    candidate = selected
    sign = count = 0
    total = 0
    for _ in range(180):
        if candidate.weekday() >= 5:
            candidate -= timedelta(days=1)
            continue
        row = entries.get(candidate)
        if row is None:
            break
        trading = (row.get('system') or {}).get('trading_day')
        if trading is False:
            candidate -= timedelta(days=1)
            continue
        if trading is not True:
            break
        value, _ = _realized(row, keys)
        if value is None or value == 0:
            break
        direction = 1 if value > 0 else -1
        if sign and sign != direction:
            break
        sign = direction
        count += 1
        total += value
        candidate -= timedelta(days=1)
    return {'days': count, 'direction': '수익' if sign > 0 else '손실', 'profit': total} if count else None


def collect(record, *, runtime, db):
    """No quotes or network calls. Only observations from the selected day are eligible."""
    runtime, db = Path(runtime), Path(db)
    selected = date.fromisoformat(record['day'])
    books = record.get('books') or {}
    live = _live_accounts(record)
    keys = (('paper', '모의 (Jev)', runtime / 'shared-etf-paper' / 'account-snapshots.jsonl'),) + tuple(
        (key, books[key].get('label') or key, runtime / f'live-balance-{key}.jsonl') for key in live
    )
    changes = _principal_history(runtime)
    rows = [_balance_row(key, label, path, selected, changes) for key, label, path in keys]
    if 'longterm' in books:
        nav = _longterm_nav(runtime, selected)
        rows.append({'key': 'longterm', 'label': books['longterm'].get('label') or '장기투자 가상',
                     'assets': nav[0] if nav else None, 'stamp': selected if nav else None,
                     'principal': 100_000_000 + nav[1] if nav and nav[1] is not None else None,
                     'invested': None, 'valuation': None})
    records = _records(str(db.resolve()), _revision(db), _revision(str(db) + '-wal'), selected.isoformat())
    # Use the caller's record for the selected day, even while the DB is unavailable or being refreshed.
    records = ((selected, record), *records)
    scopes = {'real': live, 'paper': ('paper',) if 'paper' in books else (), 'virtual': ('longterm',) if 'longterm' in books else ()}
    result = {}
    for name, scope in scopes.items():
        total = _group(rows, scope)
        total['realized'], total['realized_pct'] = _realized(record, scope)
        total['streak'] = _streak(selected, scope, records)
        result[name] = total
    return {'day': selected, 'rows': rows, 'scopes': result}
