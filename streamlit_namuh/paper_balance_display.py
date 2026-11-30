"""Display-only selection of account-verified paper balance snapshots."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import sqlite3

from sqlite_ro import ro_connect

MAX_AGE_SECONDS = 120
ACCOUNT_FIELDS = ('예수금', '주문가능금액', '총매입금액', '총평가금액', '총자산')
STALE_FIELDS = ('현재가', '평가금액', '평가손익', '수익률(%)')


def _revision(path):
    try:
        stat = path.stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    except OSError:
        return None


@lru_cache(maxsize=16)
def _identity(path, revision, wal_revision):
    with ro_connect(Path(path), timeout=.1) as db:
        row = db.execute("SELECT value FROM meta WHERE name='account_sha256'").fetchone()
        return row[0] if row else None


@lru_cache(maxsize=16)
def _runner_state(path, revision):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _time(value):
    try:
        observed = datetime.fromisoformat(value) if isinstance(value, str) else value
        return observed if isinstance(observed, datetime) and observed.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def balance_observed_at(snapshot):
    if not isinstance(snapshot, dict):
        return None
    return _time(snapshot.get('balance_confirmed_at') or snapshot.get('time'))


def _runner_valuation(holdings):
    if any(row['평가금액'] is None or row['평가손익'] is None for row in holdings):
        return None
    value = sum(row['평가금액'] for row in holdings)
    pnl = sum(row['평가손익'] for row in holdings)
    cost = sum(row['보유수량'] * row['평균매입가'] for row in holdings)
    if not all(math.isfinite(amount) for amount in (value, pnl, cost)):
        return None
    return {'평가금액': value, '평가손익': pnl, '수익률(%)': pnl / cost * 100 if cost else None}


def _runner_snapshot(root, account, now, *, after=None):
    if not isinstance(account, str) or len(account) != 11 or not account.isascii() or not account.isdigit():
        return None
    root = Path(root)
    state_path = root / 'account-state.json'
    state_revision = _revision(state_path)
    if state_revision is None:
        return None
    data = _runner_state(str(state_path), state_revision)
    observed = _time(data.get('time')) if data else None
    holdings = data.get('holdings') if data else None
    if (not observed or observed > now or (after is not None and observed <= after)
            or observed.astimezone(now.tzinfo).date() != now.date() or not isinstance(holdings, dict)):
        return None
    db = root / 'orders.sqlite3'
    revision = _revision(db)
    if revision is None:
        return None
    try:
        identity = _identity(str(db), revision, _revision(Path(str(db) + '-wal')))
    except (OSError, sqlite3.Error):
        return None
    if identity != hashlib.sha256(account.encode('ascii')).hexdigest():
        return None
    if 'account_sha256' in data and data['account_sha256'] != identity:
        return None
    result = []
    for code, row in holdings.items():
        if not isinstance(code, str) or not isinstance(row, dict):
            return None
        qty, average = row.get('rsdl_qty'), row.get('phs_pr')
        if (type(qty) not in (int, float) or not math.isfinite(qty) or qty <= 0 or int(qty) != qty
                or type(average) not in (int, float) or not math.isfinite(average) or average <= 0):
            return None
        fields = {'종목코드': code, '종목': row.get('iem_nm') or code, '보유수량': qty, '평균매입가': average}
        for source, label in (('now_pr', '현재가'), ('eal_pls_amt', '평가손익'), ('pft_rt', '수익률(%)')):
            value = row.get(source)
            fields[label] = (value if type(value) in (int, float) and math.isfinite(value)
                             and (source != 'now_pr' or value > 0) else None)
        fields['평가금액'] = qty * fields['현재가'] if fields['현재가'] is not None else None
        result.append(fields)
    return {'time': observed, 'balance_confirmed_at': observed, 'holdings': result,
            'orders': None, 'aggregate': _runner_valuation(result), 'account': dict.fromkeys(ACCOUNT_FIELDS),
            'display_source': 'runner'}


def _holding_basis(snapshot):
    return {row['종목코드']: (row.get('보유수량'), row.get('평균매입가'))
            for row in snapshot.get('holdings') or () if isinstance(row, dict) and '종목코드' in row}


def paper_display_snapshot(root, account, broker_snapshot, now):
    """Choose latest account-matched balance for display, retaining its original observation time."""
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError('timezone-aware now required')
    observed = balance_observed_at(broker_snapshot)
    broker = broker_snapshot if observed and observed <= now else None
    runner = _runner_snapshot(root, account, now, after=observed if broker else None)
    if (broker is not None and (now - observed).total_seconds() <= MAX_AGE_SECONDS
            and (runner is None or _holding_basis(broker) == _holding_basis(runner))):
        return broker
    if runner is not None:
        selected = runner
    elif broker:
        selected = {**broker, 'time': observed, 'display_source': 'last_confirmed'}
    else:
        return None
    stale = (now - selected['time']).total_seconds() > MAX_AGE_SECONDS
    selected = {**selected, 'display_stale': stale}
    if stale:
        selected.update(holdings=[{**row, **dict.fromkeys(STALE_FIELDS)} for row in selected.get('holdings', [])],
                        orders=None, aggregate=None, account=dict.fromkeys(ACCOUNT_FIELDS))
    return selected


def bind_paper_balance_session(state, identity):
    """Discard only account-bound state, including a request started for the previous account."""
    if state.get('etf_broker_identity') == identity:
        return
    for key in ('etf_broker_snapshot', 'etf_broker_error', 'etf_broker_attempt', 'etf_broker_future'):
        state.pop(key, None)
    state['etf_broker_identity'] = identity
