"""First pullback and recovery using a prior ranking snapshot and completed KRX bars."""
from datetime import datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

KST = ZoneInfo('Asia/Seoul')
MAX_CANDIDATE_AGE = timedelta(minutes=25)
MAX_SNAPSHOT_AGE = timedelta(minutes=8)
MIN_ADVANCE = .003
MIN_PULLBACK = .003
MAX_PULLBACK = .02
MAX_ASK_GAP = .005
MAX_ANCHOR_EXTENSION = .02


def _number(value):
    try:
        if isinstance(value, bool):
            return None
        result = float(value)
        return result if isfinite(result) and result > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _stamp(value):
    try:
        result = datetime.fromisoformat(value)
        return result.astimezone(KST) if result.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def evaluate(candidate, rows, now, *, ask=None, observation_only=False):
    """Assess only a first recovery provable from observations available by ``now``.

    Rows without a date must already have passed the current-session KRX bar validator.
    ``bar_at`` is the source timestamp. A full additional minute is allowed before use.
    """
    if not isinstance(now, datetime) or now.utcoffset() is None or not isinstance(candidate, dict):
        return {'status': 'unknown', 'reason': 'candidate_unavailable'}
    now = now.astimezone(KST)
    first, observed, anchor = _stamp(candidate.get('first_seen')), _stamp(candidate.get('observed_at')), _number(candidate.get('first_price'))
    if (first is None or observed is None or anchor is None or first.date() != now.date()
            or observed.date() != now.date() or not first <= observed <= now or now < first):
        return {'status': 'unknown', 'reason': 'candidate_unavailable'}
    if now - first > MAX_CANDIDATE_AGE or (not observation_only and now - observed > MAX_SNAPSHOT_AGE):
        return {'status': 'expired', 'reason': 'candidate_stale'}
    first_minute = first.replace(second=0, microsecond=0)
    first_bar = first_minute if first == first_minute else first_minute + timedelta(minutes=1)
    cutoff = now.replace(second=0, microsecond=0) - timedelta(minutes=1)
    if first_bar >= cutoff:
        return {'status': 'wait', 'reason': 'first_completed_bar_pending'}
    if not isinstance(rows, list) or not rows:
        return {'status': 'unknown', 'reason': 'bars_unavailable'}
    parsed, previous = [], None
    try:
        for row in rows:
            if not isinstance(row, dict) or row.get('bsop_date', now.strftime('%Y%m%d')) != now.strftime('%Y%m%d'):
                return {'status': 'unknown', 'reason': 'bars_invalid'}
            if row.get('market', 'KRX') != 'KRX':
                return {'status': 'unknown', 'reason': 'bars_invalid'}
            raw_time = row['bsop_time']
            if not isinstance(raw_time, str) or len(raw_time) != 6 or not raw_time.isdigit() or not raw_time.endswith('00'):
                return {'status': 'unknown', 'reason': 'bars_invalid'}
            at = datetime.strptime(now.strftime('%Y%m%d') + raw_time, '%Y%m%d%H%M%S').replace(tzinfo=KST)
            if previous is not None and at >= previous:
                return {'status': 'unknown', 'reason': 'bars_order'}
            previous = at
            if at > now.replace(second=0, microsecond=0):
                return {'status': 'unknown', 'reason': 'bars_incomplete'}
            if at >= cutoff:
                continue
            op, high, low, close, volume = (_number(row.get(key)) for key in
                                             ('stck_oprc', 'stck_hgpr', 'stck_lwpr', 'stck_prpr', 'vol'))
            no_trades = observation_only and row.get('vol') in ('0', 0) and not isinstance(row.get('vol'), bool) and op == high == low == close
            if None in (op, high, low, close) or (volume is None and not no_trades) or low > min(op, close) or high < max(op, close):
                return {'status': 'unknown', 'reason': 'bars_invalid'}
            parsed.append((at, high, low, close, no_trades))
    except (KeyError, TypeError, ValueError, OverflowError):
        return {'status': 'unknown', 'reason': 'bars_invalid'}
    if not parsed or now - parsed[0][0] > timedelta(minutes=4):
        return {'status': 'unknown', 'reason': 'bars_stale'}
    candles = [row for row in reversed(parsed) if row[0] >= first]
    if not candles or candles[0][0] > first_minute + timedelta(minutes=1):
        return {'status': 'unknown', 'reason': 'history_unavailable'}
    if any(b[0] - a[0] != timedelta(minutes=1) for a, b in zip(candles, candles[1:])):
        return {'status': 'unknown', 'reason': 'bars_gap'}
    peak, pullback, first_pullback = anchor, None, None
    for index, (at, high, low, close, no_trades) in enumerate(candles):
        if no_trades:
            continue
        if pullback is None:
            if peak >= anchor * (1 + MIN_ADVANCE) and low <= peak * (1 - MIN_PULLBACK):
                if low < peak * (1 - MAX_PULLBACK) or low < anchor * .99:
                    return {'status': 'expired', 'reason': 'pullback_too_deep'}
                pullback = (at, high, low)
                first_pullback = at
            else:
                peak = max(peak, high)
            continue
        if low < peak * (1 - MAX_PULLBACK) or low < anchor * .99:
            return {'status': 'expired', 'reason': 'pullback_too_deep'}
        if low > pullback[2] and close > pullback[1]:
            evidence = {'trigger_price': close, 'bar_at': at.isoformat(),
                        'pullback_at': first_pullback.isoformat(), 'trough_at': pullback[0].isoformat(),
                        'pullback_low': pullback[2]}
            if index != len(candles) - 1:
                return {'status': 'expired', 'reason': 'first_recovery_passed', **evidence}
            if close > anchor * (1 + MAX_ANCHOR_EXTENSION):
                return {'status': 'expired', 'reason': 'anchor_extension'}
            if ask is not None:
                order_price = _number(ask)
                if order_price is None:
                    return {'status': 'unknown', 'reason': 'ask_unavailable'}
                if order_price > anchor * (1 + MAX_ANCHOR_EXTENSION):
                    return {'status': 'wait', 'reason': 'anchor_extension', **evidence}
                if abs(order_price / close - 1) > MAX_ASK_GAP:
                    return {'status': 'wait', 'reason': 'ask_outside_recovery'}
            return {'status': 'ready', 'reason': 'first_pullback_recovered', **evidence}
        if low <= pullback[2]:
            pullback = (at, high, low)
    return {'status': 'wait', 'reason': 'recovery_unconfirmed' if pullback else 'pullback_unconfirmed'}
