"""Early momentum candidates derived solely from consecutive ranking snapshots."""
from datetime import datetime, timedelta
from math import isfinite
import re
from zoneinfo import ZoneInfo

KST = ZoneInfo('Asia/Seoul')
MAX_GAP = timedelta(minutes=8)
MAX_ANCHOR_AGE = timedelta(minutes=25)
MAX_CANDIDATES = 3


def _time(value):
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(KST) if at.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _number(value):
    return type(value) in (int, float) and abs(value) < 1e15 and isfinite(value)


def discover(previous, current, market=None, *, limit=MAX_CANDIDATES):
    """Return early candidates with same-session anchors and no external data access."""
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return {}
    before = _time(previous.get('early_scan_time') or previous.get('time'))
    now = _time(current.get('early_scan_time') or current.get('time'))
    if (not before or not now or before.date() != now.date() or not timedelta(0) < now-before <= MAX_GAP
            or not '09:00' <= now.strftime('%H:%M') < '15:20'):
        return {}
    earlier = previous.get('early_scan_rows') or previous.get('rows') or {}
    later = current.get('early_scan_rows') or current.get('rows') or {}
    saved = previous.get('early_candidates') or {}
    if not all(isinstance(x, dict) for x in (earlier, later, saved)):
        return {}
    market_at = _time((market or {}).get('time')) if isinstance(market, dict) else None
    market = market if market_at and timedelta(0) <= now-market_at <= MAX_GAP else {}
    indices = market.get('indices') or {}
    themes = market.get('themes')
    groups = themes.get('groups') or [] if isinstance(themes, dict) else []
    groups = groups if isinstance(groups, list) else []
    sectors = {item['group']: item.get('change_pct') for item in groups
               if isinstance(item, dict) and isinstance(item.get('group'), str)}
    prior_themes = previous.get('theme_picks')
    memberships = {row['code']: row['group'] for row in prior_themes
                   if isinstance(row, dict) and isinstance(row.get('code'), str) and isinstance(row.get('group'), str)
                   } if isinstance(prior_themes, list) else {}
    candidates = {}
    for code, row in later.items():
        old = earlier.get(code)
        if not isinstance(code, str) or not re.fullmatch(r'[0-9][0-9A-Z]{5}', code):
            continue
        if not isinstance(row, dict) or not isinstance(old, dict):
            continue
        values = [item.get(field) for item in (old, row) for field in ('price', 'change_pct', 'volume', 'value_mil')]
        if not all(_number(value) for value in values):
            continue
        if any(item['price'] <= 0 or item['volume'] <= 0 or item['value_mil'] < 0 for item in (old, row)):
            continue
        source = row.get('source') or current.get('quote_source')
        old_source = old.get('source') or previous.get('quote_source')
        if source not in ('nh', 'kiwoom') or source != old_source:
            continue
        if row['volume'] < old['volume'] or row['value_mil'] < old['value_mil']:
            continue
        index = row.get('index')
        if not isinstance(index, str) or not index.upper().startswith(('KOSPI', 'KOSDAQ')):
            continue
        index_name = 'KOSDAQ' if index.upper().startswith('KOSDAQ') else 'KOSPI'
        index_data = indices.get(index_name) if isinstance(indices, dict) else None
        benchmark = index_data.get('change_pct') if isinstance(index_data, dict) else None
        benchmark = benchmark if _number(benchmark) else None
        group = row.get('theme_group') or memberships.get(code)
        sector = sectors.get(group) if isinstance(group, str) else None
        sector = sector if _number(sector) else None
        anchor = saved.get(code)
        anchor_time = _time(anchor.get('first_seen')) if isinstance(anchor, dict) else None
        retained = (anchor_time and timedelta(0) <= now-anchor_time <= MAX_ANCHOR_AGE
                    and anchor.get('source') == source and _number(anchor.get('first_price'))
                    and anchor['first_price'] > 0)
        if not retained:
            if (not 0 < row['change_pct'] <= 12 or row['price'] <= old['price']
                    or row['volume'] <= old['volume'] or row['value_mil'] <= old['value_mil']
                    or (benchmark is not None and row['change_pct'] <= benchmark)):
                continue
        elif not 0 < row['change_pct'] <= 12:
            continue
        candidates[code] = {
            'first_seen': anchor_time.isoformat() if retained else now.isoformat(),
            'first_price': anchor['first_price'] if retained else row['price'],
            'observed_at': now.isoformat(), 'price': row['price'], 'change_pct': row['change_pct'],
            'value_delta_mil': row['value_mil']-old['value_mil'], 'volume_delta': row['volume']-old['volume'],
            'value_per_min_mil': round((row['value_mil']-old['value_mil']) / ((now-before).total_seconds() / 60), 2),
            'relative_value_rate_pct': round(100*(row['value_mil']-old['value_mil']) / max(old['value_mil'], 1)
                                             / ((now-before).total_seconds() / 60), 3),
            'change_acceleration_pp': round(row['change_pct']-old['change_pct'], 3),
            'market_change_pct': benchmark, 'sector_change_pct': sector, 'source': source, 'index': index,
            'market_relative_pp': round(row['change_pct']-benchmark, 3) if benchmark is not None else None,
            'sector_relative_pp': round(row['change_pct']-sector, 3) if sector is not None else None,
        }
    ordered = sorted(candidates, key=lambda code: (-candidates[code]['change_acceleration_pp'],
                                                   -candidates[code]['relative_value_rate_pct'],
                                                   candidates[code]['change_pct'], code))
    return {code: candidates[code] for code in ordered[:limit]}


def discover_accelerating(oldest, previous, current, market=None):
    """Rank current turnover acceleration against the preceding interval of the same feed."""
    if not all(isinstance(snapshot, dict) for snapshot in (oldest, previous, current)):
        return {}
    first = _time(oldest.get('early_scan_time') or oldest.get('time'))
    middle = _time(previous.get('early_scan_time') or previous.get('time'))
    if not first or not middle or first.date() != middle.date() or not timedelta(0) < middle - first <= MAX_GAP:
        return {}
    def scan_rows(snapshot):
        raw = snapshot.get('early_scan_rows')
        if isinstance(raw, dict):
            return raw
        rows = snapshot.get('rows')
        return {code: row for code, row in rows.items()
                if isinstance(row, dict) and row.get('source') in ('nh', 'kiwoom')} if isinstance(rows, dict) else {}

    old, prior, latest = map(scan_rows, (oldest, previous, current))
    candidates = discover({**previous, 'rows': {}, 'early_scan_rows': prior, 'early_candidates': {}},
                          {**current, 'rows': {}, 'early_scan_rows': latest}, market, limit=None)
    result = {}
    for code, item in candidates.items():
        earlier, later = old.get(code), prior.get(code)
        if not isinstance(earlier, dict) or not isinstance(later, dict):
            continue
        source = earlier.get('source') or oldest.get('quote_source')
        values = (earlier.get('value_mil'), later.get('value_mil'), earlier.get('volume'), later.get('volume'))
        if source != item['source'] or not all(_number(v) and v >= 0 for v in values):
            continue
        old_value, value, old_volume, volume = values
        if value <= old_value or volume <= old_volume:
            continue
        prior_rate = (value - old_value) / ((middle - first).total_seconds() / 60)
        rate = item['value_per_min_mil']
        if rate > prior_rate:
            result[code] = {**item, 'previous_value_per_min_mil': round(prior_rate, 2),
                            'value_acceleration_ratio': round(rate / prior_rate, 4)}
    ranked = sorted(result, key=lambda code: (-result[code]['value_acceleration_ratio'],
                                               -result[code]['change_acceleration_pp'], code))
    return {code: result[code] for code in ranked[:MAX_CANDIDATES]}
