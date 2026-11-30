"""Small, point-in-time journal summary for selection and entry context."""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from sqlite_ro import database_revision, ro_connect

KST = ZoneInfo('Asia/Seoul')
ROUTES = {
    '관심종목 강도': 'watchlist_strength',
    'Jev 후보': 'jev',
    'new_listing': 'new_listing',
    '낙폭과대 선별 v2': 'oversold_v2',
}
MAX_BYTES = 512
MAX_DAYS = 10
_CACHE = OrderedDict()


def _number(value):
    return type(value) in (int, float) and abs(value) <= 1_000_000_000_000


def _summarize(rows):
    routes = {}
    risk = {}
    through = None
    for day, raw in rows:
        try:
            record = json.loads(raw)
            trips = record['books']['paper']['round_trips']
            if not isinstance(trips, list):
                continue
        except (ValueError, TypeError, KeyError):
            continue
        through = max(through or day, day)
        for trip in trips:
            if not isinstance(trip, dict) or not trip.get('close'):
                continue
            label = trip.get('entry_route')
            route = ROUTES.get(label) if isinstance(label, str) else None
            pnl, ret = trip.get('pnl'), trip.get('return_pct')
            if route is None or not _number(pnl):
                continue
            data = routes.setdefault(route, {'n': 0, 'wins': 0, 'gross_pnl_krw': 0, 'ret_n': 0, '_returns': 0})
            data['n'] += 1
            data['wins'] += pnl > 0
            data['gross_pnl_krw'] += pnl
            if _number(ret):
                data['ret_n'] += 1
                data['_returns'] += ret
            if route == 'watchlist_strength':
                exit_reason = trip.get('exit')
                if isinstance(exit_reason, str) and exit_reason.strip() and exit_reason != '기록 없음':
                    risk['exit_n'] = risk.get('exit_n', 0) + 1
                    risk['stop_loss_n'] = risk.get('stop_loss_n', 0) + (exit_reason in ('손절', 'stop_loss'))
                for key in ('mfe', 'mae'):
                    value = trip.get(f'{key}_pct')
                    if _number(value):
                        risk[f'{key}_n'] = risk.get(f'{key}_n', 0) + 1
                        risk[f'mean_{key}_pct'] = risk.get(f'mean_{key}_pct', 0) + value
    if not routes:
        return {}
    for data in routes.values():
        returns = data.pop('_returns')
        data['gross_pnl_krw'] = round(data['gross_pnl_krw'])
        if data['ret_n']:
            data['avg_return_pct'] = round(returns / data['ret_n'], 2)
    result = {'version': 1, 'through': through, 'routes': routes}
    if risk:
        for key in ('mfe', 'mae'):
            if samples := risk.get(f'{key}_n'):
                risk[f'mean_{key}_pct'] = round(risk[f'mean_{key}_pct'] / samples, 2)
        routes['watchlist_strength']['risk'] = risk
    if len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) > MAX_BYTES:
        for data in routes.values():
            data.pop('avg_return_pct', None)
            data.pop('ret_n', None)
    if len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) > MAX_BYTES:
        routes.get('watchlist_strength', {}).pop('risk', None)
    return result


def brief(now=None, db=None):
    """Summarize at most ten previously published sessions without network access."""
    if now is None:
        now = datetime.now(KST)
    if not isinstance(now, datetime) or now.utcoffset() is None:
        return {}
    now = now.astimezone(KST)
    if db is None:
        from trading_journal import DB
        db = DB
    path = Path(db).resolve()
    try:
        revision = database_revision(path)
    except OSError:
        return {}
    if revision[0] is None:
        return {}
    key = (str(path), now.date(), revision)
    cached = _CACHE.get(key)
    if cached and cached[0] <= now and (cached[1] is None or now < cached[1]):
        _CACHE.move_to_end(key)
        return json.loads(cached[2])
    try:
        with ro_connect(path, timeout=.1) as conn:
            rows = conn.execute('SELECT day, data, updated FROM days WHERE day < ? ORDER BY day DESC LIMIT ?',
                                (now.date().isoformat(), MAX_DAYS)).fetchall()
        ready, future = [], []
        for day, raw, stamp in rows:
            try:
                at = datetime.fromisoformat(stamp)
            except (TypeError, ValueError):
                continue
            if at.utcoffset() is None:
                continue
            if at > now:
                future.append(at)
            else:
                ready.append((day, raw))
        result = _summarize(ready)
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return {}
    packed = json.dumps(result, ensure_ascii=False, separators=(',', ':'))
    _CACHE[key] = (now, min(future, default=None), packed)
    _CACHE.move_to_end(key)
    while len(_CACHE) > 8:
        _CACHE.popitem(last=False)
    return result
