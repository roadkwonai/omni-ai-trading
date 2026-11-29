"""Versioned market evidence carried with Jev input and the entry decision."""
import math
import re
from datetime import datetime, timedelta

from market_context import KST, MAX_AGE

FIELD = 'market_tone_v1'
MARKETS = ('코스피', '코스닥')
TONES = ('강세', '약세', '혼조', '장전(전일 흐름)')
REGIMES = ('상승장', '하락장', '횡보장', '판단 불가')


def market_name(index):
    if isinstance(index, str):
        if index.upper().startswith('KOSDAQ') or index == '코스닥':
            return '코스닥'
        if index.upper().startswith('KOSPI') or index == '코스피':
            return '코스피'
    return None


def number(value):
    return value if type(value) in (int, float) and abs(value) < 1e9 and math.isfinite(value) else None


def clock_time(value, day):
    if not isinstance(value, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
        return None
    return datetime.fromisoformat(f'{day}T{value}').replace(tzinfo=KST)


def snapshot(view, now, candidates=None):
    view = view or {}
    try:
        at = datetime.fromisoformat(view['as_of'])
        at = at.replace(tzinfo=KST) if at.tzinfo is None else at.astimezone(KST)
        if not timedelta(0) <= now - at <= MAX_AGE + timedelta(seconds=59):
            at = None
    except (KeyError, TypeError, ValueError):
        at = None
    record = {'schema_version': 1, 'as_of': at.isoformat() if at else None, 'markets': {}, 'candidates': {}}
    for market in MARKETS:
        item = view.get(market) if at else None
        if not isinstance(item, dict):
            record['markets'][market] = {'status': 'unavailable'}
            continue
        intraday = (view.get('index_intraday') or {}).get(market) or {}
        stale = bool(item.get('stale_reused_from'))
        tone = item.get('today_tone')
        preopen = tone == '장전(전일 흐름)'
        status = 'stale_reused' if stale else 'preopen' if preopen else 'observed'
        intraday_at = clock_time(intraday.get('as_of'), at.date())
        if intraday_at is None or intraday_at > now or status != 'observed':
            intraday_at, intraday = None, {}
        record['markets'][market] = {
            'status': status, 'tone': tone if tone in TONES else None,
            'regime': item['regime'] if item.get('regime') in REGIMES else None,
            'change_pct': number(item.get('today_change_pct')) if status == 'observed' else None,
            'from_open_pct': number(intraday.get('from_open_pct')) if status == 'observed' else None,
            'change_30m_pct': number(intraday.get('change_30m_pct')) if status == 'observed' else None,
            'intraday_as_of': intraday_at.isoformat() if intraday_at else None,
            'source': item.get('fallback_source') or 'market_context',
        }
    for code, details in (candidates or {}).items():
        market = market_name(details.get('index'))
        change = number(details.get('change_pct'))
        benchmark = record['markets'].get(market, {}).get('change_pct')
        figures_at = clock_time(details.get('figures_as_of'), now.astimezone(KST).date())
        if figures_at and figures_at > now:
            change, figures_at = None, None
        record['candidates'][code] = {'market': market, 'change_pct': change,
                                      'relative_change_pp': round(change - benchmark, 4)
                                      if change is not None and benchmark is not None else None,
                                      'figures_as_of': figures_at.isoformat() if figures_at else None}
    return record


def ledger_snapshot(value, timestamp):
    if not isinstance(value, dict) or value.get('schema_version') != 1:
        return None
    try:
        at = datetime.fromisoformat(value['as_of']) if value.get('as_of') else None
        if at is not None and (at.utcoffset() is None or at > timestamp):
            return None
    except (TypeError, ValueError):
        return None
    clean = {'schema_version': 1, 'as_of': at.isoformat() if at else None, 'markets': {}, 'candidates': {}}
    for market in MARKETS:
        raw = (value.get('markets') or {}).get(market) if isinstance(value.get('markets'), dict) else None
        if not isinstance(raw, dict) or raw.get('status') not in ('observed', 'preopen', 'stale_reused', 'unavailable'):
            continue
        item = {k: number(raw.get(k)) for k in ('change_pct', 'from_open_pct', 'change_30m_pct')}
        item.update(status=raw['status'], tone=raw.get('tone') if raw.get('tone') in TONES else None,
                    regime=raw.get('regime') if raw.get('regime') in REGIMES else None)
        stamp = valid_observation(raw.get('intraday_as_of'), timestamp)
        if stamp:
            item['intraday_as_of'] = stamp
        source = raw.get('source')
        if isinstance(source, str) and re.fullmatch(r'[A-Za-z0-9 _-]{1,32}', source):
            item['source'] = source
        clean['markets'][market] = item
    raw_candidates = value.get('candidates')
    if isinstance(raw_candidates, dict):
        for code, item in list(raw_candidates.items())[:64]:
            if isinstance(code, str) and re.fullmatch(r'[A-Z0-9]{6}', code) and isinstance(item, dict):
                clean['candidates'][code] = {'market': market_name(item.get('market')),
                                            'change_pct': number(item.get('change_pct')),
                                            'relative_change_pp': number(item.get('relative_change_pp'))}
                stamp = valid_observation(item.get('figures_as_of'), timestamp)
                if stamp:
                    clean['candidates'][code]['figures_as_of'] = stamp
    return clean


def valid_observation(value, boundary):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.isoformat() if stamp.utcoffset() is not None and stamp <= boundary else None
    except (TypeError, ValueError):
        return None


def direction_result(view, index, short, *, enabled, own_strength):
    if not enabled:
        return 'disabled', None
    item = (view or {}).get(index)
    if not item:
        return 'unavailable', 'market_unconfirmed'
    if own_strength:
        return 'exception', None
    regime, tone, change = item.get('regime'), item.get('today_tone'), item.get('today_change_pct')
    if short:
        aligned = tone == '약세' or (regime in ('하락장', '횡보장') and type(change) in (int, float) and change <= 0)
    else:
        aligned = tone == '강세' or (regime in ('상승장', '횡보장') and type(change) in (int, float) and change >= 0)
    return ('passed', None) if aligned else ('blocked', 'direction_not_confirmed')
