"""Compare early trims from recorded holding decisions without placing orders."""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import date, datetime, timedelta
import json
from math import isfinite
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlite_ro import ro_connect

KST = ZoneInfo('Asia/Seoul')
ROOT = Path.home() / '.vibe-trading/nhplug/shared-etf-paper'
STAGES = ('current', 'early_profit', 'early_loss025', 'early_loss05')
LIMITATION = ('Research replay. The last recorded bid precedes the model response and is used only as a '
              'hypothetical fill reference. No broker fill, spread, slippage, order guards or subsequent '
              'quotes after the recorded holding ended are inferred. Sector evidence is unavailable.')


def _time(value):
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(KST) if at.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _bars(raw, day, at):
    if not isinstance(raw, list):
        return None
    valid = []
    for row in raw:
        try:
            if row.get('market', 'KRX') != 'KRX' or row.get('bsop_date', day.replace('-', '')) != day.replace('-', ''):
                continue
            stamp = datetime.strptime(day + row['bsop_time'], '%Y-%m-%d%H%M%S').replace(tzinfo=KST)
            end = stamp + timedelta(minutes=1)
            low, high = float(row['stck_lwpr']), float(row['stck_hgpr'])
            if end <= at and all(isfinite(x) and x > 0 for x in (low, high)) and low <= high:
                valid.append((end, low, high))
        except (AttributeError, TypeError, ValueError, KeyError, OverflowError):
            continue
    valid.sort(reverse=True)
    if len(valid) < 2 or valid[0][0] - valid[1][0] != timedelta(minutes=1):
        return None
    age = at - valid[0][0]
    if not timedelta(0) <= age <= timedelta(seconds=180):
        return None
    return {'bar_end': valid[0][0].timestamp(), 'lower_low': valid[0][1] < valid[1][1],
            'lower_high': valid[0][2] < valid[1][2]}


def load_observations(path, day, symbol, *, include_quotes=False):
    start = datetime.combine(date.fromisoformat(day), datetime.min.time(), KST)
    end = start + timedelta(days=1)
    with ro_connect(Path(path)) as db:
        rows = db.execute(
            "SELECT time,event,data FROM events_v2 WHERE event IN (?,?,?) AND time>=? AND time<? "
            "ORDER BY event,time,rowid",
            ('holding_quote', 'market_context', 'jev_holding_decision', start.isoformat(), end.isoformat())
        ).fetchall()
    events = []
    for stamp, event, raw in rows:
        try:
            at, data = _time(stamp), json.loads(raw)
            if at and isinstance(data, dict) and data.get('symbol') == symbol and data.get('cycle_id'):
                if event != 'market_context' or data.get('context') == 'holding':
                    events.append((at, event, data))
        except (TypeError, ValueError):
            continue
    events.sort(key=lambda item: item[0])
    quotes, contexts, sells, out = {}, {}, [], []
    for at, event, data in events:
        cycle = data['cycle_id']
        if event == 'holding_quote':
            quotes[cycle] = (at, data)
            bid, avg, qty = (data.get(k) for k in ('bid', 'avg', 'qty'))
            if (include_quotes and all(type(v) in (int, float) and isfinite(v) and v > 0 for v in (bid, avg))
                    and type(qty) is int and qty > 0):
                out.append({'time': at.isoformat(), 'quote_time': at.isoformat(), 'cycle_id': cycle,
                            'bid': bid, 'avg': avg, 'quantity': qty, 'peak': data.get('peak'),
                            'bars': None, 'sells': [], 'choice': None, 'input_digest': None})
        elif event == 'market_context':
            contexts[cycle] = (at, data)
        elif data.get('choice') in ('SELL', 'HOLD'):
            if data['choice'] == 'HOLD':
                sells = []
            elif not sells or at.timestamp() > sells[-1]:
                sells = (sells + [at.timestamp()])[-2:]
            quote = quotes.get(cycle)
            if not quote or not timedelta(0) <= at - quote[0] <= timedelta(seconds=60):
                continue
            payload = quote[1]
            bid, avg, qty = (payload.get(k) for k in ('bid', 'avg', 'qty'))
            if (not all(type(v) in (int, float) and isfinite(v) and v > 0 for v in (bid, avg))
                    or type(qty) is not int or qty <= 0):
                continue
            context = contexts.get(cycle)
            bars = None
            if context and timedelta(0) <= at - context[0] <= timedelta(seconds=60):
                source = context[1].get('market_bars') or {}
                bars = _bars(source.get(symbol), day, at) if isinstance(source, dict) else None
            out.append({'time': at.isoformat(), 'quote_time': quote[0].isoformat(), 'cycle_id': cycle,
                        'bid': bid, 'avg': avg, 'quantity': qty, 'peak': payload.get('peak'),
                        'bars': bars, 'sells': list(sells), 'choice': data['choice'], 'input_digest': data.get('input_digest')})
    return out



def load_recorded_stops(path, day, symbol):
    end = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    with ro_connect(Path(path)) as db:
        rows = db.execute("SELECT digest,inputs FROM model_inputs WHERE engine=? AND question=? AND time>=? AND time<?",
                          ('jev', 'holding', day, end)).fetchall()
    stops = {}
    for digest, raw in rows:
        try:
            position = (json.loads(raw).get('state') or {}).get('position') or {}
            value = position.get('stop_pct')
            if (position.get('symbol') == symbol and type(value) in (int, float)
                    and isfinite(value) and -100 < value < 0):
                stops[digest] = -value
        except (TypeError, ValueError, AttributeError):
            continue
    return stops


def replay(root, day, symbol, cost_bps=10):
    from profit_fade import WeaknessEvidence
    from profit_ladder import Policy, Position, Tick, apply_fill, decide

    root = Path(root)
    observations = load_observations(root / 'trading-ledger.sqlite3', day, symbol, include_quotes=True)
    end = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    with ro_connect(root / 'orders.sqlite3') as db:
        actual = db.execute('SELECT time,side,quantity,price FROM fills WHERE symbol=? AND time>=? AND time<? ORDER BY time,rowid',
                            (symbol, day, end)).fetchall()
    if not observations:
        return {'day': day, 'symbol': symbol, 'actual_fills': actual, 'observations': 0, 'results': [], 'limitation': LIMITATION}
    stops = load_recorded_stops(root / 'market-research.sqlite3', day, symbol)
    for row in observations:
        row['stop_pct'] = stops.get(row['input_digest'])
    first = observations[0]
    segment = []
    for row in observations:
        if row['quantity'] != first['quantity'] or row['avg'] != first['avg']:
            break
        segment.append(row)
    results = []
    for stage in STAGES:
        pos = Position.open(first['avg'], first['quantity'], cost_bps=cost_bps)
        if type(first['peak']) in (int, float) and isfinite(first['peak']) and first['peak'] >= first['avg']:
            pos.peak = first['peak']
        policy = Policy.for_profile('trend', stage)
        actions = []
        last = first['bid']
        latest_stop = None
        for row in segment:
            at = _time(row['time']).timestamp()
            bar = row['bars']
            evidence = WeaknessEvidence(**bar, jev_sell_at=tuple(row['sells'])) if bar else None
            if row['stop_pct'] is not None:
                latest_stop = row['stop_pct']
            current_policy = replace(policy, stop_pct=latest_stop) if latest_stop is not None else policy
            action = decide(pos, current_policy, Tick(row['bid'], at=at, weakness=evidence))
            last = row['bid']
            if action:
                apply_fill(pos, action, action.quantity, last)
                actions.append({'time': row['time'], 'reference_quote_time': row['quote_time'], 'reason': action.reason,
                                'quantity': action.quantity, 'assumed_price': last})
            if not pos.quantity:
                break
        unrealized = pos.quantity * (last * (1-cost_bps/10000) - pos.average * (1+cost_bps/10000))
        results.append({'stage': stage, 'actions': actions, 'realized_krw': round(pos.realized, 2),
                        'remaining': pos.quantity, 'last_reference_bid': last,
                        'estimated_total_krw': round(pos.realized + unrealized, 2)})
    return {'day': day, 'symbol': symbol, 'actual_fills': actual, 'observations': len(observations),
            'segment_observations': len(segment), 'first': first['time'], 'last': segment[-1]['time'],
            'cost_bps_per_side': cost_bps, 'model_observations': sum(row['choice'] is not None for row in segment),
            'known_stop_observations': sum(row['stop_pct'] is not None for row in segment),
            'results': results, 'limitation': LIMITATION + ' The recorded Jev holding input supplies the applied stop for its exact symbol; '
            'missing stops retain a 2% baseline stop. Only price exits and this study are compared.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--day', required=True, type=date.fromisoformat)
    parser.add_argument('--symbol', required=True)
    parser.add_argument('--cost-bps', type=float, default=10)
    args = parser.parse_args()
    if not isfinite(args.cost_bps) or not 0 <= args.cost_bps < 10000:
        parser.error('invalid cost-bps')
    print(json.dumps(replay(args.root, args.day.isoformat(), args.symbol, args.cost_bps), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
