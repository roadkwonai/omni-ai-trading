"""Read recorded Jev input and order evidence joined by exact identifiers."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3

from .output import Refused

EVENTS = ('jev_shadow', 'jev_holding_decision', 'market_context', 'entry_market_check', 'v2_news_error',
          'v2_entry_gate', 'v2_execution_gate', 'watchlist_strength', 'submitted',
          'v2_risk_exit', 'sell_submitted', 'split_review', 'strength_priority_review')

CYCLE_EVENTS = ('jev_shadow', 'market_context', 'v2_news_error')


def _object(raw):
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _matches_symbol(inputs, symbol, aliases):
    state = inputs.get('state')
    if not isinstance(state, dict):
        return False
    position = state.get('position')
    if isinstance(position, dict) and position.get('symbol'):
        return position['symbol'] in aliases
    criteria = inputs.get('criteria')
    if isinstance(criteria, dict) and any(key in criteria for key in aliases):
        return True
    for name in ('stocks', 'watchlist_details', 'intraday_summary'):
        values = state.get(name)
        if isinstance(values, dict) and any(key in values for key in aliases):
            return True
    return False


def _event_symbol(row, aliases):
    reasons = row.get('strength_reasons')
    reasons = reasons if isinstance(reasons, dict) else {}
    return (row.get('symbol') in aliases or row.get('choice') in aliases
            or any(key in reasons for key in aliases))


def _relevant_event(row, aliases):
    if row.get('event') in CYCLE_EVENTS or _event_symbol(row, aliases):
        return True
    return row.get('event') == 'v2_entry_gate' and not row.get('symbol') and row.get('choice') in (None, 'WAIT')


def decisions(root, day, symbol=None, cycle=None, limit=20):
    """Return stored requests, their same-cycle events, and linked paper orders only."""
    from etf_universe import SYMBOLS
    from sqlite_ro import ro_connect

    root = Path(root)
    research, ledger, orders = (root / name for name in
                                ('market-research.sqlite3', 'trading-ledger.sqlite3', 'orders.sqlite3'))
    if not research.is_file() or not ledger.is_file():
        raise Refused('Jev 입력 또는 거래 원장이 없습니다.', code=5)
    end = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    aliases = {symbol, *(key for key, value in SYMBOLS.items() if value == symbol)} if symbol else set()
    try:
        with ro_connect(ledger) as db:
            placeholders = ','.join('?' for _ in EVENTS)
            rows = db.execute(f'SELECT digest, data FROM events_v2 WHERE event IN ({placeholders}) '
                              'AND time>=? AND time<? ORDER BY time, source, offset', (*EVENTS, day, end))
            by_cycle, seen, malformed = defaultdict(list), set(), 0
            for digest, raw in rows:
                if digest in seen:
                    continue
                seen.add(digest)
                event = _object(raw)
                if event is None:
                    malformed += 1
                elif event.get('cycle_id') and (not cycle or event['cycle_id'] == cycle):
                    by_cycle[event['cycle_id']].append(event)
        links = defaultdict(set)
        for cid, events in by_cycle.items():
            for event in events:
                nested = event.get('jev') if isinstance(event.get('jev'), dict) else {}
                digest = (event.get('jev_input_digest') or event.get('input_digest')
                          or nested.get('input_digest'))
                if digest and event.get('event') in ('jev_shadow', 'jev_holding_decision'):
                    links[digest].add(cid)
        with ro_connect(research) as db:
            rows = db.execute("SELECT digest,time,question,inputs,response FROM model_inputs "
                              "WHERE engine='jev' AND time>=? AND time<? ORDER BY time DESC", (day, end))
            results, invalid_inputs, total = [], 0, 0
            for digest, stamp, question, raw_input, raw_response in rows:
                matching_cycles = sorted(links.get(digest, ()))
                if cycle and cycle not in matching_cycles:
                    continue
                inputs, response = _object(raw_input), _object(raw_response)
                if inputs is None or response is None:
                    invalid_inputs += 1
                    continue
                if symbol:
                    position = (inputs.get('state') or {}).get('position') if isinstance(inputs.get('state'), dict) else None
                    holding = isinstance(position, dict) and bool(position.get('symbol'))
                    matched = _matches_symbol(inputs, symbol, aliases)
                    if not matched and (holding or not any(_event_symbol(event, aliases)
                                                          for cid in matching_cycles for event in by_cycle[cid])):
                        continue
                total += 1
                if len(results) < limit:
                    results.append({'digest': digest, 'time': stamp, 'question': question,
                                    'input': inputs, 'response': response,
                                    'cycles': [{'cycle_id': cid,
                                                'events': [event for event in by_cycle[cid]
                                                           if not symbol or _relevant_event(event, aliases)]}
                                               for cid in matching_cycles]})
            if results and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='model_evidence'").fetchone():
                placeholders = ','.join('?' for _ in results)
                proofs = dict(db.execute(f'SELECT digest,evidence FROM model_evidence WHERE digest IN ({placeholders})',
                                         [result['digest'] for result in results]))
                for result in results:
                    if result['digest'] in proofs:
                        result['model_evidence'] = _object(proofs[result['digest']])
        warning = ['원장별 읽기 시점은 다를 수 있습니다.', '실계좌 체결은 회차 연결 정보가 없어 포함하지 않았습니다.']
        if malformed or invalid_inputs:
            warning.append(f'형식 오류 기록 {malformed + invalid_inputs}건을 제외했습니다.')
        if total > limit:
            warning.append(f'조건에 맞는 판단 {total}건 중 최근 {limit}건입니다.')
        cycle_rows = [item for result in results for item in result['cycles']]
        if not orders.is_file():
            warning.append('모의 주문 원장이 없습니다.')
        elif cycle_rows:
            try:
                ids = sorted({item['cycle_id'] for item in cycle_rows})
                cycle_orders = defaultdict(list)
                fields = ('symbol', 'side', 'quantity', 'status', 'filled_quantity', 'fill_price', 'fill_time')
                with ro_connect(orders) as db:
                    for start in range(0, len(ids), 250):
                        batch = ids[start:start + 250]
                        marks = ','.join('?' for _ in batch)
                        sql = ('SELECT l.cycle_id,i.symbol,i.side,i.qty,i.status,f.quantity,f.price,f.time '
                               'FROM decision_order_links l JOIN intents i ON i.id=l.order_id '
                               f'LEFT JOIN fills f ON f.order_id=i.id WHERE l.cycle_id IN ({marks})')
                        if symbol:
                            sql += ' AND i.symbol=?'
                            batch.append(symbol)
                        for cid, *row in db.execute(sql, batch):
                            cycle_orders[cid].append(dict(zip(fields, row)))
                for item in cycle_rows:
                    item['paper_orders'] = cycle_orders[item['cycle_id']]
            except sqlite3.Error:
                warning.append('모의 주문 원장을 읽을 수 없어 주문·체결 연결을 확인하지 못했습니다.')
        if not links:
            warning.append('입력과 회차를 연결하는 식별자가 없습니다.')
        elif any(not result['cycles'] for result in results):
            warning.append('일부 판단에는 회차 연결 기록이 없습니다.')
        return {'day': day, 'symbol': symbol, 'cycle_id': cycle, 'count': total, 'decisions': results}, warning
    except (sqlite3.Error, OSError) as exc:
        raise Refused(f'Jev 원장을 읽을 수 없습니다({type(exc).__name__}).', code=6) from None


def api_failures(root, day, provider=None, caller=None, status=None, limit=100):
    """Filter saved failure records without making a provider request."""
    from sqlite_ro import ro_connect

    path = Path(root) / 'api-calls.sqlite3'
    if not path.is_file():
        raise Refused('API 호출 원장이 없습니다.', code=5)
    end = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    clauses, args = ['time>=?', 'time<?'], [day, end]
    for column, value in (('provider', provider), ('caller', caller), ('status', status)):
        if value is not None:
            clauses.append(f'{column}=?')
            args.append(value)
    where = ' AND '.join(clauses)
    try:
        with ro_connect(path) as db:
            total = db.execute(f'SELECT COUNT(*) FROM failures WHERE {where}', args).fetchone()[0]
            rows = db.execute(f'SELECT time,provider,endpoint,caller,kind,status,detail FROM failures '
                              f'WHERE {where} ORDER BY time DESC LIMIT ?', (*args, limit)).fetchall()
    except sqlite3.Error as exc:
        raise Refused(f'API 호출 원장을 읽을 수 없습니다({type(exc).__name__}).', code=6) from None
    return {'day': day, 'provider': provider, 'caller': caller, 'status': status, 'count': total,
            'failures': [dict(zip(('time', 'provider', 'endpoint', 'caller', 'kind', 'status', 'detail'), row)) for row in rows],
            'truncated': total > limit}
