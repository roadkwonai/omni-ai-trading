"""Check evidence for research on retaining part of a profitable fade exit."""
from datetime import datetime, timedelta
from math import isfinite

from profit_ladder_evidence import KST, _number, _recent

FADE_FILL_WINDOW = timedelta(minutes=2)


def valid_fade_sequence(observed, risk, filled):
    return (observed is not None and risk is not None and filled is not None
            and observed <= risk <= filled <= observed + FADE_FILL_WINDOW)


def evaluate_fade_support(now, symbol, rows, quote, view, movers):
    """Use the already-read KRX chart, current book and timestamped market snapshots."""
    def outcome(status, reason, **fields):
        return {'status': status, 'reason': reason, **fields}

    try:
        if now.utcoffset() is None or quote.get('iem_cd') != symbol:
            return outcome('unknown', 'quote_unavailable')
        now = now.astimezone(KST)
        day = now.strftime('%Y%m%d')
        book = datetime.combine(now.date(), datetime.strptime(quote['hoga_bsop_hour'], '%H:%M:%S').time(), KST)
        if not timedelta(0) <= now - book <= timedelta(seconds=30):
            return outcome('unknown', 'quote_stale')
        bid, previous = (_number(quote.get(key)) for key in ('bidp', 'stck_prdy_clpr'))
        if not bid or not previous or min(bid, previous) <= 0:
            return outcome('unknown', 'quote_figures_unavailable')
        if not isinstance(rows, list) or len(rows) < 6:
            return outcome('unknown', 'bars_unavailable')
        bars = rows[:6]
        if any(row.get('bsop_date', day) != day or row.get('market', 'KRX') != 'KRX' for row in bars):
            return outcome('unknown', 'bars_session_mismatch')
        times = [datetime.strptime(day + row['bsop_time'], '%Y%m%d%H%M%S').replace(tzinfo=KST) for row in bars]
        if (not timedelta(minutes=1) <= now - times[0] <= timedelta(minutes=4)
                or any(a - b != timedelta(minutes=1) for a, b in zip(times, times[1:]))):
            return outcome('unknown', 'bars_stale_or_gap')
        closes, lows, volumes = ([_number(row.get(key)) for row in bars]
                                 for key in ('stck_prpr', 'stck_lwpr', 'vol'))
        if (any(v is None or v <= 0 for series in (closes, lows, volumes) for v in series)
                or any(low > close for low, close in zip(lows, closes))):
            return outcome('unknown', 'bars_invalid')
        if not _recent(view.get('as_of'), now, 360, local_minutes=True) or not _recent(movers.get('time'), now, 360):
            return outcome('unknown', 'market_or_ranking_stale')
        info = (movers.get('rows') or {}).get(symbol) or {}
        index = str(info.get('index', '')).upper()
        index_name = '코스피' if index.startswith('KOSPI') else '코스닥' if index.startswith('KOSDAQ') else None
        index_view = view.get(index_name) or {}
        market = _number(index_view.get('today_change_pct'))
        if market is None or index_view.get('stale_reused_from'):
            return outcome('unknown', 'market_unavailable')
        groups = {item.get('group') for item in movers.get('theme_picks') or []
                  if isinstance(item, dict) and item.get('code') == symbol and isinstance(item.get('group'), str)}
        sector_moves = view.get('theme_groups_today_pct') or {}
        changes = [value for group in groups if (value := _number(sector_moves.get(group))) is not None]
        if not changes:
            return outcome('unknown', 'sector_unavailable')
        turnover = [close * volume for close, volume in zip(closes, volumes)]
        support = min(lows[3:])
        ratio = sum(turnover[:3]) / sum(turnover[3:])
        relative = (bid / previous - 1) * 100 - market
        sector_relative = max(changes) - market
        if not all(isfinite(value) for value in (ratio, relative, sector_relative)):
            return outcome('unknown', 'evidence_invalid')
        market_at = datetime.fromisoformat(view['as_of'])
        market_at = market_at.replace(tzinfo=KST) if market_at.utcoffset() is None else market_at
        details = {'support_price': support, 'turnover_ratio': round(ratio, 4),
                   'market_relative_pp': round(relative, 4), 'sector_relative_pp': round(sector_relative, 4),
                   'bar_at': times[0].isoformat(), 'market_at': market_at.isoformat(),
                   'ranking_at': movers['time'], 'quote_at': book.isoformat()}
        if bid <= support or min(lows[:3]) < support:
            return outcome('weak', 'support_lost', **details)
        if max(changes) <= 0 or market < 0 or relative <= 0 or sector_relative <= 0 or ratio < 1:
            return outcome('weak', 'strength_not_confirmed', **details)
        return outcome('confirmed', 'relative_strength_and_support', **details)
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
        return outcome('unknown', 'evidence_invalid')
