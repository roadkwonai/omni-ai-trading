"""Opt-in, one-shot read-only quote observation after a recorded fade sale."""
import argparse
from collections import defaultdict
from datetime import datetime, timedelta
import json
from pathlib import Path

from early_pullback_replay import KST, ROOT, _at
from config_store import write_json
from fade_support import FADE_FILL_WINDOW, valid_fade_sequence
from sqlite_ro import ro_connect
from src import file_lock


def capture(root, read, now, *, clock=None):
    root = Path(root)
    if now.utcoffset() is None:
        raise ValueError('timezone required')
    now = now.astimezone(KST)
    lock_path = root / 'fade-post-observer.lock'
    state_path = root / 'fade-post-observer-state.json'
    with lock_path.open('a') as lock:
        try:
            file_lock.lock(lock, blocking=False)
        except BlockingIOError:
            return {'status': 'throttled'}
        try:
            state = json.loads(state_path.read_text())
        except FileNotFoundError:
            state = {}
        except (OSError, ValueError):
            return {'status': 'unavailable'}
        minute = now.replace(second=0, microsecond=0).isoformat()
        if not isinstance(state, dict):
            return {'status': 'unavailable'}
        previous = _at(state.get('attempted_at'))
        if ((isinstance(state.get('minute'), str) and state['minute'] >= minute)
                or (previous and now - previous < timedelta(seconds=60))):
            return {'status': 'throttled'}
        start = max(now.replace(hour=0, minute=0, second=0, microsecond=0), now - timedelta(minutes=30)).isoformat()
        with ro_connect(root / 'trading-ledger.sqlite3') as db:
            rows = db.execute("SELECT time,data FROM events_v2 WHERE event='pullback_split_observation' AND time>=? AND time<=? ORDER BY time DESC", (start, now.isoformat())).fetchall()
            risks = db.execute("SELECT time,data FROM events_v2 WHERE event='v2_risk_exit' AND time>=? AND time<=?", (start, now.isoformat())).fetchall()
        def parsed(raw):
            try:
                event = json.loads(raw)
                return event if isinstance(event, dict) else {}
            except (ValueError, TypeError):
                return {}

        risk_times = {}
        for stamp, raw in risks:
            event = parsed(raw)
            symbol, cycle, at = event.get('symbol'), event.get('cycle_id'), _at(stamp)
            if (event.get('reason') == 'fade_exit' and isinstance(symbol, str) and isinstance(cycle, str)
                    and at is not None and _at(event.get('time')) == at):
                risk_times.setdefault((symbol, cycle), at)
        candidates = []
        for stamp, raw in rows:
            event = parsed(raw)
            opened = _at(event.get('position_opened'))
            recorded = _at(stamp)
            support = event.get('fade_support')
            if (event.get('exit_reason') == 'fade_exit' and event.get('hard_exit') is False
                    and isinstance(support, dict) and support.get('status') == 'confirmed'
                    and type(event.get('position_qty')) is int and event['position_qty'] >= 2
                    and opened and recorded and opened.date() == now.date() and opened <= recorded
                    and isinstance(event.get('symbol'), str) and isinstance(event.get('cycle_id'), str)
                    and _at(event.get('time')) == recorded
                    and (risk_at := risk_times.get((event['symbol'], event['cycle_id']))) is not None
                    and timedelta(0) <= risk_at - recorded <= FADE_FILL_WINDOW):
                candidates.append((event, recorded, risk_at))
        if not candidates:
            return {'status': 'no_candidate'}
        with ro_connect(root / 'orders.sqlite3') as db:
            matches = db.execute("SELECT l.cycle_id,f.symbol,f.time,f.quantity FROM fills f JOIN decision_order_links l USING(order_id) WHERE f.time>=? AND f.time<=? AND f.side='SELL'", (start, now.isoformat())).fetchall()
        by_cycle = defaultdict(list)
        for cycle, symbol, stamp, qty in matches:
            by_cycle[cycle, symbol].append((stamp, qty))
        candidate = None
        for event, recorded, risk_at in candidates:
            fills = by_cycle[event['cycle_id'], event['symbol']]
            if (len(fills) == 1 and fills[0][1] == event['position_qty']
                    and (fill_at := _at(fills[0][0])) is not None
                    and fill_at <= now and valid_fade_sequence(recorded, risk_at, fill_at)):
                candidate = event
                break
        if candidate is None:
            return {'status': 'no_candidate'}
        write_json(state_path, {'minute': minute, 'attempted_at': now.isoformat()})
        try:
            reply = read.call_tool('get_stock_price', {'stock_code': candidate['symbol']})
            received = (clock or (lambda: datetime.now(KST)))().astimezone(KST)
            quote = reply['data']['Output_0']
            quoted = datetime.combine(now.date(), datetime.strptime(quote['hoga_bsop_hour'], '%H:%M:%S').time(), KST)
            bid, ask, qty = quote['bidp'], quote['askp'], quote['bidp_rsqn1']
            if (reply['status'] != 'ok' or reply['data'].get('rsp_cd') != '00000'
                    or quote['iem_cd'] != candidate['symbol'] or quote['market_status'] != '1'
                    or not now <= received or received.date() != now.date()
                    or quoted <= fill_at
                    or not timedelta(0) <= received - quoted <= timedelta(seconds=30)
                    or type(bid) is not int or type(ask) is not int or type(qty) is not int
                    or bid <= 0 or ask < bid or qty <= 0 or quote.get('bidp1') != bid):
                return {'status': 'unavailable'}
        except (KeyError, TypeError, ValueError, OSError):
            return {'status': 'unavailable'}
        row = {'symbol': candidate['symbol'], 'position_opened': candidate['position_opened'],
               'fade_cycle_id': candidate['cycle_id'], 'time': received.isoformat(), 'quote_time': quoted.isoformat(),
               'bid': bid, 'ask': ask, 'bid_qty': qty}
        with (root / 'fade-post-quotes.jsonl').open('a') as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
        return {'status': 'observed', **row}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sample', action='store_true')
    args = parser.parse_args()
    if not args.sample:
        print(json.dumps({'status': 'sample_not_requested'}))
    else:
        from src.config.loader import load_agent_config
        from src.tools.mcp import MCPServerAdapter
        config = load_agent_config().mcp_servers['nhplug_readonly']
        print(json.dumps(capture(ROOT, MCPServerAdapter('nhplug_readonly', config), datetime.now(KST))))
