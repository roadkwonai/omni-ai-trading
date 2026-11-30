"""Read-only comparison on recorded holding quotes. Never submits orders."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import json
import math
from pathlib import Path

from sqlite_ro import ro_connect

DEFAULT_DB = Path.home() / '.vibe-trading/nhplug/shared-etf-paper/trading-ledger.sqlite3'
STAGES = ('current', 'cap', 'split', 'reload')
LEVERAGED = {'122630', '233740', '494310'}
LIMITATION = ('Recorded holding bid/ask snapshots only. Entry is the first observed average and quantity; '
              'fills, prior peak, costs and quotes after the actual position closed are not reconstructed. '
              'No model, news, market regime, execution or order gates are replayed. '
              'Reload is disabled because its decision-time evidence is unavailable.')


def load_observations(path, start, end):
    with ro_connect(Path(path)) as db:
        rows = db.execute(
            "SELECT time, data FROM events_v2 WHERE event=? AND time>=? AND time<? ORDER BY time, rowid",
            ('holding_quote', start, end)).fetchall()
    observations = []
    for stamp, raw in rows:
        try:
            at = datetime.fromisoformat(stamp)
            row = json.loads(raw)
            bid, avg, qty, symbol = row['bid'], row['avg'], row['qty'], row['symbol']
            if (at.utcoffset() is None or not isinstance(symbol, str) or len(symbol) != 6
                    or type(qty) is not int or qty <= 0
                    or any(type(n) not in (int, float) or not math.isfinite(n) or n <= 0 for n in (bid, avg))):
                continue
            ask = row.get('ask')
            if type(ask) not in (int, float) or not math.isfinite(ask) or ask < bid:
                ask = None
            observations.append({'time': at.isoformat(), 'symbol': symbol, 'bid': bid,
                                 'avg': avg, 'qty': qty, 'ask': ask, 'cycle_id': row.get('cycle_id')})
        except (TypeError, KeyError, ValueError, AttributeError, OverflowError):
            continue
    return observations


def _same_observation_window(stamp, quote_time):
    try:
        delay = datetime.fromisoformat(stamp) - datetime.fromisoformat(quote_time)
        return timedelta(0) <= delay <= timedelta(seconds=60)
    except (TypeError, ValueError):
        return False


def threshold_coverage(path, start, end, observations):
    from profit_ladder import _at_pct

    crossings = {}
    for quote in observations:
        if quote['symbol'] in LEVERAGED:
            continue  # the experimental +4/+6 rule applies to ordinary trend only
        for threshold in (4, 6):
            if quote['bid'] >= _at_pct(quote['avg'], threshold):
                crossings.setdefault((quote['time'][:10], quote['symbol'], threshold), quote)
    if not crossings:
        return []
    with ro_connect(Path(path)) as db:
        decisions = db.execute(
            "SELECT time, event, data FROM events_v2 WHERE event IN (?,?) AND time>=? AND time<? ORDER BY event, time",
            ('jev_holding_decision', 'profit_ladder_evidence', start, end)).fetchall()
    by_cycle, evidence_by_cycle = {}, {}
    for stamp, event, raw in decisions:
        try:
            row = json.loads(raw)
            if not row.get('cycle_id') or not row.get('symbol'):
                continue
            key = (row['cycle_id'], row['symbol'])
            if event == 'profit_ladder_evidence':
                evidence_by_cycle.setdefault(key, row)
            elif row.get('choice') in ('HOLD', 'SELL'):
                by_cycle.setdefault(key, (stamp, row))
        except (TypeError, ValueError, AttributeError):
            continue
    coverage = []
    for (_, symbol, threshold), quote in crossings.items():
        decision = by_cycle.get((quote['cycle_id'], symbol))
        result = {'time': quote['time'], 'symbol': symbol, 'threshold_pct': threshold,
                  'bid': quote['bid'], 'average': quote['avg'], 'quantity': quote['qty'],
                  'strength_status': 'missing_synchronized_evidence'}
        evidence = evidence_by_cycle.get((quote['cycle_id'], symbol))
        if (evidence and evidence.get('threshold_pct') == threshold
                and _same_observation_window(evidence.get('observed_at'), quote['time'])):
            result['strength_status'] = evidence.get('status', 'unavailable')
            result['strength_reason'] = evidence.get('reason')
            result['evidence_at'] = evidence.get('observed_at')
        if decision and _same_observation_window(decision[0], quote['time']):
            stamp, row = decision
            result['holding_decision'] = {'time': stamp, 'choice': row['choice'],
                                          'has_input_digest': bool(row.get('input_digest'))}
        coverage.append(result)
    return coverage


def compare(observations, *, latest_segment=False, cost_bps=0, compare_defer=False, compare_runner=False):
    from profit_ladder import Policy, Position, Tick, apply_fill, decide

    stages = (*STAGES, 'defer') if compare_defer or compare_runner else STAGES
    if compare_runner:
        stages = (*stages, 'runner')
    groups = {}
    for row in observations:
        groups.setdefault((row['time'][:10], row['symbol']), []).append(row)
    results = []
    for (day, symbol), rows in groups.items():
        if latest_segment:
            last = rows[-1]
            start = len(rows) - 1
            while start > 0 and rows[start - 1]['qty'] == last['qty'] and rows[start - 1]['avg'] == last['avg']:
                start -= 1
            rows = rows[start:]
        first = rows[0]
        # Stop before the actual holdings changed; otherwise a different position would contaminate the comparison.
        segment = []
        for row in rows:
            if row['qty'] != first['qty'] or row['avg'] != first['avg']:
                break
            segment.append(row)
        if len(segment) < 2:
            continue
        profile = 'leveraged' if symbol in LEVERAGED else 'trend'
        for stage in stages:
            position = Position.open(first['avg'], first['qty'], cost_bps=cost_bps)
            policy = Policy.for_profile(profile, stage)
            actions = []
            for row in segment:
                evidence = ({'at': datetime.fromisoformat(row['time']).timestamp(), 'strength': row.get('strength')}
                            if stage in ('defer', 'runner') else {})
                action = decide(position, policy, Tick(bid=row['bid'], ask=row['ask'], reload_ready=False, **evidence))
                if action is not None:
                    apply_fill(position, action, action.quantity, row['bid'])
                    actions.append({'time': row['time'], 'side': action.side, 'reason': action.reason,
                                    'quantity': action.quantity, 'price': row['bid']})
                last_observed = row['bid']
                if position.quantity == 0:
                    break
            estimated_remaining = position.quantity * (last_observed * (1 - cost_bps / 10000) - position.average * (1 + cost_bps / 10000))
            results.append({'day': day, 'symbol': symbol, 'profile_assumption': profile, 'stage': stage,
                            'from': segment[0]['time'], 'until': segment[-1]['time'], 'quotes': len(segment),
                            'initial_quantity': first['qty'], 'initial_average': first['avg'],
                            'actions': actions, 'remaining': position.quantity,
                            'realized': round(position.realized, 2), 'last_bid': last_observed,
                            'estimated_unrealized': round(estimated_remaining, 2),
                            'estimated_total': round(position.realized + estimated_remaining, 2),
                            **({'second_deferral': position.second_deferral} if stage in ('defer', 'runner') else {}),
                            **({'runner_review': position.runner_review} if stage == 'runner' else {})})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DEFAULT_DB)
    parser.add_argument('--cost-bps', type=float, default=0, help='assumed fee per side in basis points')
    parser.add_argument('--compare-defer', action='store_true', help='include the strong second-sale deferral policy')
    parser.add_argument('--compare-runner', action='store_true', help='compare deferral with conditional 10% retention')
    parser.add_argument('--observe', action='store_true', help='compare recent recorded quotes without placing orders')
    parser.add_argument('--start', required=True, type=date.fromisoformat)
    parser.add_argument('--end', required=True, type=date.fromisoformat, help='inclusive trading date')
    args = parser.parse_args()
    if not math.isfinite(args.cost_bps) or not 0 <= args.cost_bps < 10000:
        parser.error('cost-bps must be between 0 and 10000')
    if args.end < args.start:
        parser.error('end must be on or after start')
    start, end = args.start.isoformat(), (args.end + timedelta(days=1)).isoformat()
    observations = load_observations(args.db, start, end)
    if args.observe:
        now = datetime.now(ZoneInfo('Asia/Seoul'))
        newest = {}
        for row in observations:
            newest[row['symbol']] = datetime.fromisoformat(row['time'])
        observations = [row for row in observations if timedelta(0) <= now - newest[row['symbol']] <= timedelta(minutes=2)]
    results = compare(observations, latest_segment=args.observe, cost_bps=args.cost_bps, compare_defer=args.compare_defer, compare_runner=args.compare_runner)
    if args.compare_defer or args.compare_runner:
        limitation = LIMITATION + ' Historical holding quotes do not include synchronized strength evidence for deferral.'
    else:
        limitation = LIMITATION
    print(json.dumps({'mode': 'observation' if args.observe else 'recorded_quote_replay', 'limitation': limitation,
                      'assumed_cost_bps_per_side': args.cost_bps, 'quote_count': len(observations), 'cases': len(results) // (len(STAGES) + int(args.compare_defer or args.compare_runner) + int(args.compare_runner)),
                      'results': results,
                      **({'threshold_coverage': threshold_coverage(args.db, start, end, observations)} if args.compare_runner else {})},
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
