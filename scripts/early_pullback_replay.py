"""Read-only replay of early ranking candidates and previously recorded completed bars."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from early_pullback import MAX_CANDIDATE_AGE
from sqlite_ro import ro_connect

KST = ZoneInfo('Asia/Seoul')
ROOT = Path.home() / '.vibe-trading/nhplug/shared-etf-paper'
DEFAULT_SYMBOLS = ('011070', '039490', '437730')


def _at(value):
    try:
        result = datetime.fromisoformat(value)
        return result.astimezone(KST) if result.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _result():
    return {'first_ranked': None, 'first_offered': None, 'first_selected': None, 'first_early_candidate': None,
            'first_valid_observation': None, 'submissions': [], 'fills': [], 'observations': []}


def _existing_quotes(timeline):
    quotes = defaultdict(list)
    for stored, kind, row in timeline:
        if kind == 'blocked_entry_quote' and row.get('quote_status') == 'observed' and row.get('market') == 'KRX':
            ask, quoted = row.get('ask_price'), _at(row.get('quote_time_kst'))
        elif kind == 'holding_quote':
            ask, clock = row.get('ask'), row.get('quote_time')
            quoted = _at(f'{stored.date().isoformat()}T{clock}+09:00') if isinstance(clock, str) and len(clock) == 8 else None
        elif kind == 'submitted' and row.get('source') in ('jev', 'watchlist_strength'):
            timing = row.get('entry_timing')
            if not isinstance(timing, dict):
                continue
            ask = timing.get('order_ask')
            quoted = _at(timing.get('quote_time_kst'))
            if quoted is None and isinstance(clock := timing.get('quote_time_kst'), str) and len(clock) == 8:
                quoted = _at(f'{stored.date().isoformat()}T{clock}+09:00')
        else:
            continue
        cycle, symbol = row.get('cycle_id'), row.get('symbol')
        if (type(ask) is int and 0 < ask < 10**12 and quoted is not None
                and quoted.date() == stored.date() and timedelta(0) <= stored - quoted <= timedelta(seconds=20)
                and isinstance(cycle, str) and cycle and isinstance(symbol, str)):
            quotes[cycle, symbol].append((quoted, ask, kind))
    return quotes


def replay(root, day, *, since=None, until=None, symbols=DEFAULT_SYMBOLS, include_selected=False, momentum=False):
    """Compare observed candidate data and recorded fills without inferring executable prices."""
    from early_candidate_scan import discover
    from early_pullback import evaluate

    day = date.fromisoformat(day) if isinstance(day, str) else day
    start = datetime.combine(day, time.min, KST)
    end = start + timedelta(days=1)
    since = since or start
    until = until or end
    if (not isinstance(since, datetime) or not isinstance(until, datetime) or since.utcoffset() is None
            or until.utcoffset() is None or not start <= since < until <= end):
        raise ValueError('interval must be ordered, timezone-aware and within the trading day')
    root = Path(root)
    results = defaultdict(_result, {code: _result() for code in symbols or ()})
    with ro_connect(root / 'market-research.sqlite3') as db:
        snapshots = db.execute("SELECT time,kind,payload FROM snapshots WHERE time>=? AND time<? "
                               "AND kind IN ('movers','watchlist','market_context') ORDER BY time,rowid",
                               (start.isoformat(), until.isoformat())).fetchall()
    with ro_connect(root / 'trading-ledger.sqlite3') as db:
        events = db.execute("SELECT time,event,data FROM events_v2 WHERE time>=? AND time<? "
                            "AND event IN ('market_context','entry_market_check','submitted','blocked_entry_quote','holding_quote') ORDER BY time,rowid",
                            (start.isoformat(), until.isoformat())).fetchall()
    with ro_connect(root / 'orders.sqlite3') as db:
        fills = db.execute('SELECT f.time,f.symbol,f.side,f.quantity,f.price,l.cycle_id '
                           'FROM fills f LEFT JOIN decision_order_links l ON l.order_id=f.order_id '
                           'WHERE f.time>=? AND f.time<? ORDER BY f.time,f.rowid',
                           (start.isoformat(), until.isoformat())).fetchall()
    timeline = []
    market_snapshots = {}
    for stamp, kind, raw in snapshots:
        if kind != 'market_context':
            continue
        at = _at(stamp)
        try:
            snapshot = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if at is not None and isinstance(snapshot, dict) and _at(snapshot.get('time')) == at:
            market_snapshots.setdefault(at.replace(second=0, microsecond=0), []).append((at, snapshot))
    for stamp, kind, raw in [*(row for row in snapshots if row[1] != 'market_context'), *events]:
        at = _at(stamp)
        if at is None or not start <= at < until:
            continue
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict):
            timeline.append((at, kind, payload))
    timeline.sort(key=lambda item: item[0])
    quotes = _existing_quotes(timeline)
    oldest = previous = None
    active = {}
    tracked = {}
    bar_history = defaultdict(dict)
    market = None
    rank_coverage = {'snapshots': 0, 'with_raw_scan_rows': 0}
    for at, kind, data in timeline:
        if kind == 'movers':
            captured = _at(data.get('time'))
            if captured is None or captured > at or captured.date() != day:
                continue
            for code, row in (data.get('rows') or {}).items():
                if (symbols is None or code in results) and isinstance(row, dict) and results[code]['first_ranked'] is None:
                    results[code]['first_ranked'] = {'time': at.isoformat(), 'price': row.get('price')}
            recorded = 'early_candidates' in data
            if recorded:
                entries = data['early_candidates']
                active = {}
                for code, candidate in entries.items() if isinstance(entries, dict) else ():
                    if not isinstance(candidate, dict):
                        continue
                    first, observed = _at(candidate.get('first_seen')), _at(candidate.get('observed_at'))
                    if first is not None and observed is not None and start <= first <= observed <= at:
                        active[code] = candidate
            elif previous is not None:
                active = discover(previous, data, market=market)
            for code, candidate in active.items():
                first = _at(candidate.get('first_seen'))
                retained = tracked.get(code)
                if first and (retained is None or at - retained[0] > MAX_CANDIDATE_AGE or first == retained[0]):
                    tracked[code] = (first, candidate)
                if (symbols is None or code in results) and results[code]['first_early_candidate'] is None:
                    results[code]['first_early_candidate'] = {**candidate, 'detected_at': at.isoformat(),
                                                              'provenance': 'recorded' if recorded else 'recomputed'}
            if momentum:
                from early_candidate_scan import discover_accelerating

                rank_coverage['snapshots'] += 1
                rank_coverage['with_raw_scan_rows'] += bool(data.get('early_scan_rows'))
                persisted = data.get('momentum_candidates')
                found = persisted if isinstance(persisted, dict) else discover_accelerating(oldest, previous, data, market)
                for code, candidate in found.items():
                    if not isinstance(candidate, dict):
                        continue
                    first, observed = _at(candidate.get('first_seen')), _at(candidate.get('observed_at'))
                    if (first is not None and observed is not None and start <= first <= observed <= at
                            and (symbols is None or code in results)):
                        results[code].setdefault('first_momentum_candidate', {**candidate, 'detected_at': at.isoformat(),
                                                                            'provenance': 'recorded' if found is persisted else 'recomputed'})
            oldest, previous = previous, {**data, 'early_candidates': active}
        elif kind == 'watchlist':
            if symbols is None:
                for code in data.get('stocks') or {}:
                    if code not in results:
                        results[code] = _result()
            for code, item in results.items():
                if code in (data.get('stocks') or {}) and item['first_offered'] is None:
                    item['first_offered'] = {'time': at.isoformat()}
                if code in (data.get('selected') or []) and item['first_selected'] is None:
                    item['first_selected'] = {'time': at.isoformat()}
        elif kind == 'submitted':
            item = results.get(data.get('symbol'))
            if item is not None and at >= since:
                item['submissions'].append({'time': at.isoformat(), 'source': data.get('source'),
                                            'cycle_id': data.get('cycle_id')})
        elif kind in ('market_context', 'entry_market_check'):
            tone = data.get('market_tone_v1') or {}
            reference = _at(tone.get('as_of')) if isinstance(tone, dict) else None
            matched = market_snapshots.get(reference.replace(second=0, microsecond=0), ()) if reference else ()
            matched = [item for item in matched if item[0] <= at]
            if len(matched) == 1:
                market = matched[0][1]
            if kind != 'market_context':
                continue
            for code, rows in (data.get('market_bars') or {}).items():
                if not isinstance(rows, list):
                    continue
                stamps = [row.get('bsop_time') if isinstance(row, dict) else None for row in rows]
                if stamps and all(isinstance(s, str) and len(s) == 6 and s.isdigit() for s in stamps):
                    history = bar_history[code]
                    oldest = min(stamps)
                    rows = rows + [history[s] for s in sorted(history, reverse=True) if s < oldest]
                    cutoff = (at - timedelta(minutes=1)).strftime('%H%M00')
                    for row in rows:
                        if row['bsop_time'] < cutoff and row.get('market', 'KRX') == 'KRX' and row.get('bsop_date', day.strftime('%Y%m%d')) == day.strftime('%Y%m%d'):
                            history[row['bsop_time']] = row
                    for stamp in sorted(history, reverse=True)[30:]:
                        del history[stamp]
                if at < since:
                    continue
                if code not in results or code not in tracked or not isinstance(rows, list):
                    continue
                first, candidate = tracked[code]
                if at - first > MAX_CANDIDATE_AGE:
                    del tracked[code]
                    continue
                cycle = data.get('cycle_id')
                matches = quotes.get((cycle, code), ()) if isinstance(cycle, str) else ()
                matching = [(quoted, ask, origin) for quoted, ask, origin in matches
                            if (data.get('context') == 'holding' and timedelta(0) <= at - quoted <= timedelta(seconds=10)
                                if origin == 'holding_quote' else timedelta(0) <= quoted - at <= timedelta(seconds=15))]
                quoted, ask, origin = matching[0] if len(matching) == 1 else (None, None, None)
                observed = max(at, quoted) if quoted else at
                verdict = evaluate(candidate, rows, observed, ask=ask, observation_only=True)
                sample = {'time': observed.isoformat(), 'ask': ask, 'quote_at': quoted.isoformat() if quoted else None,
                          'first_seen': candidate.get('first_seen'), 'first_price': candidate.get('first_price'),
                          'quote_source': origin, 'execution': 'observed_quote' if ask else 'ask_unavailable', **verdict}
                results[code]['observations'].append(sample)
                if ask and verdict['status'] == 'ready' and results[code]['first_valid_observation'] is None:
                    results[code]['first_valid_observation'] = sample
    for stamp, code, side, quantity, price, cycle in fills:
        at = _at(stamp)
        if code in results and at is not None and at >= since:
            results[code]['fills'].append({'time': at.isoformat(), 'side': side, 'quantity': quantity,
                                           'price': price, 'cycle_id': cycle})
    if symbols is None:
        results = {code: item for code, item in results.items()
                   if item['first_early_candidate'] or (include_selected and (item['first_selected'] or item['fills']))
                   or item.get('first_momentum_candidate')}
    return {'day': day.isoformat(), 'since': since.isoformat(), 'until': until.isoformat(),
            'orders_placed': False, 'symbols': results,
            **({'momentum_rank_coverage': rank_coverage} if momentum else {}),
            'limitations': ['only archived ranking rows and recorded bars are considered',
                            'market snapshots require a prior matching recorded market observation',
                            'same-cycle archived asks are observations only; no simulated fills']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--day', required=True, type=date.fromisoformat)
    parser.add_argument('--since', help='inclusive timezone-aware timestamp')
    parser.add_argument('--until', help='exclusive timezone-aware timestamp')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--all-candidates', action='store_true')
    args = parser.parse_args()
    since = _at(args.since) if args.since else None
    until = _at(args.until) if args.until else None
    if (args.since and since is None) or (args.until and until is None):
        parser.error('interval timestamps must include a timezone')
    report = replay(args.root, args.day, since=since, until=until, symbols=None if args.all_candidates else DEFAULT_SYMBOLS)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
