"""Replay a recorded fade exit with a smaller first sale and a protected remainder."""
from argparse import ArgumentParser
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import re

from early_pullback_replay import KST, ROOT, _at
from etf_universe import CODE_PATTERN
from fade_support import valid_fade_sequence
from pullback_split_replay import ledger_positions, observed_quotes, trade_value
from sqlite_ro import ro_connect


def replay_partial_fade(position, decision, full_fill, observations, *, trailing_pct=1.5, post_fade_quotes=(), risk_at=None):
    """Keep every prior actual fill and change only a matched, final fade fill."""
    result = {'status': 'unverified', 'net_krw': None, 'post_fade_max_drawdown_krw': None,
              'post_fade_peak_net_krw': None, 'captured_peak_pct': None}
    if decision is None:
        return {**result, 'reason': 'same_cycle_support_unavailable'}
    symbol, opened = position['symbol'], position.get('position_opened')
    evidence = decision.get('fade_support')
    if (not opened or decision.get('position_opened') != opened or decision.get('symbol') != symbol
            or decision.get('exit_reason') != 'fade_exit'):
        return {**result, 'reason': 'position_unverified'}
    if decision.get('hard_exit') is True or (isinstance(evidence, dict) and evidence.get('status') == 'weak'):
        return {**result, 'status': 'ineligible', 'reason': 'protective_exit_or_weak_support'}
    if decision.get('hard_exit') is not False or not isinstance(evidence, dict) or evidence.get('status') != 'confirmed':
        return {**result, 'reason': 'same_cycle_support_unavailable'}
    fill_at, decision_at = _at(full_fill['time']), _at(decision.get('time'))
    if not valid_fade_sequence(decision_at, risk_at if risk_at is not None else decision_at, fill_at):
        return {**result, 'reason': 'fade_fill_unconfirmed'}
    for key, limit in (('quote_at', 30), ('bar_at', 240), ('market_at', 360), ('ranking_at', 360)):
        evidence_at = _at(evidence.get(key))
        if not evidence_at or not timedelta(0) <= decision_at - evidence_at <= timedelta(seconds=limit):
            return {**result, 'reason': 'same_cycle_support_stale'}
    prior = [fill for fill in position['baseline_fills'] if (stamp := _at(fill['time'])) is not None and stamp < fill_at]
    qty = sum(fill['quantity'] * (1 if fill['side'] == 'BUY' else -1) for fill in prior)
    if qty != full_fill['quantity'] or qty < 2:
        return {**result, 'status': 'ineligible', 'reason': 'full_fade_quantity_unverified'}
    support, stop = evidence.get('support_price'), position.get('stop_price')
    if (not all(type(value) in (int, float) and 0 < value < full_fill['price'] for value in (stop, support))
            or not 0 < trailing_pct < 100):
        return {**result, 'reason': 'protection_unverified'}
    observed_stop = decision.get('stop_price')
    if type(observed_stop) in (int, float) and 0 < observed_stop < 1e9:
        stop = max(stop, observed_stop)
    if stop >= full_fill['price']:
        return {**result, 'status': 'ineligible', 'reason': 'protective_exit_or_weak_support'}
    trimmed = max(1, qty // 3)
    retained = qty - trimmed
    cash = sum((trade_value(symbol, f['side'], f['quantity'], f['price']) * (1 if f['side'] == 'SELL' else -1)
                for f in prior), Decimal(0))
    cash += trade_value(symbol, 'SELL', trimmed, full_fill['price'])
    peak_bid = full_fill['price']
    peak_net = cash + trade_value(symbol, 'SELL', retained, peak_bid)
    drawdown = Decimal(0)
    result.update(partial_quantity=trimmed, retained_quantity=retained)
    def same_position(event):
        return (event.get('symbol') == symbol and event.get('position_opened') == opened
                and (captured := _at(event.get('time'))) is not None and captured > fill_at)

    quotes = [event for event in observations if same_position(event)]
    detached = not quotes
    if detached:
        quotes = [event for event in post_fade_quotes if same_position(event)
                  and event.get('fade_cycle_id') == decision.get('cycle_id')]
    result['protection_scope'] = 'price_only_after_full_exit' if detached else 'price_and_recorded_guard_events'
    quotes.sort(key=lambda event: _at(event['time']))
    previous_received = previous_quote = fill_at
    for at, quoted, event in observed_quotes({'entry_at': full_fill['time'], 'observations': quotes}):
        if not previous_quote < quoted <= at or at <= previous_received or at.astimezone(KST).date() != fill_at.date():
            continue
        if detached and at - fill_at > timedelta(minutes=30):
            break
        if (max(at - previous_received, quoted - previous_quote) > timedelta(minutes=2)
                or (not detached and type(event.get('hard_exit')) is not bool)):
            return {**result, 'reason': 'post_fade_coverage_gap'}
        previous_received, previous_quote = at, quoted
        bid = event['bid']
        mark = cash + trade_value(symbol, 'SELL', retained, bid)
        peak_net = max(peak_net, mark)
        drawdown = max(drawdown, peak_net - mark)
        peak_bid = max(peak_bid, bid)
        hard = not detached and event['hard_exit']
        observed_stop = event.get('stop_price')
        if not detached and type(observed_stop) in (int, float) and 0 < observed_stop < 1e9:
            stop = max(stop, observed_stop)
        if hard or bid <= max(stop, support, peak_bid * (1 - trailing_pct / 100)):
            if type(event.get('bid_qty')) is not int or event['bid_qty'] < retained:
                return {**result, 'reason': 'exit_depth_unavailable'}
            return {**result, 'status': 'closed', 'net_krw': round(mark), 'post_fade_max_drawdown_krw': round(drawdown),
                    'post_fade_peak_net_krw': round(peak_net),
                    'captured_peak_pct': round(float(mark / peak_net * 100), 2) if peak_net > 0 else None,
                    'exit_reason': 'protective_exit' if hard else 'support_or_trailing_stop',
                    'exit_at': quoted.isoformat(), 'exit_observed_at': at.isoformat(), 'exit_bid': bid}
    return {**result, 'reason': 'post_fade_quotes_unavailable'}


def read_post_fade_quotes(path, cases):
    quotes = defaultdict(list)
    try:
        stream = path.open(encoding='utf-8')
    except FileNotFoundError:
        return quotes
    with stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(code := row.get('symbol'), str) and isinstance(cycle := row.get('fade_cycle_id'), str):
                if (code, cycle) in cases:
                    quotes[code, cycle].append(row)
    return quotes


def study(root, day, *, symbol=None):
    start = day.isoformat()
    end = (day + timedelta(days=1)).isoformat()
    query = ('SELECT time,event,data FROM events_v2 WHERE time>=? AND time<? '
             "AND event IN ('v2_risk_exit','pullback_split_observation') ORDER BY event,time,rowid")
    events, quotes, decisions, fills = {}, defaultdict(list), {}, defaultdict(list)
    with ro_connect(root / 'trading-ledger.sqlite3') as db:
        for stamp, kind, raw in db.execute(query, (start, end)):
            try:
                row = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(row, dict):
                continue
            code, cycle = row.get('symbol'), row.get('cycle_id')
            recorded_at = _at(stamp)
            if (not isinstance(code, str) or not isinstance(cycle, str) or not code or not cycle
                    or recorded_at is None or _at(row.get('time')) != recorded_at
                    or (symbol is not None and code != symbol)):
                continue
            if kind == 'v2_risk_exit' and row.get('reason') == 'fade_exit':
                events.setdefault((code, cycle), stamp)
            elif kind == 'pullback_split_observation':
                quotes[code].append(row)
                if row.get('exit_reason') == 'fade_exit':
                    key = (code, cycle)
                    if key in decisions and decisions[key] != row:
                        decisions[key] = None
                    else:
                        decisions[key] = row
    keys = set(events)
    if not keys:
        return {'day': start, 'orders_placed': False, 'cases': [], 'paired': 0,
                'actual_paired_net_krw': None, 'partial_paired_net_krw': None}
    post_fade_quotes = read_post_fade_quotes(root / 'fade-post-quotes.jsonl', keys)
    with ro_connect(root / 'orders.sqlite3') as db:
        for code, cycle, stamp, qty, price in db.execute('''SELECT f.symbol,l.cycle_id,f.time,f.quantity,f.price
                     FROM fills f JOIN decision_order_links l USING(order_id)
                     WHERE f.time>=? AND f.time<? AND f.side='SELL' ''', (start, end)):
            if (code, cycle) in keys:
                fills[code, cycle].append({'time': stamp, 'quantity': qty, 'price': price})
    positions = {(item['symbol'], item['closed_at']): item for item in ledger_positions(root, day) if item.get('closed_at')}
    cases = []
    for (code, cycle), stamp in events.items():
        matched = fills[code, cycle]
        full = matched[0] if len(matched) == 1 else None
        risk_at = _at(stamp)
        if full and not valid_fade_sequence(risk_at, risk_at, _at(full['time'])):
            full = None
        position = positions.get((code, full['time'])) if full else None
        decision = decisions.get((code, cycle))
        alternative = (replay_partial_fade(position, decision, full, quotes[code],
                                           post_fade_quotes=post_fade_quotes[code, cycle], risk_at=risk_at) if position
                       else {'status': 'unverified', 'reason': 'fade_fill_unconfirmed', 'net_krw': None})
        cases.append({'symbol': code, 'fade_at': stamp, 'cycle_id': cycle, 'actual_fade_fill': full,
                      'actual_fills': position['baseline_fills'] if position else None,
                      'actual_net_krw': position['baseline_net_krw'] if position else None,
                      'same_cycle_support': (decision or {}).get('fade_support'), 'partial_fade': alternative})
    paired = [case for case in cases if case['partial_fade']['status'] == 'closed']
    return {'day': start, 'orders_placed': False, 'cases': cases, 'paired': len(paired),
            'actual_paired_net_krw': sum(case['actual_net_krw'] for case in paired) if paired else None,
            'partial_paired_net_krw': sum(case['partial_fade']['net_krw'] for case in paired) if paired else None,
            'scope': 'keep pre-fade actual fills; one-third trim at the recorded full fade fill; subsequent bid and depth required'}


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--day', required=True, type=date.fromisoformat)
    parser.add_argument('--symbol')
    parser.add_argument('--root', type=Path, default=ROOT, help='read an isolated ledger directory')
    args = parser.parse_args()
    if args.symbol is not None and not re.fullmatch(CODE_PATTERN, args.symbol):
        parser.error('invalid symbol')
    print(json.dumps(study(args.root, args.day, symbol=args.symbol), ensure_ascii=False, indent=2))
