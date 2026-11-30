"""Build strength evidence from already collected, timestamped snapshots."""
from dataclasses import asdict
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite
from zoneinfo import ZoneInfo

from profit_ladder import StrengthEvidence

KST = ZoneInfo('Asia/Seoul')


def _number(value):
    try:
        if isinstance(value, bool):
            return None
        number = float(value)
        return number if isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _recent(stamp, now, seconds, *, local_minutes=False):
    try:
        value = datetime.fromisoformat(stamp)
        if value.tzinfo is None:
            if not local_minutes:
                return False
            value = value.replace(tzinfo=KST)
        return timedelta(0) <= now - value <= timedelta(seconds=seconds)
    except (TypeError, ValueError, OverflowError):
        return False


def evaluate_strength(now, symbol, rows, quote, view, movers, catalyst, *, require_strong_market=True):
    """Return (evidence, reason); inputs are pre-fetched and no external calls are made.

    Rows must come from the runner's valid_bars, which validates their instrument and date before stripping those fields.
    view is market_context.summary, movers is the saved movers snapshot and catalyst is overnight-morning.json.
    """
    try:
        if now.tzinfo is None or now.utcoffset() is None:
            return None, 'time_unavailable'
        now = now.astimezone(KST)
        if not isinstance(rows, list) or len(rows) < 10:
            return None, 'bars_unavailable'
        bars = rows[:10]
        stamps = [datetime.strptime(row['bsop_time'], '%H%M%S').time() for row in bars]
        if any(row.get('bsop_date', now.strftime('%Y%m%d')) != now.strftime('%Y%m%d') for row in bars):
            return None, 'bars_date'
        if any(a <= b for a, b in zip(stamps, stamps[1:])):
            return None, 'bars_order'
        latest = datetime.combine(now.date(), stamps[0], KST)
        if not timedelta(minutes=1) <= now - latest <= timedelta(minutes=4):
            return None, 'bars_stale'
        closes = [_number(row.get('stck_prpr')) for row in bars]
        lows = [_number(row.get('stck_lwpr')) for row in bars]
        highs = [_number(row.get('stck_hgpr')) for row in bars]
        volume = [_number(row.get('vol')) for row in bars]
        if any(value is None or value <= 0 for series in (closes, lows, highs, volume) for value in series):
            return None, 'bars_invalid'
        if any(low > close or high < close for low, close, high in zip(lows, closes, highs)):
            return None, 'bars_invalid'
        if not isinstance(quote, dict) or quote.get('iem_cd') != symbol:
            return None, 'quote_unavailable'
        quote_time = datetime.strptime(quote['hoga_bsop_hour'], '%H:%M:%S').time()
        if not timedelta(0) <= now - datetime.combine(now.date(), quote_time, KST) <= timedelta(seconds=120):
            return None, 'quote_stale'
        vwap = _number(quote.get('wghn_avrg_prc'))
        bid = _number(quote.get('bidp'))
        ratio = sum(volume[:5]) / sum(volume[5:])
        if not vwap or vwap <= 0 or not bid or bid <= 0:
            return None, 'quote_figures_unavailable'
        if not (lows[0] > lows[1] and closes[0] > highs[1] and closes[0] > vwap and ratio >= 1.2):
            return None, 'price_not_confirmed'
        if not isinstance(view, dict) or not _recent(view.get('as_of'), now, 120, local_minutes=True):
            return None, 'market_stale'
        if not isinstance(movers, dict) or not _recent(movers.get('time'), now, 360):
            return None, 'sector_mapping_stale'
        meta = (movers.get('rows') or {}).get(symbol) or {}
        index = str(meta.get('index') or '').upper()
        market = '코스닥' if 'KOSDAQ' in index else '코스피' if 'KOSPI' in index else None
        index_view = view.get(market) or {}
        market_change = _number(index_view.get('today_change_pct'))
        if market_change is None or index_view.get('today_tone') not in ('강세', '약세', '보합', '중립', '혼조'):
            return None, 'market_direction_unavailable'
        if require_strong_market and index_view.get('today_tone') != '강세':
            return None, 'market_not_supportive'
        groups = {item.get('group') for item in movers.get('theme_picks') or [] if item.get('code') == symbol}
        sector_moves = view.get('theme_groups_today_pct') or {}
        changes = [change for group in groups if isinstance(group, str)
                   and (change := _number(sector_moves.get(group))) is not None]
        if not changes:
            return None, 'sector_mapping_unavailable'
        if max(changes) <= max(0, market_change):
            return None, 'sector_not_supportive'
        if not isinstance(catalyst, dict) or not _recent(catalyst.get('time'), now, 24 * 3600):
            return None, 'catalyst_snapshot_unavailable'
        stock = (catalyst.get('stocks') or {}).get(symbol) if isinstance(catalyst, dict) else None
        if not isinstance(stock, dict) or stock.get('direction') != '호재':
            return None, 'catalyst_unconfirmed'
        items = stock.get('items') or []
        recent = [item for item in items if isinstance(item, dict) and item.get('type') and item.get('title')
                  and item.get('source') and _recent(item.get('time'), now, 24 * 3600)]
        if not any(item.get('direction') == 1 and type(item.get('direction')) is int for item in recent):
            return None, 'catalyst_unconfirmed'
        if any(item.get('direction') == -1 for item in recent):
            return None, 'catalyst_conflict'
        return StrengthEvidence(now.timestamp(), True, True, True, True, ratio), 'confirmed'
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
        return None, 'evidence_invalid'


def observation_threshold(average, peak):
    average, peak = _number(average), _number(peak)
    if average is None or peak is None or average <= 0:
        return None
    for threshold in (6, 4):
        if peak * 100 >= average * (100 + threshold):
            return threshold
    return None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _details(symbol, bars, quote, view, movers, catalyst):
    quote, view, movers, catalyst = map(_mapping, (quote, view, movers, catalyst))
    bars = [row for row in _list(bars)[:10] if isinstance(row, dict)]
    volume = [_number(row.get('vol')) for row in bars]
    stock = _mapping(_mapping(catalyst.get('stocks')).get(symbol))
    items = []
    for item in _list(stock.get('items'))[:3]:
        if not isinstance(item, dict):
            continue
        title, source, stamp = (item.get(key) for key in ('title', 'source', 'time'))
        if all(isinstance(value, str) and value for value in (title, source, stamp)):
            identity = sha256(f'{source}|{stamp}|{title}'.encode()).hexdigest()[:24]
            items.append({'id': identity, 'source': source, 'published_at': stamp,
                          'direction': _number(item.get('direction'))})
    groups = [item['group'] for item in _list(movers.get('theme_picks'))
              if isinstance(item, dict) and item.get('code') == symbol and isinstance(item.get('group'), str)]
    sectors = _mapping(view.get('theme_groups_today_pct'))
    index_name = str(_mapping(_mapping(movers.get('rows')).get(symbol)).get('index') or '').upper()
    index = '코스닥' if 'KOSDAQ' in index_name else '코스피' if 'KOSPI' in index_name else None
    market = _mapping(view.get(index))
    return {
        'quote': {'hoga_bsop_hour': quote.get('hoga_bsop_hour'),
                  **{key: _number(quote.get(key)) for key in
                     ('bidp', 'askp', 'total_bidp_rsqn', 'total_askp_rsqn', 'wghn_avrg_prc')}},
        'bars': {'latest': bars[0].get('bsop_time') if bars else None,
                 'latest_low': _number(bars[0].get('stck_lwpr')) if bars else None,
                 'previous_high': _number(bars[1].get('stck_hgpr')) if len(bars) > 1 else None,
                 'volume_5m': sum(volume[:5]) if len(volume) == 10 and None not in volume else None,
                 'previous_volume_5m': sum(volume[5:]) if len(volume) == 10 and None not in volume else None},
        'market': {'as_of': view.get('as_of'), 'mapping_at': movers.get('time'), 'index': index,
                   'market_pct': _number(market.get('today_change_pct')),
                   'sectors': {group: _number(sectors.get(group)) for group in groups}},
        'catalyst_snapshot_at': catalyst.get('time'), 'catalysts': items,
    }


class ObservationJournal:
    """Emit evidence on threshold or status changes, bounded to the current trading day."""

    def __init__(self):
        self.day = None
        self.last = {}

    def observe(self, root, cycle_id, emit, *, now, symbol, average, peak, quantity, opened,
                bars, quote, view, movers, catalyst, input_digest=None, quote_received_at=None):
        threshold = observation_threshold(average, peak)
        if threshold is None or not isinstance(opened, str) or not opened:
            return
        day = now.astimezone(KST).date()
        if day != self.day:
            self.day, self.last = day, {}
        key = (str(root), symbol, opened)
        evidence, reason = evaluate_strength(now, symbol, bars, quote, view, movers, catalyst)
        fingerprint = (threshold, reason)
        if self.last.get(key) == fingerprint:
            return
        status = ('confirmed' if evidence else 'weakened' if reason in
                  ('price_not_confirmed', 'market_not_supportive', 'sector_not_supportive', 'catalyst_conflict')
                  else 'unavailable')
        emit({'cycle_id': cycle_id, 'symbol': symbol, 'position_opened_at': opened,
              'observed_at': now.isoformat(), 'quote_received_at': quote_received_at,
              'threshold_pct': threshold, 'status': status, 'reason': reason,
              'avg': average, 'qty': quantity, 'peak': peak, 'input_digest': input_digest,
              'strength': asdict(evidence) if evidence else None,
              **_details(symbol, bars, quote, view, movers, catalyst)})
        self.last[key] = fingerprint
