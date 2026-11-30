"""Evidence-gated post-stop reentry checks using confirmed paper fills."""
from datetime import datetime, timedelta
from math import isfinite

from adaptive_reentry import PROTECTIVE_EXITS, Decision, Sample, evaluate
from sqlite_ro import ro_connect


def _time(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def classify_stop(fills, reasons, now):
    held, previous_stop, count, current = 0, False, 0, None
    for side, quantity, price, stamp, trigger, cycle, intent_status in fills:
        at = _time(stamp)
        if (at is None or at > now or type(quantity) is not int or quantity <= 0
                or type(price) not in (int, float) or not isfinite(price) or price <= 0
                or side not in ('BUY', 'SELL') or intent_status != 'terminal'):
            return {'status': 'unknown'}
        if side == 'BUY':
            if held == 0 and previous_stop and at.astimezone(now.tzinfo).date() == now.date():
                count += 1
            held += quantity
        else:
            if quantity > held:
                return {'status': 'unknown'}
            held -= quantity
            if held:
                continue
            if at.astimezone(now.tzinfo).date() != now.date():
                continue
            if trigger not in ('risk', 'take_profit', 'manual', 'model'):
                return {'status': 'unknown'}
            if trigger == 'risk':
                reason, reason_time = reasons.get(cycle, (None, None))
                observed = _time(reason_time)
                if observed is None or observed > at or at - observed > timedelta(minutes=10):
                    return {'status': 'unknown'}
                if reason in PROTECTIVE_EXITS:
                    current = {'status': 'stop', 'time': at, 'exit_price': price, 'reason': reason}
                    previous_stop = True
    if held:
        return {'status': 'open'}
    if current:
        return {**current, 'reentries': count}
    return {'status': 'other'}


def confirmed_stop(db, ledger, symbol, now):
    rows = db.execute(
        'SELECT f.side,f.quantity,f.price,f.time,t.trigger,l.cycle_id,i.status '
        'FROM fills f LEFT JOIN sell_order_triggers t ON t.order_id=f.order_id '
        'LEFT JOIN decision_order_links l ON l.order_id=f.order_id '
        'LEFT JOIN intents i ON i.id=f.order_id WHERE f.symbol=? ORDER BY f.rowid', (symbol,)).fetchall()
    if not rows:
        return {'status': 'other'}
    if not any(row[4] == 'risk' for row in rows):
        return classify_stop(rows, {}, now)
    try:
        with ro_connect(ledger, timeout=.1) as conn:
            events = conn.execute(
                "SELECT time,json_extract(data,'$.reason'),json_extract(data,'$.cycle_id') "
                "FROM events_v2 WHERE event='v2_risk_exit' AND time>=? AND time<? "
                "AND json_extract(data,'$.symbol')=? ORDER BY time",
                (now.strftime('%Y-%m-%d'), (now.date() + timedelta(days=1)).isoformat(), symbol)).fetchall()
        reasons = {cycle: (reason, stamp) for stamp, reason, cycle in events if cycle}
    except Exception:
        return {'status': 'unknown'}
    return classify_stop(rows, reasons, now)


def rebound_signal(now, symbol, stopped_at, rows, quote, view, movers, catalyst, model):
    """Bind an already recorded BUY and the current strength evidence to one stopped position."""
    if not isinstance(model, dict) or model.get('symbol') != symbol or model.get('choice') != 'BUY':
        return None
    at = _time(model.get('at'))
    confidence = model.get('confidence')
    if (at is None or stopped_at is None or not stopped_at < at <= now
            or now - at > timedelta(seconds=60) or type(confidence) not in (int, float)
            or not isfinite(confidence) or not .6 <= confidence <= 1):
        return None
    from profit_ladder_evidence import evaluate_strength

    evidence, _ = evaluate_strength(now, symbol, rows, quote, view, movers, catalyst, require_strong_market=False)
    if not evidence:
        return None
    latest, previous = (datetime.strptime(row['bsop_time'], '%H%M%S') for row in rows[:2])
    if latest - previous != timedelta(minutes=1):
        return None
    return {'rebound_bars': 2, 'vwap_recovered': evidence.price_confirmed, 'volume_ratio': evidence.volume_ratio,
            'sector_support': evidence.sector_support, 'catalyst': evidence.catalyst, 'jev_choice': 'BUY',
            'jev_confidence': confidence, 'jev_age_seconds': (now - at).total_seconds(), 'jev_at': at.isoformat(),
            'input_digest': model.get('input_digest'), 'last_bar': latest.strftime('%H:%M:%S'),
            'quote_time': quote.get('hoga_bsop_hour')}


def judge_reentry(stop, now, price, view, index, *, signal=None, snapshot=None, existing_gate=True):
    if stop.get('status') == 'unknown':
        return Decision('unknown', 'stop_history_unconfirmed')
    if stop.get('status') != 'stop':
        return Decision('out_of_scope', 'stop_unconfirmed')
    from market_tone import snapshot as market_tone_snapshot

    tone = market_tone_snapshot(view, now)
    item = tone['markets'].get(index) or {}
    source_at = _time(item.get('intraday_as_of'))
    fresh = (item.get('status') == 'observed' and source_at is not None
             and timedelta(0) <= now-source_at <= timedelta(minutes=5))
    from reentry_market_recovery import market_recovered
    if market_recovered(view, index, now, snapshot=snapshot):
        market = 'recovered'
    else:
        market = 'weak' if fresh and (item.get('regime') == '하락장' or item.get('tone') == '약세') else 'unknown'
    signal = signal or {}
    sample = Sample(symbol='', price=price, last_exit_price=stop['exit_price'],
                    elapsed_seconds=(now-stop['time']).total_seconds(), stop_confirmed=True, flat_confirmed=True,
                    existing_gate=existing_gate, market=market, earlier_reentries=stop['reentries'],
                    rebound_bars=signal.get('rebound_bars'), vwap_recovered=signal.get('vwap_recovered'),
                    volume_ratio=signal.get('volume_ratio'), sector_support=signal.get('sector_support'),
                    catalyst=signal.get('catalyst'), jev_choice=signal.get('jev_choice'),
                    jev_confidence=signal.get('jev_confidence'), jev_age_seconds=signal.get('jev_age_seconds'))
    return evaluate(sample, 'adaptive')


def entry_guard(db, root, symbol, source, closed_today, price, now, view, index, *, snapshot=None, signal_for=None):
    if source not in ('jev', 'watchlist_strength') or symbol not in (closed_today or {}):
        return Decision('out_of_scope', 'stop_unconfirmed'), None
    stop = confirmed_stop(db, root / 'trading-ledger.sqlite3', symbol, now)
    signal = (signal_for(stop, now, view) if signal_for is not None and stop.get('status') == 'stop'
              and price <= stop['exit_price'] else None)
    return judge_reentry(stop, now, price, view, index, signal=signal, snapshot=snapshot), stop
