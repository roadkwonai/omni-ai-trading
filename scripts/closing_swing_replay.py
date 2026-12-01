"""Adapt the existing point-in-time archives to the closing observation policy."""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
import json
import math
from pathlib import Path

import closing_swing as study
from session_times import shifted

PAPER = Path.home() / '.vibe-trading/nhplug/shared-etf-paper'
REQUIRED = ('market', 'price', 'vwap', 'flow', 'volume', 'value', 'news', 'asset')
LABELS = {
    'market': '시장 강도·상승 종목 폭', 'price': '실행 시점 KRX 호가', 'vwap': '시가·VWAP 회복',
    'flow': '신선한 당일 수급과 지속', 'volume': '동시각 거래량 비교', 'value': '동시각 거래대금 비교',
    'news': '최신 시황·업종·종목 재료', 'asset': '개별 수급·리서치 또는 ETF 괴리율',
    'confirmed_close_missing': '공식 정규장 종가 미확인', 'prior_not_selected': '앞선 평가에서 선정되지 않음',
    'confirmed_close_mismatch': '공급처 기준가와 공식 정규장 종가 불일치',
}
SNAPSHOTS = """SELECT kind,time,payload FROM snapshots WHERE kind IN ('market_context','movers','watchlist')
               AND time>=? AND time<=? ORDER BY time,id"""
EVENTS = """SELECT time,data FROM events_v2 WHERE event=? AND time>=? AND time<? ORDER BY time"""


def clock(day, hhmm):
    return datetime.combine(day, time.fromisoformat(shifted(hhmm, day)), study.KST)


def latest(rows, at):
    selected = {}
    for row in rows:
        stamp = study.timestamp(row['time'])
        if stamp and at - timedelta(minutes=5) <= stamp <= at:
            selected[row['kind']] = (stamp, row['payload'])
    return {kind: (stamp, json.loads(payload)) for kind, (stamp, payload) in selected.items()}


def archived_candidate(saved, symbol, at):
    _, context = saved.get('market_context', (None, {}))
    mover_time, movers = saved.get('movers', (None, {}))
    watch_time, watchlist = saved.get('watchlist', (None, {}))
    stock = movers.get('rows', {}).get(symbol, {})
    current = watchlist.get('stocks', {}).get(symbol, {})
    raw_index = stock.get('index') or current.get('index') or ''
    index = study.SYMBOLS.get(symbol) or next((key for key in ('KOSPI', 'KOSDAQ') if raw_index.startswith(key)), None)
    market = context.get('indices', {}).get(index, {})
    breadth = market.get('breadth', {})
    advance, decline = breadth.get('상승'), breadth.get('하락')
    recent = study.fresh(market.get('traded_at'), context.get('time'), at, 300)
    market_check = None
    if recent and market.get('flow') in ('강세', '중립', '약세') and study.positive(advance) and study.positive(decline):
        market_check = market['flow'] == '강세' and advance > decline
    provisional = (current.get('investor_daily_net_qty') or {}).get('today_provisional')
    intraday = (context.get('index_intraday') or {}).get('markets', {}).get(index, {})
    evidence = {
        'market': {'index': index, 'regime': (market.get('regime') or {}).get('label'), 'flow': market.get('flow'),
                   'traded_at': market.get('traded_at'), 'change_pct': market.get('change_pct'),
                   'breadth': breadth, 'from_open_pct': intraday.get('from_open_pct')},
        'stock': {key: stock[key] for key in ('price', 'change_pct', 'volume', 'value_mil') if key in stock},
        'stock_at': mover_time.isoformat() if stock and mover_time else None,
        'news_coverage': current.get('news_coverage'),
        'watchlist_at': watch_time.isoformat() if current and watch_time else None,
        'stock_flow_provisional': provisional,
        'stock_flow_read_at': current.get('investor_read_at'),
        'market_flow': market.get('investors_100m'), 'program': market.get('program_100m'),
    }
    # The archives do not establish depth, VWAP, or the supplier's flow calculation time.
    return {'market': market_check}, evidence


def row(slot, route, symbol, at, status, evidence, reasons=()):
    return {'slot': slot, 'route': route, 'symbol': symbol, 'observed_at': at.isoformat(),
            'status': status, 'selected': False, 'evidence': evidence, 'reasons': list(reasons)}


def validated_candidates(items, at, prior=None, *, final=True):
    """Evaluate an evidence bundle already normalized by the research data boundary."""
    rows = []
    route = 'krx_entry' if final else 'krx_candidate'
    for item in items:
        symbol = item.get('symbol')
        available = study.timestamp(item.get('available_at'))
        if (symbol not in study.SYMBOLS or not item.get('source') or not available
                or not at - timedelta(minutes=5) <= available <= at):
            continue
        checks = dict(item.get('checks') or {})
        quote = item.get('quote')
        checks['price'] = True if study.valid_quote(quote, symbol, 'KRX_CONTINUOUS', at) else None
        relative, value_ratio = item.get('relative'), item.get('value_ratio')
        if type(relative) not in (int, float) or not math.isfinite(relative) or not study.positive(value_ratio):
            checks['value'] = None
        if checks['price'] and quote['ask_size'] == 0:
            checks['price'] = False
        reasons = [key for key in REQUIRED if checks.get(key) is not True]
        status = study.evaluate(checks, REQUIRED)
        if final and prior != symbol:
            status, reasons = 'blocked', reasons + ['prior_not_selected']
        result = row(at.strftime('%H:%M'), route, symbol, at, status, {**item, 'checks': checks}, reasons)
        result.update(relative=relative, value_ratio=value_ratio,
                      spread=(quote['ask'] - quote['bid']) / quote['bid'] if checks['price'] else None)
        rows.append(result)
    if final:
        chosen = study.pick(rows)
        for result in rows:
            result['selected'] = result['symbol'] == chosen
    return rows


def compare_exit(observation, entry_quote, exit_quote, at, qty, costs, slippage, exit_slot, cost_version, *, next_session=None):
    symbol = observation['symbol']
    entry_at = study.timestamp(observation['observed_at'])
    at = at.astimezone(study.KST)
    valid = (entry_at and next_session and entry_at.date() < next_session == at.date() and next_session.weekday() < 5
             and exit_slot == '09:05' and at == clock(next_session, exit_slot)
             and study.valid_quote(entry_quote, symbol, 'KRX_CONTINUOUS', entry_at))
    exit_valid = study.valid_quote(exit_quote, symbol, 'KRX_CONTINUOUS', at)
    if not valid or not exit_valid or type(qty) is not int or qty < 1:
        status, net = 'unknown', None
    elif entry_quote['ask_size'] < qty:
        status, net = ('partial' if entry_quote['ask_size'] else 'unfilled'), None
    else:
        status, net = study.outcome(entry_quote['ask'], exit_quote, qty, costs, slippage)
    return {**{key: observation[key] for key in ('slot', 'route', 'symbol')},
            'exit_slot': exit_slot, 'cost_version': cost_version, 'status': status, 'net_krw': net,
            'evidence': {'entry': entry_quote, 'exit': exit_quote, 'quantity': qty,
                         'costs': costs, 'slippage': slippage, 'next_session': str(next_session) if next_session else None}}


def replay(root, nxt, day, bundle=None):
    root, nxt = Path(root), Path(nxt)
    day = date.fromisoformat(day)
    first_snapshot = clock(day, '14:45') - timedelta(minutes=5)
    cutoff = clock(day, '15:18')
    open_time = clock(day, '09:00').isoformat()
    next_midnight = datetime.combine(day + timedelta(days=1), time.min, study.KST).isoformat()
    snapshots = study.query(root / 'market-research.sqlite3', SNAPSHOTS, (first_snapshot.isoformat(), cutoff.isoformat()), missing_table=True)
    observations = []
    bundle = bundle or {}
    session = bundle.get('next_session') or {}
    next_session = date.fromisoformat(session['day']) if session.get('source') == 'KRX' else None
    prior = None
    compared = []
    for label, route in (('14:45', 'krx_candidate'), ('15:10', 'krx_entry')):
        at = clock(day, label)
        saved = latest(snapshots, at)
        validated = validated_candidates(bundle.get(label, []), at, prior, final=label == '15:10')
        if label == '14:45':
            prior = study.pick(validated)
        selected = next((result for result in validated if result['selected']), None)
        if selected:
            for exit_input in bundle.get('exits', []):
                exit_at = study.timestamp(exit_input.get('at'))
                if exit_at and exit_input.get('symbol') == selected['symbol']:
                    compared.append(compare_exit(selected, selected['evidence']['quote'], exit_input.get('quote'),
                                                 exit_at, exit_input.get('quantity'), exit_input.get('costs'),
                                                 exit_input.get('slippage'), exit_input['slot'], exit_input['cost_version'],
                                                 next_session=next_session))
        observations.extend(validated)
        covered = {item['symbol'] for item in validated}
        for symbol in sorted(study.SYMBOLS.keys() - covered):
            checks, evidence = archived_candidate(saved, symbol, at)
            evidence['checks'] = checks
            observations.append(row(at.strftime('%H:%M'), route, symbol, at, study.evaluate(checks, REQUIRED),
                                    evidence, [key for key in REQUIRED if checks.get(key) is not True]))
    events = root / 'trading-ledger.sqlite3'
    first = {}
    for raw in study.query(events, EVENTS, ('overnight_hold', open_time, next_midnight), missing_table=True):
        event = json.loads(raw['data'])
        first.setdefault(event['symbol'], (raw['time'], event))
    exits_by_symbol = {}
    if first:
        # Day scan is done once, and only when the day actually has a carry observation.
        sales = study.query(root / 'orders.sqlite3', """SELECT f.symbol,f.time,f.quantity,f.price,l.cycle_id
            FROM fills f LEFT JOIN decision_order_links l USING(order_id)
            WHERE f.side='SELL' AND f.time>=? AND f.time<? ORDER BY f.time""",
                            (min(stamp for stamp, _ in first.values()), next_midnight), missing_table=True)
        for sale in sales:
            exits_by_symbol.setdefault(sale['symbol'], []).append(sale)
    for symbol, (stamp, event) in first.items():
        at = study.timestamp(stamp)
        if not at:
            continue
        _, evidence = archived_candidate(latest(snapshots, at), symbol, at)
        cycle = event.get('cycle_id')
        actual = [fill for fill in exits_by_symbol.get(symbol, []) if cycle and fill['cycle_id'] == cycle and fill['time'] >= stamp]
        evidence.update(current_rule=event.get('reason'), current_permitted=event.get('permitted'), actual_exits=actual,
                        exit_match='cycle_id' if actual else 'unconfirmed')
        observations.append(row(clock(day, '15:00').strftime('%H:%M'), 'carry', symbol, at, 'unknown', evidence,
                                ('flow', 'vwap', 'price')))
    nxt_rows, outcomes = nxt_comparison(nxt / 'nxt.sqlite3', day, bundle.get('official_closes', {}))
    return observations + nxt_rows, outcomes + compared


def nxt_comparison(path, day, official_closes):
    key = day.strftime('%Y%m%d')
    decisions = {}
    for record in study.query(path, """SELECT time,symbol,data FROM events
            WHERE day=? AND event='nxt_decision' ORDER BY id""", (key,), missing_table=True):
        if record['symbol'] in study.SYMBOLS and record['symbol'] not in study.ETFS:
            decisions.setdefault(record['symbol'], record)
    rows, outcomes = [], []
    for symbol, record in decisions.items():
        data = json.loads(record['data'])
        decisions[symbol] = data
        at = study.timestamp(record['time'])
        if not at:
            continue
        official = study.reference_close(official_closes.get(symbol), symbol, at)
        provider = data.get('features', {}).get('krx_close')
        reasons = ['confirmed_close_missing'] if official is None else []
        if official is not None and official != provider:
            reasons.append('confirmed_close_mismatch')
        if reasons:
            status = 'unknown'
        else:
            status = study.evaluate({'current': data.get('passed')}, ('current',))
        rows.append(row('19:30', 'nxt_entry', symbol, at, status,
                        {'nxt_ask': data.get('decision_price'), 'provider_reference': provider, 'official_close': official,
                         'current_rule_reasons': data.get('reasons'), 'current_permitted': data.get('passed')}, reasons))
    if not decisions:
        return rows, outcomes
    first = (day + timedelta(days=1)).strftime('%Y%m%d')
    last = (day + timedelta(days=10)).strftime('%Y%m%d')
    valid_symbols = {row['symbol'] for row in rows}
    seen = set()
    for record in study.query(path, """SELECT day,time,symbol,data FROM events
            WHERE day BETWEEN ? AND ? AND event='nxt_outcome' ORDER BY day,id""", (first, last)):
        data = json.loads(record['data'])
        symbol, slot = record['symbol'], data.get('at')
        if (symbol not in valid_symbols or data.get('decision_day') != key
                or slot not in ('08:05', '09:05', '10:00')
                or data.get('market') != ('NXT' if slot == '08:05' else 'KRX')
                or data.get('late_min', 0) or (symbol, slot) in seen or not study.positive(data.get('price'))):
            continue
        stamped = study.timestamp(record['time'])
        if not stamped or stamped.strftime('%Y%m%d') != record['day']:
            continue
        observation_at = datetime.combine(stamped.date(), time.fromisoformat(slot), study.KST)
        if not timedelta() <= stamped - observation_at < timedelta(minutes=2):
            continue
        entry = decisions[symbol].get('decision_price')
        if not study.positive(entry):
            continue
        seen.add((symbol, slot))
        outcomes.append({'slot': '19:30', 'route': 'nxt_entry', 'symbol': symbol, 'exit_slot': slot,
                         'cost_version': 'reference', 'status': 'reference_only', 'net_krw': None,
                         'evidence': {'price': data['price'], 'ask_reference': entry, 'time': record['time'],
                                      'change_pct': round((data['price'] / entry - 1) * 100, 2)}})
    return rows, outcomes


def parse_bundle(raw):
    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError('증거 JSON의 숫자는 유한해야 합니다.')
        return number

    bundle = json.loads(raw, parse_constant=finite_float, parse_float=finite_float)
    if not isinstance(bundle, dict):
        raise ValueError('증거 JSON은 객체여야 합니다.')
    for slot in ('14:45', '15:10', 'exits'):
        items = bundle.get(slot, [])
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValueError(f'{slot} 증거는 객체 배열이어야 합니다.')
        if slot == 'exits':
            for item in items:
                if not study.timestamp(item.get('at')) or item.get('slot') != '09:05' or not isinstance(item.get('cost_version'), str) or not item['cost_version'].strip():
                    raise ValueError('청산 증거에 시각, 09:05 회차, 비용 버전이 필요합니다.')
            continue
        seen = set()
        for item in items:
            symbol = item.get('symbol')
            if not isinstance(symbol, str) or symbol not in study.SYMBOLS:
                raise ValueError(f'{slot} 관찰 종목이 유효하지 않습니다.')
            if symbol in seen:
                raise ValueError(f'{slot} 종목이 중복됩니다.')
            seen.add(symbol)
            checks = item.get('checks', {})
            if not isinstance(checks, dict) or any(value is not None and type(value) is not bool for value in checks.values()):
                raise ValueError(f'{slot} 판단 근거는 참·거짓·미확인 값이어야 합니다.')
    closes = bundle.get('official_closes', {})
    if not isinstance(closes, dict) or any(not isinstance(row, dict) for row in closes.values()):
        raise ValueError('확정 종가 증거는 종목별 객체여야 합니다.')
    session = bundle.get('next_session')
    if session is not None:
        if not isinstance(session, dict) or session.get('source') != 'KRX' or not isinstance(session.get('day'), str):
            raise ValueError('다음 거래일 증거에 KRX 출처와 날짜가 필요합니다.')
        date.fromisoformat(session['day'])
    return bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--day', required=True)
    parser.add_argument('--root', type=Path, default=PAPER)
    parser.add_argument('--nxt-root', type=Path)
    parser.add_argument('--save', action='store_true', help='Persist the replay to the research DB only')
    parser.add_argument('--evidence', type=Path, help='Optional normalized point-in-time evidence bundle')
    parser.add_argument('--version', default=study.VERSION, help='Version key for immutable replay evidence')
    args = parser.parse_args()
    try:
        bundle = parse_bundle(args.evidence.read_text(encoding='utf-8')) if args.evidence else None
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    rows, outcomes = replay(args.root, args.nxt_root or args.root.parent / 'nxt-virtual', args.day, bundle)
    if args.save:
        study.save(args.root / 'market-research.sqlite3', args.day, 'replay', rows, outcomes, version=args.version)
    print(study.encode({'rows': rows, 'outcomes': outcomes}))


if __name__ == '__main__':
    main()
