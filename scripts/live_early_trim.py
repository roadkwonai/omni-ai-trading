"""Build an early reduction from confirmed fills and already retrieved completed bars."""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import re
import sqlite3

from profit_fade import WeaknessEvidence
from profit_ladder import Action

TRIGGER = re.compile(r'^(early_profit_trim|early_loss_trim):([1-9][0-9]*)$')


def is_early_trigger(trigger):
    return isinstance(trigger, str) and TRIGGER.fullmatch(trigger) is not None


def progress(db, symbol, quantity):
    """Reconstruct the current position without assuming an unconfirmed fill or sell reason."""
    try:
        left, rows = quantity, []
        if type(left) is not int or left < 2:
            return None
        fills = db.execute(
            "SELECT f.side,f.quantity,t.trigger,i.status,i.qty FROM fills f "
            "LEFT JOIN sell_order_triggers t ON t.order_id=f.order_id "
            "LEFT JOIN intents i ON i.id=f.order_id WHERE f.symbol=? ORDER BY f.rowid DESC", (symbol,))
        for side, qty, trigger, status, intent_qty in fills:
            if type(qty) is not int or qty <= 0 or side not in ('BUY', 'SELL'):
                return None
            rows.append((side, qty, trigger, status, intent_qty))
            left += qty if side == 'SELL' else -qty
            if left <= 0:
                break
        if left:
            return None
        early, reason, goal, first = 0, None, None, False
        for side, qty, trigger, status, intent_qty in reversed(rows):
            if side == 'BUY':
                if early:
                    return None
                continue
            if trigger == 'take_profit':
                first = True
            elif is_early_trigger(trigger):
                match = TRIGGER.fullmatch(trigger)
                stage, target = match.group(1), int(match.group(2))
                if first or status != 'terminal' or type(intent_qty) is not int or intent_qty < qty:
                    return None
                if reason is not None and (reason != stage or goal != target):
                    return None
                reason, goal, early = stage, target, early + qty
            elif trigger not in ('risk', 'manual', 'model'):
                return None
        if first:
            return None
        if reason is None:
            goal = min(quantity - 1, max(1, quantity * 33 // 100))
            return None, goal, goal
        if early > goal:
            return None
        return reason, min(quantity - 1, goal - early), goal
    except (sqlite3.Error, TypeError, ValueError):
        return None


def holding_weakness(rows, now, opinions):
    """Bars are already validated by valid_bars; preserve local completed-minute boundaries."""
    try:
        latest, previous = rows[:2]
        t0, t1 = [datetime.strptime(now.strftime('%Y%m%d') + r['bsop_time'], '%Y%m%d%H%M%S')
                  .replace(tzinfo=now.tzinfo) for r in (latest, previous)]
        end = t0 + timedelta(minutes=1)
        if t0 - t1 != timedelta(minutes=1) or not timedelta(0) <= now - end <= timedelta(minutes=3):
            return None
        low0, low1 = (Decimal(str(r['stck_lwpr'])) for r in (latest, previous))
        high0, high1 = (Decimal(str(r['stck_hgpr'])) for r in (latest, previous))
        if any(not v.is_finite() or v <= 0 for v in (low0, low1, high0, high1)):
            return None
        if low0 > high0 or low1 > high1:
            return None
        latest_sells = []
        for stamp, choice in opinions:
            if stamp.tzinfo is None or not timedelta(0) <= now - stamp <= timedelta(seconds=180):
                continue
            if choice == 'HOLD':
                latest_sells = []
            elif choice == 'SELL':
                latest_sells.append(stamp.timestamp())
        return WeaknessEvidence(end.timestamp(), low0 < low1, high0 < high1,
                                jev_sell_at=tuple(latest_sells[-2:]))
    except (ValueError, KeyError, TypeError, InvalidOperation, IndexError):
        return None


def eligible_reason(avg, bid, peak, weakness, now):
    if not weakness or not weakness.price_weak(now.timestamp()):
        return None
    try:
        avg, bid, peak = (Decimal(str(value)) for value in (avg, bid, peak))
        if any(not value.is_finite() or value <= 0 for value in (avg, bid, peak)):
            return None
        if (peak >= avg * Decimal('1.01') and peak - bid >= (peak - avg) * Decimal('0.6')
                and bid * Decimal('.999') > avg * Decimal('1.001')):
            return 'early_profit_trim'
        if bid <= avg * Decimal('.9975') and weakness.loss_supported(now.timestamp()):
            return 'early_loss_trim'
    except (TypeError, ValueError, OverflowError, InvalidOperation):
        pass
    return None


def early_action(db, symbol, quantity, avg, bid, peak, weakness, now):
    reason = eligible_reason(avg, bid, peak, weakness, now)
    if reason is None:
        return None
    state = progress(db, symbol, quantity)
    if state is None:
        return None
    existing, remaining, goal = state
    return (Action('SELL', reason, remaining), goal) if remaining > 0 and existing in (None, reason) else None


def recent_opinions(path, symbol, now):
    """Read bounded local decision history. Missing or ambiguous rows never supply a second SELL."""
    import json
    from pathlib import Path

    try:
        path = Path(path)
        with path.open('rb') as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 2 * 1024 * 1024))
            raw = stream.read().decode('utf-8', errors='replace')
        lines = raw.splitlines()
        if size > 2 * 1024 * 1024:
            lines = lines[1:]
        result = []
        for line in lines:
            try:
                item = json.loads(line)
                if item.get('event') != 'jev_holding_decision' or item.get('symbol') != symbol:
                    continue
                stamp = datetime.fromisoformat(item['time'])
                choice = item.get('choice')
                if stamp.tzinfo is not None and timedelta(0) <= now - stamp <= timedelta(seconds=180) and choice in ('SELL', 'HOLD'):
                    result.append((stamp, choice))
            except (ValueError, TypeError, AttributeError):
                continue
        return sorted(result, key=lambda row: row[0])[-2:]
    except OSError:
        return []
