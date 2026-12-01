"""Order-free closing and swing observation. The CLI reads archived market data."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from sqlite_ro import ro_connect

KST = ZoneInfo('Asia/Seoul')
VERSION = 'v1.1'
SYMBOLS = {'005930': 'KOSPI', '000660': 'KOSPI', '069500': 'KOSPI', '229200': 'KOSDAQ'}
ETFS = {'069500', '229200'}
KEY = ('day', 'mode', 'slot', 'route', 'version', 'symbol')
SCHEMA = """
CREATE TABLE IF NOT EXISTS closing_observations (
    day TEXT NOT NULL, mode TEXT NOT NULL CHECK (mode IN ('observe','replay')),
    slot TEXT NOT NULL, route TEXT NOT NULL, version TEXT NOT NULL, symbol TEXT NOT NULL,
    observed_at TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('ready','blocked','unknown')),
    selected INTEGER NOT NULL CHECK (selected IN (0,1)),
    reasons TEXT NOT NULL, evidence TEXT NOT NULL, evidence_digest TEXT NOT NULL,
    CHECK (selected = 0 OR (route = 'krx_entry' AND status = 'ready')),
    PRIMARY KEY (day, mode, slot, route, version, symbol)
) WITHOUT ROWID;
CREATE UNIQUE INDEX IF NOT EXISTS closing_one_entry
    ON closing_observations (day, mode, version) WHERE selected = 1;
CREATE TABLE IF NOT EXISTS closing_outcomes (
    day TEXT NOT NULL, mode TEXT NOT NULL, slot TEXT NOT NULL, route TEXT NOT NULL,
    version TEXT NOT NULL, symbol TEXT NOT NULL, exit_slot TEXT NOT NULL, cost_version TEXT NOT NULL,
    status TEXT NOT NULL, net_krw INTEGER, evidence TEXT NOT NULL,
    PRIMARY KEY (day, mode, slot, route, version, symbol, exit_slot, cost_version),
    FOREIGN KEY (day, mode, slot, route, version, symbol)
        REFERENCES closing_observations (day, mode, slot, route, version, symbol)
) WITHOUT ROWID;
"""


def timestamp(value):
    try:
        value = datetime.fromisoformat(value)
        return value.astimezone(KST) if value.utcoffset() is not None else None
    except (ValueError, TypeError):
        return None


def positive(value):
    return (type(value) is int and value > 0) or (type(value) is float and math.isfinite(value) and value > 0)


def fresh(traded, received, at, seconds):
    traded, received = timestamp(traded), timestamp(received)
    return bool(traded and received and traded.date() == at.date() and
                at - timedelta(seconds=seconds) <= traded <= received <= at)


def valid_quote(quote, symbol, session, at):
    return bool(isinstance(quote, dict) and quote.get('source') and quote.get('symbol') == symbol and
                quote.get('session') == session and
                fresh(quote.get('traded_at'), quote.get('received_at'), at, 15) and
                all(positive(quote.get(k)) for k in ('bid', 'ask')) and quote['bid'] <= quote['ask'] and
                all(type(quote.get(k)) is int and quote[k] >= 0 for k in ('bid_size', 'ask_size')))


def reference_close(row, symbol, at):
    if not row or row.get('symbol') != symbol or row.get('session') != 'KRX_CLOSE':
        return None
    received = timestamp(row.get('received_at'))
    from session_times import shifted
    if (row.get('kind') == 'official_close' and row.get('source') == 'KRX' and
            row.get('day') == str(at.date()) and received and
            received.date() == at.date() and shifted('15:30', at.date()) <= received.strftime('%H:%M')
            and received <= at and positive(row.get('price'))):
        return row['price']
    return None


def evaluate(checks, required):
    flags = [checks.get(key) for key in required]
    if any(flag is False for flag in flags):
        return 'blocked'
    return 'ready' if all(flag is True for flag in flags) else 'unknown'


def pick(rows):
    eligible = [r for r in rows if r['status'] == 'ready']
    best = min(eligible, key=lambda r: (-r['relative'], -r['value_ratio'], r['spread'], r['symbol']), default=None)
    return best['symbol'] if best else None


def outcome(entry, exit_quote, qty, costs, slippage):
    """A verified exit quote at the requested instant is required by the caller."""
    if (not positive(entry) or not exit_quote or not positive(exit_quote.get('bid')) or
            type(exit_quote.get('bid_size')) is not int or type(qty) is not int or qty < 1 or
            any(type(n) is not int or n < 0 for n in (costs, slippage))):
        return 'unknown', None
    available = exit_quote['bid_size']
    if available < qty:
        return ('partial' if available > 0 else 'unfilled'), None
    return 'simulated', round((exit_quote['bid'] - entry) * qty - costs - slippage)


def encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False)


def save(path, day, mode, rows, outcomes=(), *, version=VERSION):
    """The observation batch and supplied outcomes commit together. Replays are immutable."""
    day = date.fromisoformat(day).isoformat()
    if not isinstance(version, str) or not version.strip():
        raise ValueError('정책 버전이 필요합니다.')
    path = Path(path)
    with closing(sqlite3.connect(path, timeout=0.5)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript(SCHEMA)
        with db:
            db.execute('BEGIN IMMEDIATE')
            for row in rows:
                evidence = encode(row['evidence'])
                values = (day, mode, row['slot'], row['route'], version, row['symbol'], row['observed_at'],
                          row['status'], int(row.get('selected', False)), encode(row.get('reasons', [])),
                          evidence, hashlib.sha256(evidence.encode()).hexdigest())
                _immutable_insert(db, 'closing_observations', KEY, values)
            for result in outcomes:
                values = (day, mode, result['slot'], result['route'], version, result['symbol'],
                          result['exit_slot'], result['cost_version'], result['status'],
                          result['net_krw'], encode(result['evidence']))
                _immutable_insert(db, 'closing_outcomes', (*KEY, 'exit_slot', 'cost_version'), values)


def _immutable_insert(db, table, keys, values):
    selector = ' AND '.join(f'{key}=?' for key in keys)
    old = db.execute(f'SELECT * FROM {table} WHERE {selector}', values[:len(keys)]).fetchone()
    if old is None:
        db.execute(f'INSERT INTO {table} VALUES ({",".join("?" for _ in values)})', values)
    elif old != values:
        raise ValueError('record changed under the same policy version')


def read_report(path, day):
    """Read the selected day and its outcomes from the same SQLite snapshot."""
    if not Path(path).is_file():
        return [], []
    try:
        with ro_connect(path, timeout=0.5) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
            observations = db.execute('SELECT * FROM closing_observations WHERE day=? '
                                      'ORDER BY mode,slot,route,version,symbol', (day,)).fetchall()
            outcomes = db.execute('SELECT * FROM closing_outcomes WHERE day=? '
                                  'ORDER BY mode,slot,route,version,symbol,exit_slot,cost_version', (day,)).fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc) == 'no such table: closing_observations':
            return [], []
        raise
    return ([{**row, 'evidence': json.loads(row['evidence']), 'reasons': json.loads(row['reasons'])}
             for row in observations],
            [{**row, 'evidence': json.loads(row['evidence'])} for row in outcomes])


def query(path, sql, args=(), *, missing_table=False):
    if not Path(path).is_file():
        return []
    try:
        with ro_connect(path, timeout=0.5) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(sql, args)]
    except sqlite3.OperationalError as exc:
        if missing_table and str(exc).startswith('no such table:'):
            return []
        raise
