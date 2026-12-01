"""Compare opening setups on the recorded tape without submitting orders."""
from argparse import ArgumentParser
from collections import defaultdict
from datetime import date, datetime, timedelta, time
from decimal import Decimal
import json
from math import isfinite

from early_pullback_replay import KST, ROOT, _at, replay
from pullback_entry_report import entry_report
from pullback_split_replay import ledger_positions, trade_value
from session_times import shifted
from sqlite_ro import ro_connect

SETUPS = ('pullback', 'breakout')
WINDOW = timedelta(minutes=30)
MINUTE = timedelta(minutes=1)


def priority_rechecks(candidates, observations, opened, *, until=None):
    """Measure the earliest observed recheck on each strictly newer completed bar."""
    until = until or opened + WINDOW
    checks = {}
    for row in observations:
        code = row['symbol']
        detected = candidates.get(code)
        checked, bar = _at(row['time']), _at(row.get('latest_bar_time'))
        if (detected is None or checked is None or bar is None or not row.get('cycle_id')
                or not max(opened, detected) <= bar <= checked < until or checked - bar > 2 * MINUTE):
            continue
        item = checks.setdefault(code, {'first_cycle_id': row['cycle_id'], 'first_checked_at': checked.isoformat(),
                                        'first_check_delay_seconds': round((checked - max(opened, detected)).total_seconds(), 3),
                                        'completed_bars_checked': 0})
        last = _at(item.get('latest_bar_time'))
        if last is None or last < bar:
            item['latest_bar_time'] = bar.isoformat()
            item['completed_bars_checked'] += 1
    return checks


def compare_entries(candidates, observations, opened, *, until=None):
    """Admit the first quote-backed observation per setup and pre-existing candidate."""
    result = {symbol: {} for symbol in candidates}
    until = until or opened + WINDOW
    for row in observations:
        symbol = row['symbol']
        detected = candidates.get(symbol)
        at = _at(row['time'])
        quote = _at(row.get('quote_time'))
        if (detected is None or at is None or quote is None or not max(opened, detected) <= quote <= at < until
                or at - quote > timedelta(seconds=30) or not row.get('cycle_id') or row.get('opening') != 'pass'
                or type(row.get('ask')) is not int or row['ask'] <= 0
                or type(row.get('ask_qty')) is not int or row['ask_qty'] <= 0):
            continue
        for setup in SETUPS:
            signal = _at(row.get(f'{setup}_signal_time'))
            status = row.get('opening_breakout' if setup == 'breakout' else setup)
            if status == 'pass' and signal is not None and max(opened, detected) <= signal <= quote:
                result[symbol].setdefault(setup, {key: row[key] for key in ('time', 'cycle_id', 'ask', 'ask_qty', 'quote_time')}
                                          | {'signal_time': signal.isoformat()})
    return result


def checkpoint_returns(symbol, price, entered, bars):
    """Value one share after complete minutes; use prior closes and later lows for drawdown."""
    bought = trade_value(symbol, 'BUY', 1, price)
    first = entered.replace(second=0, microsecond=0) + MINUTE
    result = dict.fromkeys(('5', '10', '20'))
    peak = bought
    drawdown = 0
    # For an intraminute entry, the entry minute is unusable and the target
    # minute is still open. The latest eligible candle ends before the target.
    for i in range(19):
        mark = bars.get(first + i * MINUTE)
        if mark is None:
            break
        close, low = mark
        liquidation = trade_value(symbol, 'SELL', 1, close)
        trough = trade_value(symbol, 'SELL', 1, low)
        drawdown = max(drawdown, (peak - trough) / peak * 100)
        peak = max(peak, liquidation)
        if str(i + 2) in result:
            net = liquidation - bought
            result[str(i + 2)] = {'net_krw': round(net), 'return_pct': round(float(net / bought * 100), 4),
                                  'drawdown_pct': round(float(drawdown), 4)}
    return result


def completed_marks(ledger, opened, symbols):
    marks = defaultdict(dict)
    end = datetime.combine(opened.date() + timedelta(days=1), time.min, KST)
    with ro_connect(ledger) as db:
        records = db.execute("SELECT time,data FROM events_v2 WHERE event='market_context' AND time>=? AND time<? ORDER BY time,rowid",
                             (opened.isoformat(), min(end, datetime.now(KST)).isoformat()))
        for stamp, raw in records:
            seen = _at(stamp)
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                continue
            series = data.get('market_bars') if isinstance(data, dict) else None
            if not isinstance(series, dict):
                continue
            for code, bars in series.items():
                if code not in symbols or not isinstance(bars, list):
                    continue
                for row in bars:
                    try:
                        at = datetime.strptime(row['bsop_time'], '%H%M%S').replace(
                            year=opened.year, month=opened.month, day=opened.day, tzinfo=KST)
                        close, low = float(row['stck_prpr']), float(row['stck_lwpr'])
                        if (seen and opened <= at < seen.replace(second=0, microsecond=0) - MINUTE
                                and at.second == 0 and row.get('market', 'KRX') == 'KRX'
                                and row.get('bsop_date', opened.strftime('%Y%m%d')) == opened.strftime('%Y%m%d')
                                and 0 < low <= close and isfinite(close)):
                            marks[code].setdefault(at, (close, low))
                    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
                        continue
    return marks


def actual_checkpoints(symbol, fills, bars, *, as_of=None):
    result = dict.fromkeys(('5', '10', '20'))
    as_of = as_of or datetime.now(KST)
    if not fills or fills[0].get('side') != 'BUY' or not (entered := _at(fills[0].get('time'))):
        return result
    for minutes in (5, 10, 20):
        target = entered + timedelta(minutes=minutes)
        if target > as_of:
            continue
        cash = Decimal(0)
        invested = Decimal(0)
        quantity = 0
        previous = entered
        invalid = False
        for fill in fills:
            when = _at(fill.get('time'))
            qty, price, side = fill.get('quantity'), fill.get('price'), fill.get('side')
            if (when is None or when < previous or type(qty) is not int or qty <= 0
                    or type(price) not in (int, float) or not isfinite(price) or price <= 0 or side not in ('BUY', 'SELL')):
                invalid = True
                break
            if when > target:
                break
            if quantity == 0 and invested:
                break
            amount = trade_value(symbol, side, qty, price)
            quantity += qty if side == 'BUY' else -qty
            if quantity < 0:
                break
            cash += amount if side == 'SELL' else -amount
            if side == 'BUY':
                invested += amount
            previous = when
        if invalid or quantity < 0 or invested <= 0:
            continue
        if quantity:
            mark_at = target.replace(second=0, microsecond=0) - MINUTE
            mark = bars.get(mark_at)
            if mark is None:
                continue
            cash += trade_value(symbol, 'SELL', quantity, mark[0])
        result[str(minutes)] = {'net_krw': round(cash), 'return_pct': round(float(cash / invested * 100), 4),
                                'drawdown_pct': None, 'remaining_quantity': quantity}
    return result


def study(root, day, *, full_session=False, budget=None):
    as_of = datetime.now(KST)
    opened = datetime.combine(day, time.fromisoformat(shifted('09:00', day)), KST)
    until = (datetime.combine(day, time.fromisoformat(shifted('15:30', day)), KST)
             if full_session else opened + WINDOW)
    ledger = root / 'trading-ledger.sqlite3'
    history_report = replay(root, day, symbols=None, include_selected=True, momentum=True)
    history = history_report['symbols']
    candidates = {}
    for symbol, tracked in history.items():
        times = [_at((tracked.get(key) or {}).get(field)) for key, field in (
            ('first_selected', 'time'), ('first_early_candidate', 'detected_at'),
            ('first_momentum_candidate', 'detected_at'))]
        seen = min((at for at in times if at is not None), default=None)
        if seen is not None and seen < until:
            candidates[symbol] = seen
    observed = entry_report(ledger, day)
    selected = compare_entries(candidates, observed['entry_candidates'], opened, until=until)
    checked = priority_rechecks(candidates, observed['entry_candidates'], opened, until=until)
    reported = {code for code, item in history.items() if code in candidates or item['fills']}
    marks = completed_marks(ledger, opened, reported)
    try:
        positions = ledger_positions(root, day)
    except FileNotFoundError:
        positions = []
    actual_fills = {(item['symbol'], item['entry_at']): item['baseline_fills'] for item in positions}
    result = {}
    for code in sorted(reported):
        tracked = history[code]
        buy = next((fill for fill in tracked['fills'] if fill['side'] == 'BUY'), None)
        baseline = ({**buy, 'checkpoints': actual_checkpoints(code, actual_fills.get((code, buy['time']), ()), marks[code],
                                                            as_of=as_of),
                     'one_share_price_path': checkpoint_returns(code, buy['price'], _at(buy['time']), marks[code])}
                    if buy else None)
        alternatives = selected.get(code, {})
        for entry in alternatives.values():
            entry['checkpoints'] = checkpoint_returns(code, entry['ask'], _at(entry['time']), marks[code])
        momentum = tracked.get('first_momentum_candidate')
        selected_at = _at((tracked['first_selected'] or {}).get('time'))
        accelerated_at = _at((momentum or {}).get('detected_at'))
        result[code] = {'first_ranked': tracked['first_ranked'], 'first_selected': tracked['first_selected'],
                        'first_early_candidate': tracked['first_early_candidate'], 'baseline': baseline,
                        'first_momentum_candidate': momentum, 'rechecks': checked.get(code),
                        'momentum_vs_jev_lead_seconds': round((selected_at - accelerated_at).total_seconds(), 3)
                        if selected_at and accelerated_at else None,
                        'alternatives': alternatives}
    report = {'day': day.isoformat(), 'orders_placed': False, 'entry_window_end': until.isoformat(),
            'candidate_observation_status': observed['status'], 'candidate_observations': len(observed['entry_candidates']),
            'momentum_rank_coverage': history_report['momentum_rank_coverage'],
            'symbols': result, 'valuation': {'baseline': 'recorded fills at confirmation time; remaining shares marked at completed close',
                                              'one_share_price_path': 'one share held to checkpoint, with costs and completed minute closes and lows'}}
    if budget is not None:
        from pullback_split_replay import compare

        report['post_entry'] = compare(day.isoformat(), positions, **budget,
                                       trend_runner=True, support_add=True)
    return report


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--day', required=True, type=date.fromisoformat)
    parser.add_argument('--full-session', action='store_true')
    parser.add_argument('--budget-krw', type=int, nargs=3, metavar=('TOTAL', 'ORDER_CAP', 'RISK_CAP'),
                        help='include a split and trailing-exit study starting at the actual recorded opening fill')
    opts = parser.parse_args()
    budget = (dict(zip(('total_krw', 'order_cap_krw', 'risk_cap_krw'), opts.budget_krw))
              if opts.budget_krw is not None else None)
    print(json.dumps(study(ROOT, opts.day, full_session=opts.full_session, budget=budget), ensure_ascii=False, indent=2))
