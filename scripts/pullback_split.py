"""Pure sizing and completed-bar signals for isolated pullback comparisons."""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

WEIGHTS = {'small_first': (35,), 'three': (35, 33, 32), 'six': (35, 13, 13, 13, 13, 13)}


def _decimal(value):
    if isinstance(value, bool):
        raise ValueError('boolean is not a numeric value')
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError('non-finite number')
    return result


def plan_preview(total_krw, ask, order_cap_krw, preferred):
    """Preview the budget's whole-share stages before checking depth and account risk."""
    if preferred not in WEIGHTS:
        raise ValueError('invalid split plan')
    try:
        total, price, cap = map(_decimal, (total_krw, ask, order_cap_krw))
        if min(total, price, cap) > 0:
            options = ('six', 'three', 'small_first')[('six', 'three', 'small_first').index(preferred):]
            for option in options:
                quantities = [int(min(total * weight / 100, cap) // price) for weight in WEIGHTS[option]]
                if all(quantities):
                    return {'stages': len(quantities), 'quantities': quantities}
    except (InvalidOperation, ValueError, TypeError, ArithmeticError):
        pass
    return {'stages': 0, 'quantities': []}


def stage_quantity(total_krw, weight, ask, remaining_krw, order_cap_krw, *, ask_qty,
                   cash_krw, risk_room_krw, stop_price, fee_pct=0.0, slippage_pct=0.0):
    """Whole shares bounded by allocation, quote depth, cash and modeled stop loss."""
    try:
        total, portion, price, remaining, cap, depth, cash, room, stop, fee, slip = map(
            _decimal, (total_krw, weight, ask, remaining_krw, order_cap_krw, ask_qty,
                       cash_krw, risk_room_krw, stop_price, fee_pct, slippage_pct))
        if (total <= 0 or not 0 < portion <= 100 or price <= 0 or stop <= 0 or stop >= price
                or min(remaining, cap, depth, cash, room, fee, slip) < 0
                or depth != depth.to_integral_value()):
            return 0
        per_share_loss = price - stop + price * (fee + slip) / 100
        effective_cost = price * (1 + fee / 100)
        allocation = min(total * portion / 100, remaining, cap)
        return int(min(allocation // price, cash // effective_cost, depth, room // per_share_loss))
    except (InvalidOperation, ValueError, TypeError, ArithmeticError):
        return 0


def _time(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('timezone-aware time required')
    return value


def recovery(bars, last_fill_at, last_fill_price, now, ask, *, step_pct=0.7, max_ask_gap_pct=0.5):
    """Return the latest completed recovery-bar time only for a distinct new dip."""
    try:
        fill_at, current = _time(last_fill_at), _time(now)
        price, offer, step, gap = map(_decimal, (last_fill_price, ask, step_pct, max_ask_gap_pct))
        if price <= 0 or offer <= 0 or not 0 < step < 100 or gap < 0 or len(bars) < 2:
            return None
        dip, rebound = bars[-2:]
        dip_time, rebound_time = _time(dip['time']), _time(rebound['time'])
        if (not fill_at < dip_time < rebound_time <= current
                or rebound_time - dip_time != timedelta(minutes=1)
                or current - rebound_time > timedelta(minutes=2)):
            return None
        dip_open, dip_high, dip_low, dip_close = map(_decimal, (dip['open'], dip['high'], dip['low'], dip['close']))
        opening, high, low, close = map(_decimal, (rebound['open'], rebound['high'], rebound['low'], rebound['close']))
        if (min(dip_open, dip_low, dip_close, opening, low, close) <= 0
                or not dip_low <= min(dip_open, dip_close) <= max(dip_open, dip_close) <= dip_high
                or not low <= min(opening, close) <= max(opening, close) <= high):
            return None
        if (dip_low <= price * (1 - step / 100) and low > dip_low and close > dip_high
                and offer <= close * (1 + gap / 100)):
            return rebound_time.isoformat()
    except (KeyError, IndexError, TypeError, ValueError, InvalidOperation, ArithmeticError):
        return None
    return None
