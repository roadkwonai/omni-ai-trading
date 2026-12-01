"""Read-only, paired pullback replay. Never imports an execution adapter."""
from argparse import ArgumentParser
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3

from etf_universe import SYMBOLS
from paper_costs import COMMISSION_PCT, SELL_TAX_PCT
from pullback_split import WEIGHTS, plan_preview, recovery, stage_quantity
from sqlite_ro import ro_connect

ETF_CODES = frozenset(SYMBOLS.values())
ENTRY_SOURCES = {'jev', 'watchlist_strength'}
POSITION_EVENTS = ('submitted', 'exit_plan', 'pullback_split_observation')


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.utcoffset() is not None else None
    except (TypeError, ValueError):
        return None


def trade_value(symbol, side, quantity, price):
    rate = COMMISSION_PCT + (SELL_TAX_PCT if side == 'SELL' and symbol not in ETF_CODES else 0)
    factor = Decimal(str(rate)) / 100
    return quantity * Decimal(str(price)) * (1 + factor if side == 'BUY' else 1 - factor)


def observed_quotes(position):
    entry_at = timestamp(position['entry_at'])
    if entry_at is None:
        return
    for event in position['observations']:
        now, quoted = timestamp(event.get('time')), timestamp(event.get('quote_time'))
        if now is not None and quoted is None:
            try:
                quoted = datetime.combine(now.date(), time.fromisoformat(event.get('quote_time')), now.tzinfo)
            except (TypeError, ValueError):
                continue
        ask, bid = event.get('ask'), event.get('bid')
        if (now is not None and quoted is not None and entry_at < quoted
                and timedelta(0) <= now - quoted <= timedelta(seconds=30)
                and type(ask) is int and type(bid) is int and 0 < bid <= ask):
            yield now, quoted, event


def support_signal(bars, last_fill_at, last_fill_price, now, ask):
    """Return a fresh support recovery or narrow-base breakout after the last fill."""
    try:
        if not isinstance(bars, list) or len(bars) < 2:
            return None
        fill_at = last_fill_at if isinstance(last_fill_at, datetime) else timestamp(last_fill_at)
        now = now if isinstance(now, datetime) else timestamp(now)
        if (fill_at is None or now is None or fill_at.utcoffset() is None or now.utcoffset() is None):
            return None
        price, ask = Decimal(str(last_fill_price)), Decimal(str(ask))
        if not price.is_finite() or not ask.is_finite() or min(price, ask) <= 0:
            return None
        parsed = []
        for bar in bars[-4:]:
            at = timestamp(bar['time'])
            op, high, low, close = (Decimal(str(bar[key])) for key in ('open', 'high', 'low', 'close'))
            if (at is None or at >= now or at.date() != now.date()
                    or not all(v.is_finite() for v in (op, high, low, close))
                    or min(op, low, close) <= 0 or not low <= min(op, close) <= max(op, close) <= high):
                return None
            if parsed and at <= parsed[-1][0]:
                return None
            parsed.append((at, op, high, low, close, bar.get('volume')))
        parsed = [row for row in parsed if row[0] > fill_at]
        if (len(parsed) < 2 or now - parsed[-1][0] > timedelta(minutes=2)
                or any(b[0] - a[0] != timedelta(minutes=1) for a, b in zip(parsed, parsed[1:]))):
            return None
        previous, latest = parsed[-2:]
        if ask > latest[4] * Decimal('1.005') or ask < latest[4]:
            return None
        near_anchor = price * Decimal('.993') < previous[3] <= price * Decimal('1.005')
        supported = near_anchor and latest[3] > previous[3] and latest[4] > previous[2]
        base = parsed[-4:-1]
        breakout = (len(base) == 3 and max(b[2] for b in base) <= min(b[3] for b in base) * Decimal('1.01')
                    and latest[4] > max(b[2] for b in base) and latest[3] > min(b[3] for b in base)
                    and type(latest[5]) is int and type(base[-1][5]) is int and 0 < base[-1][5] < latest[5])
        return latest[0].isoformat() if supported or breakout else None
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None


def simulate(position, weights, total_krw, order_cap_krw, risk_cap_krw, slippage_pct, step_pct, interval_min, *, quotes=None,
             trailing_pct=None, support_add=False):
    if trailing_pct is not None and (type(trailing_pct) not in (int, float) or not 0 < trailing_pct < 100):
        raise ValueError('invalid trailing percent')
    symbol = position['symbol']
    entry_price, stop = position['entry_price'], position.get('stop_price')
    symbol_risk = COMMISSION_PCT * 2 + (0 if symbol in ETF_CODES else SELL_TAX_PCT)
    params = {'fee_pct': symbol_risk, 'slippage_pct': slippage_pct}
    eligible = (stage_quantity(total_krw, weights[0], entry_price, total_krw, order_cap_krw,
                               ask_qty=position['entry_qty'], cash_krw=total_krw, risk_room_krw=risk_cap_krw,
                               stop_price=stop, **params) if type(stop) in (int, float) and 0 < stop < entry_price else None)
    quantity = eligible or 0
    stages, spent, drawdown, peak, net = int(quantity > 0), quantity * entry_price, Decimal(0), Decimal(0), None
    paid = trade_value(symbol, 'BUY', quantity, entry_price)
    proceeds = Decimal(0)
    sold = False
    anchor, seen = entry_price, set()
    partial_signals = set()
    trailing_peak = None
    closed_at = timestamp(position.get('closed_at'))
    anchor_at = last_trade_at = previous_mark = timestamp(position['entry_at'])
    drawdown_complete = anchor_at is not None
    if quantity and anchor_at is not None:
        for now, quoted_at, event in observed_quotes(position) if quotes is None else quotes:
            if closed_at is not None and now > closed_at:
                break
            if quoted_at <= last_trade_at:
                continue
            if now <= previous_mark:
                break
            if now - previous_mark > timedelta(minutes=2):
                drawdown_complete = False
            previous_mark = now
            observed_stop = event.get('stop_price')
            if type(observed_stop) in (int, float) and 0 < observed_stop < 1e9:
                stop = max(stop, observed_stop)
            bid, ask = event['bid'], event['ask']
            exit_price = Decimal(bid) * (1 - Decimal(str(slippage_pct)) / 100)
            marked = proceeds + trade_value(symbol, 'SELL', quantity, exit_price) - paid
            peak = max(peak, marked)
            drawdown = max(drawdown, peak - marked)
            force_exit = bid <= stop or event.get('hard_exit') is True
            if force_exit or event.get('exit_required') is True:
                fraction = 100 if force_exit else event.get('exit_fraction_pct', 100)
                if type(fraction) not in (int, float) or not 0 < fraction <= 100:
                    break
                target, base = event.get('exit_qty'), event.get('exit_base_qty')
                if not force_exit and ('exit_qty' in event or 'exit_base_qty' in event):
                    if not (type(target) is int and type(base) is int and 0 < target <= base):
                        break
                if not force_exit and type(target) is int and type(base) is int and 0 < target <= base:
                    if target < base and (target, base) in partial_signals:
                        # The observed position has not changed, so the recorded exit may be a retry.
                        break
                    if target < base:
                        partial_signals.add((target, base))
                    sell_qty = (quantity * target + base - 1) // base
                else:
                    if sold and fraction < 100:
                        break
                    sell_qty = int((Decimal(quantity) * Decimal(str(fraction)) / 100)
                                   .to_integral_value(rounding=ROUND_CEILING))
                proceeds += trade_value(symbol, 'SELL', sell_qty, exit_price)
                quantity -= sell_qty
                if (trailing_pct is not None and quantity > 0
                        and proceeds + trade_value(symbol, 'SELL', quantity, exit_price) > paid
                        and type(target) is int and type(base) is int and 0 < target < base):
                    trailing_peak = max(trailing_peak or bid, bid)
                last_trade_at = now
                sold = True
                if quantity == 0:
                    net = round(proceeds - paid)
                    break
                continue
            if trailing_peak is not None:
                trailing_peak = max(trailing_peak, bid)
                if bid <= trailing_peak * (1 - trailing_pct / 100):
                    proceeds += trade_value(symbol, 'SELL', quantity, exit_price)
                    quantity = 0
                    net = round(proceeds - paid)
                    break
            if sold:
                continue
            if stages == len(weights) or not (event.get('holding_ok') is True and event.get('market_ok') is True
                                              and event.get('add_window_open') is True):
                continue
            if now - anchor_at < timedelta(minutes=interval_min):
                continue
            recover_at = recovery(event.get('bars') or [], anchor_at, anchor, now, ask, step_pct=step_pct)
            if recover_at is None and support_add:
                recover_at = support_signal(event.get('bars') or [], anchor_at, anchor, now, ask)
            signal = timestamp(recover_at)
            # The stored KRX minute label is its start. The ask must be observed after the bar closes.
            if signal is None or signal + timedelta(minutes=1) > quoted_at or recover_at in seen:
                continue
            # Reserve the loss to the active stop, including estimated round-trip costs and slippage.
            stop_bid = Decimal(str(stop)) * (1 - Decimal(str(slippage_pct)) / 100)
            reserved = max(Decimal(0), paid - trade_value(symbol, 'SELL', quantity, stop_bid))
            units = stage_quantity(total_krw, weights[stages], ask, total_krw - spent, order_cap_krw,
                                   ask_qty=event.get('ask_qty'), cash_krw=max(0, int(total_krw - paid)),
                                   risk_room_krw=max(0, int(risk_cap_krw - reserved)), stop_price=stop, **params)
            if units:
                seen.add(recover_at)
                anchor = ask
                anchor_at = last_trade_at = now
                spent += units * ask
                paid += trade_value(symbol, 'BUY', units, ask)
                quantity += units
                stages += 1
    covered_peak = max(peak, Decimal(net)) if net is not None and drawdown_complete else None
    return {'symbol': symbol, 'stages_filled': stages, 'stages_planned': len(weights),
            'remaining_krw': total_krw - spent, 'net_krw': 0 if eligible == 0 else net,
            'peak_net_krw': round(covered_peak) if covered_peak is not None else None,
            'captured_peak_pct': (round(float(Decimal(net) / covered_peak * 100), 2)
                                  if covered_peak is not None and covered_peak > 0 else None),
            'max_drawdown_krw': (0 if eligible == 0 else round(drawdown)
                                 if net is not None and drawdown_complete else None),
            'status': 'closed' if net is not None else 'size_blocked' if eligible == 0 else 'unverified'}


def baseline_drawdown(position, *, quotes=None):
    """Worst observed fall in net liquidation value across a fully observed actual position."""
    opened, closed = timestamp(position.get('entry_at')), timestamp(position.get('closed_at'))
    fills = position.get('baseline_fills')
    if opened is None or closed is None or closed <= opened or not isinstance(fills, list):
        return None
    quotes = [(quoted_at, row) for at, quoted_at, row in (observed_quotes(position) if quotes is None else quotes)
              if opened < quoted_at <= at <= closed]
    if not quotes or any(b[0] <= a[0] for a, b in zip(quotes, quotes[1:])):
        return None
    marks = [opened, *(at for at, _ in quotes), closed]
    if any(b - a > timedelta(minutes=2) for a, b in zip(marks, marks[1:])):
        return None
    transactions = []
    for fill in fills:
        at = timestamp(fill.get('time'))
        qty, price, side = fill.get('quantity'), fill.get('price'), fill.get('side')
        if (at is None or not opened <= at <= closed or type(qty) is not int or qty <= 0
                or type(price) not in (int, float) or not math.isfinite(price) or price <= 0 or side not in ('BUY', 'SELL')):
            return None
        transactions.append((at, side, qty, price))
    if not transactions or transactions != sorted(transactions, key=lambda row: row[0]):
        return None
    position_qty, cash, peak, drawdown, fill_index = 0, Decimal(0), Decimal(0), Decimal(0), 0
    symbol = position['symbol']
    for at, quote in quotes:
        while fill_index < len(transactions) and transactions[fill_index][0] <= at:
            _, side, qty, price = transactions[fill_index]
            position_qty += qty if side == 'BUY' else -qty
            if position_qty < 0:
                return None
            cash += trade_value(symbol, side, qty, price) * (1 if side == 'SELL' else -1)
            fill_index += 1
        value = cash + trade_value(symbol, 'SELL', position_qty, quote['bid'])
        peak = max(peak, value)
        drawdown = max(drawdown, peak - value)
    while fill_index < len(transactions) and transactions[fill_index][0] <= closed:
        _, side, qty, price = transactions[fill_index]
        position_qty += qty if side == 'BUY' else -qty
        if position_qty < 0:
            return None
        cash += trade_value(symbol, side, qty, price) * (1 if side == 'SELL' else -1)
        fill_index += 1
    if fill_index != len(transactions) or position_qty != 0:
        return None
    drawdown = max(drawdown, peak - cash)
    return round(drawdown)


def compare(day, positions, *, total_krw, order_cap_krw, risk_cap_krw, slippage_pct=0.1, step_pct=0.7, interval_min=5,
            trend_runner=False, trailing_pct=1.5, support_add=False):
    if (any(type(value) is not int or value <= 0 for value in (total_krw, order_cap_krw, risk_cap_krw))
            or not 0 <= slippage_pct < 100 or not 0 < step_pct < 100 or not 0 <= interval_min <= 60
            or (trend_runner and (type(trailing_pct) not in (int, float) or not 0 < trailing_pct < 100))):
        raise ValueError('invalid replay limits')
    variants = {key: {'net_krw': None, 'max_drawdown_krw': None, 'entries': 0, 'adds': 0, 'unverified': 0}
                for key in ('current', *WEIGHTS)}
    details, paired, baseline_drawdowns = [], 0, []
    variant_drawdowns = {key: [] for key in WEIGHTS}
    optional = {}
    if support_add:
        optional['six_support'] = {'support_add': True}
    if trend_runner:
        optional['six_trailing'] = {'trailing_pct': trailing_pct}
    if support_add and trend_runner:
        optional['six_support_trailing'] = {'support_add': True, 'trailing_pct': trailing_pct}
    optional_pairs = {key: [] for key in optional}
    for key in optional:
        variants[key] = {'net_krw': None, 'max_drawdown_krw': None, 'entries': 0, 'adds': 0, 'unverified': 0}
    for position in positions:
        quotes = list(observed_quotes(position))
        outcomes = {key: simulate(position, weights, total_krw, order_cap_krw, risk_cap_krw,
                                  slippage_pct, step_pct, interval_min, quotes=quotes) for key, weights in WEIGHTS.items()}
        for key, options in optional.items():
            trailing = simulate(position, WEIGHTS['six'], total_krw, order_cap_krw, risk_cap_krw,
                                slippage_pct, step_pct, interval_min, quotes=quotes, **options)
            details.append({'variant': key, **trailing})
            reference = outcomes['six']
            summary = variants[key]
            if trailing['status'] == 'closed' and reference['status'] == 'closed':
                optional_pairs[key].append((reference, trailing))
                summary['net_krw'] = (summary['net_krw'] or 0) + trailing['net_krw']
                summary['entries'] += 1
                summary['adds'] += max(0, trailing['stages_filled'] - 1)
            else:
                summary['unverified'] += 1
        baseline = position.get('baseline_net_krw')
        opened, closed = timestamp(position['entry_at']), timestamp(position.get('closed_at'))
        observed = (opened is not None and closed is not None
                    and any(opened < quoted_at <= at <= closed for at, quoted_at, _ in quotes))
        all_verified = (baseline is not None and observed
                        and all(row['status'] != 'unverified' for row in outcomes.values()))
        if all_verified:
            paired += 1
            baseline_drawdowns.append(baseline_drawdown(position, quotes=quotes))
            variants['current']['net_krw'] = (variants['current']['net_krw'] or 0) + baseline
            variants['current']['entries'] += 1
            variants['current']['adds'] += position.get('baseline_adds', 0)
        else:
            variants['current']['unverified'] += 1
        for key, row in outcomes.items():
            preview = plan_preview(total_krw, position['entry_price'], order_cap_krw, key)
            details.append({'variant': key, 'budget_stage_preview': preview['stages'], **row})
            summary = variants[key]
            if not all_verified:
                summary['unverified'] += 1
                continue
            summary['net_krw'] = (summary['net_krw'] or 0) + row['net_krw']
            variant_drawdowns[key].append(row['max_drawdown_krw'])
            summary['entries'] += row['stages_filled'] > 0
            summary['adds'] += max(0, row['stages_filled'] - 1)
    if baseline_drawdowns and all(value is not None for value in baseline_drawdowns):
        variants['current']['max_drawdown_krw'] = max(baseline_drawdowns)
    for key, values in variant_drawdowns.items():
        if values and all(value is not None for value in values):
            variants[key]['max_drawdown_krw'] = max(values)
    for key, pairs in optional_pairs.items():
        if not pairs:
            continue
        variants[key]['paired_reference_net_krw'] = sum(base['net_krw'] for base, _ in pairs)
        drawdowns = [row['max_drawdown_krw'] for _, row in pairs]
        if all(value is not None for value in drawdowns):
            variants[key]['max_drawdown_krw'] = max(drawdowns)
    return {'day': day, 'variants': variants, 'positions': details, 'paired_positions': paired,
            'scope': 'position-level paired replay, worst individual drawdown, no account-wide simulation',
            'assumptions': {'total_krw': total_krw, 'order_cap_krw': order_cap_krw, 'risk_cap_krw': risk_cap_krw,
                            'slippage_pct': slippage_pct, 'step_pct': step_pct, 'interval_min': interval_min,
                            **({'trailing_pct': trailing_pct} if trend_runner else {})}}


def position_event_lines(root, start, end):
    """Read raw position events via the verified ledger offsets, then read the pending tail."""
    path = root / 'events.jsonl'
    day = start.encode('ascii')
    markers = tuple(f'"{event}"'.encode('ascii') for event in POSITION_EVENTS)
    selected = []
    with path.open('rb') as stream:
        try:
            with ro_connect(root / 'trading-ledger.sqlite3') as db:
                db.execute('BEGIN')
                source, = db.execute('SELECT source FROM sources WHERE path=? AND inode=?',
                                     (str(path.resolve()), path.stat().st_ino)).fetchone()
                last = db.execute('SELECT offset,digest FROM events_v2 WHERE source=? ORDER BY offset DESC LIMIT 1',
                                  (source,)).fetchone()
                offsets = db.execute('''SELECT offset,digest FROM events_v2 WHERE source=? AND time>=? AND time<?
                                        AND event IN (?,?,?) ORDER BY offset''',
                                     (source, start, end, *POSITION_EVENTS)).fetchall()
            for offset, digest in [*offsets, last]:
                stream.seek(offset)
                line = stream.readline()
                if not line.endswith(b'\n') or sha256(line).hexdigest() != digest:
                    raise ValueError('ledger offset mismatch')
                selected.append(line)
            selected.pop()  # the last indexed line was read again to position the tail cursor
        except (sqlite3.Error, TypeError, ValueError):
            stream.seek(0)
            selected.clear()
        selected.extend(line for line in stream if line.endswith(b'\n') and day in line[:42]
                        and any(marker in line for marker in markers))
    return selected


def ledger_positions(root, day):
    start = day.isoformat()
    end = (day + timedelta(days=1)).isoformat()
    with ro_connect(root / 'orders.sqlite3') as db:
        db.execute('BEGIN')  # carry-in and today's fills must share one SQLite snapshot
        fills = db.execute('''SELECT symbol, side, quantity, price, time, cycle_id
                              FROM fills LEFT JOIN decision_order_links USING (order_id)
                              WHERE time >= ? AND time < ? ORDER BY time, fills.rowid''', (start, end)).fetchall()
        if not any(side == 'BUY' for _, side, _, _, _, _ in fills):
            return []
        prior = db.execute('''SELECT symbol, SUM(CASE WHEN side='BUY' THEN quantity ELSE -quantity END)
                              FROM fills WHERE time < ? GROUP BY symbol''', (start,)).fetchall()

    # Read submissions after the fill snapshot because the runner journals them before reconciling fills.
    sources, plans, observations = {}, {}, defaultdict(list)
    for line in position_event_lines(root, start, end):
        try:
            event = json.loads(line)
            if event['event'] == 'submitted':
                sources[event.get('cycle_id')] = event.get('source')
            elif event['event'] == 'exit_plan' and type(event.get('stop_pct')) in (int, float):
                plans[event.get('cycle_id')] = event
            elif event['event'] == 'pullback_split_observation' and timestamp(event.get('time')) is not None:
                observations[event['symbol']].append(event)
        except (ValueError, KeyError, TypeError):
            continue
    for events in observations.values():
        events.sort(key=lambda event: event['time'])
    held, active, positions = defaultdict(int, prior), {}, []
    for symbol, side, quantity, price, at, cycle in fills:
        if side == 'BUY':
            if not held[symbol] and at.startswith(start) and sources.get(cycle) in ENTRY_SOURCES:
                plan = plans.get(cycle, {})
                pct = plan.get('stop_pct')
                active[symbol] = {'symbol': symbol, 'entry_at': at, 'entry_price': price, 'entry_qty': quantity,
                                  'position_opened': plan.get('opened'),
                                  'stop_price': int(price * (1 - pct / 100)) if pct and 0 < pct < 100 else None,
                                  'baseline_adds': 0, 'baseline_fills': [], 'cash': Decimal(0)}
            elif symbol in active:
                active[symbol]['baseline_adds'] += 1
        if symbol in active:
            active[symbol]['cash'] += trade_value(symbol, side, quantity, price) * (1 if side == 'SELL' else -1)
            active[symbol]['baseline_fills'].append({'time': at, 'side': side, 'quantity': quantity, 'price': price})
        held[symbol] += quantity if side == 'BUY' else -quantity
        if not held[symbol] and symbol in active:
            position = active.pop(symbol)
            position.update(closed_at=at, baseline_net_krw=round(position.pop('cash')))
            positions.append(position)
    for position in active.values():
        position.pop('cash')
        positions.append(position)
    for position in positions:
        events = observations[position['symbol']]
        start_index = bisect_left(events, position['entry_at'], key=lambda event: event['time'])
        end_index = (bisect_right(events, position['closed_at'], key=lambda event: event['time'])
                     if position.get('closed_at') else len(events))
        position['observations'] = [event for event in events[start_index:end_index]
                                    if position['position_opened'] and event.get('position_opened') == position['position_opened']]
    return positions


def main():
    from src.config.paths import get_runtime_root
    from pullback_entry_report import entry_report

    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--day', type=date.fromisoformat, required=True)
    parser.add_argument('--root', type=Path, default=get_runtime_root() / 'nhplug' / 'shared-etf-paper')
    for name in ('total', 'order-cap', 'risk-cap'):
        parser.add_argument(f'--{name}-krw', type=int, required=True)
    parser.add_argument('--step-pct', type=float, default=0.7)
    parser.add_argument('--interval-min', type=float, default=5)
    parser.add_argument('--slippage-pct', type=float, default=0.1)
    parser.add_argument('--save-report', action='store_true', help='write the dashboard report to the specified root')
    args = parser.parse_args()
    result = compare(args.day.isoformat(), ledger_positions(args.root, args.day),
                     total_krw=args.total_krw, order_cap_krw=args.order_cap_krw, risk_cap_krw=args.risk_cap_krw,
                     step_pct=args.step_pct, interval_min=args.interval_min, slippage_pct=args.slippage_pct)
    observations = entry_report(args.root / 'trading-ledger.sqlite3', args.day)
    result['entry_status'] = observations['status']
    result['entry_candidates'] = observations['entry_candidates']
    result['entry_discarded_candidates'] = observations['discarded_candidates']
    if args.save_report:
        from config_store import write_json
        write_json(args.root / 'pullback-split-report.json', result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
