"""Small, read-only opening and fresh-candle observations for the paper runner."""
from datetime import datetime, timedelta
from pathlib import Path
import re


_SEEN = {}
_LAST_IPO = {}


def fresh_bar(root, route, code, rows, now):
    if not rows:
        return None
    row = rows[0]
    try:
        end = datetime.strptime(now.strftime('%Y%m%d') + row['bsop_time'], '%Y%m%d%H%M%S').replace(tzinfo=now.tzinfo)
        end += timedelta(minutes=1)
        if row.get('market', 'KRX') != 'KRX' or row.get('bsop_date', now.strftime('%Y%m%d')) != now.strftime('%Y%m%d'):
            return None
        if not timedelta(0) <= now - end <= timedelta(minutes=3):
            return None
    except (KeyError, ValueError, TypeError):
        return None
    key = (Path(root), route, code)
    if key in _SEEN and _SEEN[key] >= end:
        return None
    if len(_SEEN) >= 256:
        _SEEN.pop(next(iter(_SEEN)))
    _SEEN[key] = end
    return end.isoformat()


def observe_ipo(root, now, minute, *, read_bars, record):
    from new_listings import preopen_rows
    from session_times import minutes, shifted
    elapsed = minute - minutes(shifted('09:00', now.date()))
    if not 2 <= elapsed <= 60:
        return
    rows = preopen_rows(root, now)
    if not rows:
        return
    key = Path(root)
    slot = (now.date(), minute)
    if _LAST_IPO.get(key) == slot:
        return
    _LAST_IPO[key] = slot
    listings = sorted((r for r in rows if isinstance(r, dict)
                       and isinstance(r.get('code'), str) and re.fullmatch(r'[0-9][0-9A-Z]{5}', r['code'])
                       and isinstance(r.get('listed'), str) and re.fullmatch(r'\d{8}', r['listed'])
                       and r['listed'] <= now.strftime('%Y%m%d')),
                      key=lambda r: r['listed'], reverse=True)[:3]
    if not listings:
        return
    item = listings[(elapsed - 1) % len(listings)]
    code = item['code']
    bars = read_bars(code)
    if end := fresh_bar(root, 'ipo', code, bars, now):
        record(root, 'ipo_open_observation', symbol=code, bar_end=end, listed=item['listed'],
               offer_price=item.get('offer_price'), market_bars={code: bars})
