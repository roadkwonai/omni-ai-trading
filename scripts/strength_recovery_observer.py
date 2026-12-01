"""Read-only observation of the candidate recovery rule against recorded live cycles."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlite_ro import ro_connect
from strength_entry_replay import recovery_review

KST = ZoneInfo('Asia/Seoul')
ROOT = Path.home() / '.vibe-trading/nhplug/shared-etf-paper'
EVENTS = ('strength_priority_review', 'v2_entry_gate', 'v2_execution_gate', 'watchlist_strength', 'submitted')


def recovery_quote(events, symbol):
    """Use only the executable first ask recorded with this symbol's recovery cycle."""
    for recorded_at, _, data in events:
        timing = data.get('entry_timing')
        if data.get('symbol') != symbol or not isinstance(timing, dict):
            continue
        ask, quantity = timing.get('order_ask'), timing.get('ask_qty')
        if type(ask) is not int or ask <= 0 or type(quantity) is not int or quantity <= 0:
            continue
        try:
            quoted = datetime.combine(recorded_at.date(), time.fromisoformat(timing['quote_time_kst']), KST)
        except (KeyError, TypeError, ValueError):
            continue
        if timedelta(0) <= recorded_at - quoted <= timedelta(seconds=30):
            return {'ask': ask, 'ask_qty': quantity, 'quote_time': quoted.isoformat()}
    return None


def observe(root, start, end):
    """Evaluate each recorded candidate at its observation time and link later same-cycle results."""
    if (not isinstance(start, datetime) or not isinstance(end, datetime)
            or start.utcoffset() is None or end.utcoffset() is None or start >= end):
        raise ValueError('an ordered, timezone-aware interval is required')
    start, end = start.astimezone(KST), end.astimezone(KST)
    warmup = max(start - timedelta(minutes=10), datetime.combine(start.date(), time.min, KST))
    with ro_connect(Path(root) / 'trading-ledger.sqlite3', timeout=.1) as db:
        rows = db.execute(
            "SELECT time,event,data FROM events_v2 WHERE time>=? AND time<? "
            "AND event IN (?,?,?,?,?) ORDER BY time,rowid",
            (warmup.isoformat(), end.isoformat(), *EVENTS)).fetchall()
    histories, cycles, observations = defaultdict(list), defaultdict(list), []
    for stamp, event, raw in rows:
        try:
            observed = datetime.fromisoformat(stamp)
            data = json.loads(raw)
            if observed.utcoffset() is None or not isinstance(data, dict):
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        observed = observed.astimezone(KST)
        if not warmup <= observed < end:
            continue
        cycle = data.get('cycle_id')
        if isinstance(cycle, str) and observed >= start:
            cycles[cycle].append((observed, event, data))
        symbol = data.get('symbol')
        if event != 'strength_priority_review' or not isinstance(symbol, str):
            continue
        history = histories[symbol]
        cutoff = observed - timedelta(minutes=10)
        history[:] = [row for row in history if datetime.fromisoformat(row['time']) >= cutoff]
        history.append({**data, 'time': stamp})
        if observed >= start:
            reason = data.get('why')
            shadow = ({'status': 'not_applicable', 'reason': 'already_held', 'observations': []}
                      if reason == 'held' else recovery_review(history, observed))
            observations.append({'time': stamp, 'cycle_id': cycle, 'symbol': symbol,
                                 'recorded_reason': reason, 'shadow': shadow})
    for item in observations:
        events = cycles.get(item['cycle_id'], ())
        at = datetime.fromisoformat(item['time'])
        relevant = [(stamp, event, data) for stamp, event, data in events if stamp >= at and (
            event == 'v2_entry_gate' or (data.get('symbol') == item['symbol'] and event in (
                'v2_execution_gate', 'watchlist_strength', 'submitted')))]
        item['recovery_quote'] = (recovery_quote(relevant, item['symbol'])
                                  if item['shadow']['status'] == 'permit' else None)
        actual = {'status': 'unavailable'}
        if relevant:
            recorded = [{'time': stamp.isoformat(), 'event': event, 'reason': data.get('reason'),
                         'choice': data.get('choice'), 'permitted': data.get('permitted'),
                         'source': data.get('source'),
                         'symbol_reason': (data.get('strength_reasons') or {}).get(item['symbol'])
                         if isinstance(data.get('strength_reasons'), dict) else None}
                        for stamp, event, data in relevant]
            reason = next((row['reason'] for row in reversed(recorded) if row['reason']), None)
            actual = {'status': 'recorded', 'reason': reason, 'events': recorded}
        item['actual'] = actual
    counts = Counter(item['shadow']['status'] for item in observations)
    return {'start': start.isoformat(), 'end': end.isoformat(), 'orders_placed': False,
            'summary': dict(counts), 'observations': observations}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--day', type=date.fromisoformat)
    group.add_argument('--since', help='timezone-aware ISO timestamp')
    parser.add_argument('--until', help='timezone-aware exclusive ISO timestamp')
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args()
    now = datetime.now(KST)
    start = datetime.combine(args.day, time.min, KST) if args.day else datetime.fromisoformat(args.since)
    end = datetime.fromisoformat(args.until) if args.until else min(now, datetime.combine(start.date() + timedelta(days=1), time.min, KST))
    print(json.dumps(observe(args.root, start, end), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
