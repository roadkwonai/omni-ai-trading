"""Read-only comparison of candidate observations before any order."""
from datetime import datetime, timedelta
import json
import re
import sqlite3

from etf_universe import CODE_PATTERN
from market_tone import MARKETS, number
from pullback_entry_policy import KST, evaluate_opening, signal_evaluator
from sqlite_ro import ro_connect

ENTRY_COMPARE = {'kind': 'recovery', 'volume_mode': 'current', 'max_premium_pct': 0.5}


def _at(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.utcoffset() is not None else None
    except (ValueError, TypeError):
        return None


def observation_fields(event, observed):
    """Normalize bounded observations at the SQLite import boundary."""
    result = {}
    for key in ('ask', 'open_price'):
        value = event.get(key)
        if type(value) in (int, float) and 0 < value < 10**9 and value == int(value):
            result[key] = int(value)
    depth = event.get('ask_qty')
    if type(depth) is int and 0 <= depth < 10**9:
        result['ask_qty'] = depth
    relative = event.get('market_relative_pct')
    if type(relative) in (int, float) and -1000 < relative < 1000:
        result['market_relative_pct'] = relative
    for key in ('quote_time', 'market_open', 'bars_requested_at', 'bars_received_at'):
        stamp = _at(event.get(key))
        if stamp is not None and stamp <= observed:
            result[key] = stamp.isoformat()
    for key in ('status', 'reason', 'bars_source'):
        value = event.get(key)
        if isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_ -]{1,72}', value):
            result[key] = value
    result['bars'] = _bars(event.get('bars'), observed, confirmed=True)
    if 'raw_bars' in event:
        result['raw_bars'] = _bars(event.get('raw_bars'), observed, confirmed=False)
    return result


def _bars(bars, observed, *, confirmed):
    result = []
    for row in bars[-5:] if isinstance(bars, list) else ():
        if not isinstance(row, dict):
            continue
        ended, received = _at(row.get('time')), _at(row.get('received_at'))
        if not (ended is not None and received is not None and ended <= observed and received <= observed):
            continue
        if confirmed and ended > received:
            continue
        fields = {key: row.get(key) for key in ('open', 'high', 'low', 'close', 'volume')}
        if not all(type(value) is int and 0 <= value < 10**12 for value in fields.values()):
            continue
        if not 0 < fields['low'] <= min(fields['open'], fields['close']) <= max(fields['open'], fields['close']) <= fields['high']:
            continue
        result.append({'time': ended.isoformat(), 'received_at': received.isoformat(), **fields})
    return result


def _candidate_cycles(rows):
    same_cycle = {}
    discarded = 0
    for recorded_at, payload in rows:
        try:
            event = json.loads(payload)
        except (TypeError, ValueError):
            discarded += 1
            continue
        symbol = event.get('symbol') if isinstance(event, dict) else None
        if not isinstance(symbol, str) or not re.fullmatch(CODE_PATTERN, symbol) or not isinstance(event.get('bars'), list):
            discarded += 1
            continue
        now = _at(event.get('time'))
        cycle = event.get('cycle_id')
        if (now is None or (event['time'] != recorded_at and now != _at(recorded_at))
                or (cycle is not None and not isinstance(cycle, str))):
            discarded += 1
            continue
        quoted = _at(event.get('quote_time'))
        if (type(event.get('ask')) is not int or event['ask'] <= 0 or quoted is None
                or not timedelta(0) <= now - quoted <= timedelta(seconds=30)):
            quoted = None
        key = (symbol, cycle or event['time'])
        prior = same_cycle.get(key)
        if (prior is not None and quoted is not None and quoted == prior[0]
                and event['ask'] == prior[2]['ask']
                and event.get('ask_qty') is None and prior[2].get('ask_qty') is not None):
            continue
        if prior is None or prior[0] is None or (quoted is not None and quoted >= prior[0]):
            same_cycle[key] = (quoted, now, event)
    return sorted(same_cycle.values(), key=lambda row: row[1]), discarded


def _snapshot_relative_change(event, now):
    tone = event.get('market_tone_v1')
    if not isinstance(tone, dict) or tone.get('schema_version') != 1:
        return None
    at = _at(tone.get('as_of'))
    if at is None or not timedelta(0) <= now - at <= timedelta(minutes=2):
        return None
    candidates, markets = tone.get('candidates'), tone.get('markets')
    if not isinstance(candidates, dict) or not isinstance(markets, dict):
        return None
    candidate = candidates.get(event['symbol'])
    if not isinstance(candidate, dict) or candidate.get('market') not in MARKETS:
        return None
    market = markets.get(candidate['market'])
    if (not isinstance(market, dict) or market.get('status') != 'observed'
            or _at(candidate.get('figures_as_of')) != at):
        return None
    return number(candidate.get('relative_change_pp'))


def entry_report(ledger, day):
    """Stream the indexed candidate rows without accessing broker or order tables."""
    try:
        with ro_connect(ledger) as db:
            rows = db.execute('''SELECT time, data FROM events_v2
                WHERE event = ? AND time >= ? AND time < ? ORDER BY time''',
                ('pullback_entry_observation', day.isoformat(), (day + timedelta(days=1)).isoformat()))
            observations, discarded = _candidate_cycles(rows)
    except sqlite3.Error:
        return {'status': 'unavailable', 'entry_candidates': [], 'discarded_candidates': 0}

    candidates, carried, pending_volume = [], {}, {}
    for quoted, now, event in observations:
        symbol = event['symbol']
        ask = event.get('ask') if quoted is not None else None
        bars = event['bars']
        relative = event.get('market_relative_pct')
        if relative is None and bars and ask is not None:
            relative = _snapshot_relative_change(event, now)
        evaluate = signal_evaluator(bars, now, ask, relative)
        opening = ({'status': 'unknown', 'reason': event.get('reason')}
                   if not bars and event.get('reason') in
                   ('bars_unavailable', 'bar_time_semantics_unverified', 'conflicting_bar')
                   else evaluate_opening(now, event.get('market_open'), bars, ask, event.get('open_price')))
        fresh = evaluate(**ENTRY_COMPARE)
        tight = strict = level = next_volume = flat = breakout = opening_breakout = fresh
        if bars and ask is not None and relative is not None:
            tight = evaluate(kind='recovery', volume_mode='current', max_premium_pct=0.3)
            prior = carried.get(symbol)
            if prior is not None:
                strict = evaluate(**ENTRY_COMPARE, previous_signal=prior, invalidation='strict_close')
                level = evaluate(**ENTRY_COMPARE, previous_signal=prior, invalidation='level_break')
            next_volume = evaluate(kind='recovery', volume_mode='next',
                                          previous_signal=pending_volume.get(symbol))
            flat = evaluate(kind='flat', volume_mode='current')
            breakout = evaluate(kind='breakout', volume_mode='current')
            opening_breakout = evaluate(kind='breakout', volume_mode='current', max_base_range_pct=1.0)
        if fresh.get('signal_time') is not None and fresh.get('reason') in ('signal_confirmed', 'volume_not_recovered'):
            pending_volume[symbol] = fresh
        if fresh['status'] == 'pass':
            carried[symbol] = fresh
        candidates.append({
            'symbol': symbol, 'time': now.astimezone(KST).isoformat(), 'ask': ask,
            'cycle_id': event.get('cycle_id'), 'ask_qty': event.get('ask_qty') if quoted is not None else None,
            'quote_time': quoted.astimezone(KST).isoformat() if quoted is not None else None,
            'pullback_signal_time': fresh.get('signal_time'),
            'breakout_signal_time': opening_breakout.get('signal_time'),
            'opening_breakout': opening_breakout['status'],
            'latest_bar_time': bars[-1].get('time') if bars and isinstance(bars[-1], dict) else None,
            'opening': opening['status'], 'pullback': fresh['status'],
            'strict': strict['status'], 'level': level['status'],
            'flat': flat['status'], 'breakout': breakout['status'],
            'next_volume': next_volume['status'],
            'tight_premium': tight['status'],
            'quote_state': ('unknown' if ask is None or event.get('ask_qty') is None
                            else 'observed' if event['ask_qty'] else 'empty'),
            'opening_reason': opening.get('reason'), 'pullback_reason': fresh.get('reason'),
            'strict_reason': strict.get('reason'), 'level_reason': level.get('reason'),
            'observation_reason': event.get('reason'),
        })
    return {'status': 'partial' if discarded else 'available', 'entry_candidates': candidates,
            'discarded_candidates': discarded}
