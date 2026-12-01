"""Pure, observation-only entry rules for independently comparable experiments."""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
from zoneinfo import ZoneInfo

KST = ZoneInfo('Asia/Seoul')


def _number(value):
    if isinstance(value, bool):
        raise ValueError('invalid numeric value')
    value = Decimal(str(value))
    if not value.is_finite():
        raise ValueError('invalid numeric value')
    return value


def _time(value):
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(parsed, datetime) or parsed.utcoffset() is None:
        raise ValueError('aware timestamp required')
    return parsed


def _result(status, reason, *, signal_time=None, level=None, close=None):
    return {'status': status, 'reason': reason, 'signal_time': signal_time,
            'level': level, 'close': close}


def _validated_bars(rows, now):
    if not isinstance(rows, list):
        raise ValueError('bars unavailable')
    checked = []
    for row in rows:
        end = _time(row['time'])
        received = _time(row['received_at'])
        opening, high, low, close, volume = (_number(row[key]) for key in
                                              ('open', 'high', 'low', 'close', 'volume'))
        if (end > now or received > now or received < end or end.astimezone(KST).date() != now.astimezone(KST).date()
                or min(opening, low, close) <= 0 or volume < 0
                or not low <= min(opening, close) <= max(opening, close) <= high
                or (checked and end <= checked[-1]['end'])):
            raise ValueError('invalid bar')
        checked.append({'end': end, 'open': opening, 'high': high, 'low': low,
                        'close': close, 'volume': volume})
    return checked


def evaluate_opening(now, market_open, bars, ask, open_price):
    """Evaluate the opening guard, independently of later trading signals."""
    try:
        now, market_open = _time(now), _time(market_open)
        if now < market_open or now.astimezone(KST).date() != market_open.astimezone(KST).date():
            return _result('unknown', 'outside_session')
        rows = _validated_bars(bars, now)
        if not rows:
            return _result('wait', 'opening_no_bars')
        if not timedelta(0) <= now - rows[-1]['end'] <= timedelta(minutes=2):
            return _result('unknown', 'bar_stale')
        ask = _number(ask)
        if ask <= 0:
            raise ValueError('invalid quote')
        if now - market_open < timedelta(minutes=10) and len(rows) == 1:
            opening = _number(open_price)
            if opening <= 0:
                raise ValueError('invalid open')
            if ask < opening:
                return _result('wait', 'opening_below_open')
        return _result('pass', 'opening_allowed')
    except (ValueError, TypeError, KeyError, InvalidOperation, ArithmeticError):
        return _result('unknown', 'data_unavailable')


def evaluate_signal(bars, now, ask, market_relative_pct, *, kind, volume_mode,
                    max_premium_pct=0.5, reference_time=None, previous_signal=None,
                    invalidation='strict_close'):
    """Judge only observed completed candles; no data fetching or order decisions."""
    return signal_evaluator(bars, now, ask, market_relative_pct)(
        kind=kind, volume_mode=volume_mode, max_premium_pct=max_premium_pct,
        reference_time=reference_time, previous_signal=previous_signal, invalidation=invalidation)


def signal_evaluator(bars, now, ask, market_relative_pct):
    """Prepare one observation for all policy variants evaluated in its own round."""
    try:
        now = _time(now)
        ask = _number(ask)
        if ask <= 0:
            raise ValueError('invalid quote')
        if market_relative_pct is None:
            return lambda **options: _result('unknown', 'market_unavailable')
        relative = _number(market_relative_pct)
        rows = _validated_bars(bars, now)
    except (ValueError, TypeError, KeyError, InvalidOperation, ArithmeticError):
        return lambda **options: _result('unknown', 'data_unavailable')
    return partial(_evaluate_prepared, rows, now, ask, relative)


def _evaluate_prepared(rows, now, ask, relative, *, kind, volume_mode,
                       max_premium_pct=0.5, reference_time=None, previous_signal=None,
                       invalidation='strict_close', max_base_range_pct=None):
    try:
        cap = _number(max_premium_pct)
        if not 0 <= cap <= 100 or kind not in ('recovery', 'flat', 'breakout'):
            raise ValueError('invalid signal')
        if volume_mode not in ('current', 'next') or invalidation not in ('strict_close', 'level_break'):
            raise ValueError('invalid mode')
        if len(rows) < (2 if kind == 'recovery' else 4):
            return _result('unknown', 'data_unavailable')
        if now - rows[-1]['end'] > timedelta(minutes=2):
            return _result('unknown', 'bar_stale')
        if kind == 'breakout' and relative <= 0:
            return _result('wait', 'market_not_strong')

        if previous_signal is not None:
            signal_at = _time(previous_signal['signal_time'])
            level = _number(previous_signal['level'])
            close = _number(previous_signal['close'])
            matches = [index for index, row in enumerate(rows) if row['end'] == signal_at]
            if len(matches) != 1 or signal_at > now:
                return _result('unknown', 'signal_unavailable')
            index = matches[0]
            signal_row = rows[index]
            if signal_row['close'] != close:
                return _result('unknown', 'signal_unavailable')
            later = rows[index + 1:]
            if volume_mode == 'next' and any(row['low'] < level for row in later):
                return _result('wait', 'signal_level_lost',
                               signal_time=signal_at.isoformat(), level=float(level), close=float(close))
            if later and (any(row['close'] < close for row in later) if invalidation == 'strict_close'
                          else any(row['close'] < level for row in later)):
                return _result('wait', 'signal_close_weakened' if invalidation == 'strict_close' else 'signal_level_lost',
                               signal_time=signal_at.isoformat(), level=float(level), close=float(close))
        else:
            index = len(rows) - 1
            signal_row = rows[index]
            prior = rows[index - 1]
            if kind == 'recovery':
                level = prior['high']
                if not (signal_row['low'] > prior['low'] and signal_row['close'] > level):
                    return _result('wait', 'recovery_not_confirmed')
            else:
                window = rows[index - 3:index]
                level = max(row['high'] for row in window)
                if max_base_range_pct is not None:
                    base_low = min(row['low'] for row in window)
                    if (level / base_low - 1) * 100 > _number(max_base_range_pct):
                        return _result('wait', 'base_too_wide')
                if signal_row['close'] <= level:
                    return _result('wait', 'breakout_not_confirmed')
                if kind == 'flat' and signal_row['low'] <= min(row['low'] for row in window):
                    return _result('wait', 'support_not_held')
            close, signal_at = signal_row['close'], signal_row['end']

        first_needed = index - (1 if kind == 'recovery' else 3)
        if first_needed < 0:
            return _result('unknown', 'signal_unavailable')
        relevant_rows = rows[first_needed:]
        if any(b['end'] - a['end'] != timedelta(minutes=1)
               for a, b in zip(relevant_rows, relevant_rows[1:])):
            return _result('unknown', 'bar_gap')
        if reference_time is not None and rows[first_needed]['end'] <= _time(reference_time):
            return _result('wait', 'signal_before_reference')
        detail = {'signal_time': signal_at.isoformat(), 'level': float(level), 'close': float(close)}
        if now - signal_at > timedelta(minutes=2):
            return _result('unknown', 'signal_stale', **detail)
        if ask < level:
            return _result('wait', 'quote_below_level', **detail)
        if ask > close * (1 + cap / 100):
            return _result('wait', 'quote_too_high', **detail)
        if index < 1:
            return _result('unknown', 'volume_unavailable', **detail)
        if rows[index - 1]['volume'] <= 0 or signal_row['volume'] <= 0:
            return _result('unknown', 'volume_unavailable', **detail)
        if volume_mode == 'current' and signal_row['volume'] < rows[index - 1]['volume']:
            return _result('wait', 'volume_not_recovered', **detail)
        if volume_mode == 'next':
            if len(rows) <= index + 1:
                return _result('wait', 'volume_confirmation_pending', **detail)
            if rows[index + 1]['volume'] <= 0:
                return _result('unknown', 'volume_unavailable', **detail)
            if rows[index + 1]['volume'] < rows[index - 1]['volume']:
                return _result('wait', 'volume_not_recovered', **detail)
        return _result('pass', 'signal_confirmed', **detail)
    except (ValueError, TypeError, KeyError, IndexError, InvalidOperation, ArithmeticError):
        return _result('unknown', 'data_unavailable')
