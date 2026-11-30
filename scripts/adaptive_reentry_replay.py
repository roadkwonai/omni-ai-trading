"""Read-only counterfactual review of recorded strength-route observations after a verified stop."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter
from dataclasses import asdict
from datetime import date, datetime, timedelta
import json
from math import isfinite
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from adaptive_reentry import PROTECTIVE_EXITS
from sqlite_ro import ro_connect

KST = ZoneInfo('Asia/Seoul')
ROOT = Path.home() / '.vibe-trading/nhplug/shared-etf-paper'
MODES = ('off', 'on', 'adaptive')


def _time(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(KST) if stamp.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _recorded_events(ledger, start, end):
    with ro_connect(ledger) as db:
        rows = db.execute(
            "SELECT time,event,data FROM events_v2 WHERE event IN (?,?,?,?,?) AND time>=? AND time<? "
            "ORDER BY event,time",
            ('v2_risk_exit', 'strength_priority_review', 'entry_market_check', 'careful_reentry_review', 'v2_entry_gate', start, end)).fetchall()
    result = []
    for stamp, event, raw in rows:
        try:
            value, at = json.loads(raw), _time(stamp)
            if isinstance(value, dict) and at is not None:
                result.append((at, event, value))
        except (TypeError, ValueError):
            continue
    return sorted(result, key=lambda row: row[0])


def _fills(orders, end):
    with ro_connect(orders) as db:
        return db.execute(
            "SELECT f.time,f.symbol,f.side,f.quantity,f.price,t.trigger,l.cycle_id,i.status "
            "FROM fills f LEFT JOIN sell_order_triggers t ON t.order_id=f.order_id "
            "LEFT JOIN decision_order_links l ON l.order_id=f.order_id "
            "LEFT JOIN intents i ON i.id=f.order_id "
            "WHERE f.time<? ORDER BY f.time,f.rowid", (end,)).fetchall()


def _market_snapshots(path, start, end):
    if not path.exists():
        return []
    try:
        with ro_connect(path) as db:
            rows = db.execute("SELECT time,payload FROM snapshots WHERE kind='market_context' "
                              "AND time>=? AND time<? ORDER BY time,id", (start, end)).fetchall()
        return [(stamp, json.loads(payload)) for value, payload in rows if (stamp := _time(value))]
    except (sqlite3.Error, ValueError, TypeError):
        return []


def replay(root, day):
    from adaptive_reentry import Sample, evaluate

    root = Path(root)
    day = date.fromisoformat(day) if isinstance(day, str) else day
    start = datetime.combine(day, datetime.min.time(), KST)
    end = start + timedelta(days=1)
    events = _recorded_events(root / 'trading-ledger.sqlite3', start.isoformat(), end.isoformat())
    reasons = {(v.get('cycle_id'), v.get('symbol')): (at, v.get('reason'))
               for at, kind, v in events if kind == 'v2_risk_exit' and v.get('cycle_id')}
    observations = [(at, data) for at, kind, data in events if kind == 'strength_priority_review']
    fills = (_fills(root / 'orders.sqlite3', end.isoformat())
             if observations and any(reason in PROTECTIVE_EXITS for _, reason in reasons.values()) else ())
    snapshots = _market_snapshots(root / 'market-research.sqlite3', start.isoformat(), end.isoformat()) if fills else []
    snapshot_times = [stamp for stamp, _ in snapshots]
    checks, reviews, gates = {}, {}, {}
    for at, kind, data in events:
        if kind == 'entry_market_check' and data.get('source') == 'watchlist_strength':
            checks.setdefault((data.get('cycle_id'), data.get('symbol')), []).append((at, data))
        if kind == 'careful_reentry_review':
            reviews.setdefault((data.get('cycle_id'), data.get('symbol')), []).append((at, data))
        if kind == 'v2_entry_gate':
            gates.setdefault(data.get('cycle_id'), []).append((at, data))
    position, last_stop, first_stop_day, reentries = {}, {}, set(), Counter()
    previous = 0
    results = []
    for at, event in observations:
        while previous < len(fills):
            stamp, symbol, side, quantity, price, trigger, cycle, intent_status = fills[previous]
            moment = _time(stamp)
            if moment is None:
                position[symbol] = None
                last_stop.pop(symbol, None)
                previous += 1
                continue
            if moment > at:
                break
            previous += 1
            if type(quantity) is not int or quantity <= 0 or side not in ('BUY', 'SELL') or intent_status != 'terminal':
                position[symbol] = None
                continue
            held = position.get(symbol, 0)
            if held is None:
                continue
            if side == 'BUY':
                if held == 0 and symbol in first_stop_day and moment.date() == day:
                    reentries[symbol] += 1
                position[symbol] = held + quantity
            elif held < quantity:
                position[symbol] = None
            else:
                position[symbol] = held - quantity
                if position[symbol] == 0:
                    match = reasons.get((cycle, symbol))
                    valid = (moment.date() == day and trigger == 'risk' and match is not None
                             and match[1] in PROTECTIVE_EXITS
                             and timedelta(0) <= moment - match[0] <= timedelta(minutes=10))
                    if valid and type(price) in (int, float) and isfinite(price) and price > 0:
                        last_stop[symbol] = (moment, price, match[1])
                        first_stop_day.add(symbol)
                    else:
                        last_stop.pop(symbol, None)
        symbol = event.get('symbol')
        stop = last_stop.get(symbol)
        price = event.get('price')
        bar_end = _time(event.get('bar_end'))
        if (not stop or position.get(symbol) != 0 or not isinstance(symbol, str)
                or type(price) not in (int, float) or not isfinite(price) or price <= 0
                or bar_end is None or not timedelta(0) <= at - bar_end <= timedelta(minutes=3)):
            continue
        market, market_checked_at = 'unknown', None
        key = (event.get('cycle_id'), symbol)
        review = None
        for review_at, value in reviews.get(key, ()):
            if timedelta(0) <= review_at - at <= timedelta(minutes=2):
                review = {'time': review_at.isoformat(), 'choice': value.get('choice'),
                          'confidence': value.get('confidence'), 'permitted': value.get('permitted')}
                break
        for observed_at, check in checks.get(key, ()):
            if not timedelta(0) <= observed_at - at <= timedelta(minutes=2):
                continue
            tone = check.get('market_tone_v1') or {}
            market_checked_at = observed_at.isoformat()
            reference = _time(tone.get('as_of'))
            market_data = (tone.get('markets') or {}).get(check.get('market_index')) or {}
            source_at = _time(market_data.get('intraday_as_of'))
            if (reference and source_at and timedelta(0) <= observed_at-reference <= timedelta(minutes=5)
                    and timedelta(0) <= observed_at-source_at <= timedelta(minutes=5)
                    and market_data.get('status') == 'observed'
                    and (market_data.get('tone') == '약세' or market_data.get('regime') == '하락장')):
                market = 'weak'
            pos = bisect_right(snapshot_times, observed_at) - 1
            if pos >= 0 and reference and snapshot_times[pos].replace(second=0, microsecond=0) == reference.replace(second=0, microsecond=0):
                from reentry_market_recovery import market_recovered
                if market_recovered({}, check.get('market_index'), observed_at, snapshot=snapshots[pos][1]):
                    market = 'recovered'
        blocked_reasons = {'jev_below_min', 'trend_not_rising', 'volume_not_rising',
                           'strength_change_out_of_range', 'held', 'not_in_movers', 'bars_missing',
                           'strength_weak_tape', 'one_share_over_buy', 'pick_cooldown'}
        recorded_gate = None
        for gate_at, gate in gates.get(event.get('cycle_id'), ()):
            if timedelta(0) <= gate_at - at <= timedelta(minutes=2):
                reasons_by_symbol = gate.get('strength_reasons')
                if isinstance(reasons_by_symbol, dict):
                    recorded_gate = reasons_by_symbol.get(symbol)
                break
        existing_gate = False if (event.get('why') in blocked_reasons
                                  or (review and review['permitted'] is False)
                                  or recorded_gate == 'careful_reentry_jev_wait') else None
        sample = Sample(symbol=symbol, price=price, last_exit_price=stop[1],
                        elapsed_seconds=(at-stop[0]).total_seconds(), stop_confirmed=True,
                        flat_confirmed=True, existing_gate=existing_gate, market=market,
                        earlier_reentries=reentries[symbol])
        results.append({'time': at.isoformat(), 'symbol': symbol, 'cycle_id': event.get('cycle_id'),
                        'exit_time': stop[0].isoformat(), 'exit_price': stop[1], 'exit_reason': stop[2],
                        'terminal_status_time': None,
                        'price': price, 'price_source': 'recorded_bar_close', 'review': review,
                        'recorded_gate': recorded_gate, 'market_checked_at': market_checked_at,
                        'elapsed_seconds': sample.elapsed_seconds, 'market': market,
                        'observation_reason': event.get('why'), 'existing_gate': existing_gate, 'bar_end': bar_end.isoformat(),
                        'evidence': {'sector_support': None, 'catalyst': None, 'jev_choice': None,
                                     'rebound_bars': None, 'vwap_recovered': None, 'volume_ratio': None},
                        'policies': {mode: asdict(evaluate(sample, mode)) for mode in MODES}})
    if results:
        from position_paths import close_after, day_bars, pct

        bars = day_bars(root / 'trading-ledger.sqlite3', day.isoformat())
        for result in results:
            when = datetime.fromisoformat(result['time'])
            series = bars.get(result['symbol']) or []
            result['outcomes'] = {
                f'{minutes}m': {'close': value, 'change_pct': pct(value, result['price']),
                                'source': 'recorded_completed_minute_close' if value is not None else None}
                for minutes in (5, 15, 30)
                for value in (close_after(series, when + timedelta(minutes=minutes), observed_only=True),)
            }
    return {'day': day.isoformat(), 'scope': {'orders_placed': False,
            'source': 'recorded watchlist strength observations after confirmed full fixed or trailing stop',
            'limitations': ['candidate observations may include ineligible stocks',
                            'market check and review may be recorded after the candidate observation; their times are separate',
                            'intent terminal status is current, not timestamped at the candidate observation',
                            'bar close is not the executable ask; other entry gates and same-time signal evidence are unknown',
                            'historical fills do not simulate missed or replacement trades']},
            'summary': {'observations': len(results),
                        'policies': {mode: dict(Counter(row['policies'][mode]['status'] for row in results))
                                     for mode in MODES}}, 'results': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--day', required=True, type=date.fromisoformat)
    parser.add_argument('--snapshot', action='store_true', help='atomically refresh the local research dashboard snapshot')
    args = parser.parse_args()
    report = replay(args.root, args.day)
    if args.snapshot:
        from config_store import write_json

        target = Path(__file__).resolve().parents[1] / '.scratch' / f'adaptive-reentry-{args.day.isoformat()}.json'
        write_json(target, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
