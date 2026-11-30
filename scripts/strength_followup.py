"""Observation-only performance of strength entries with weak latest volume."""
from __future__ import annotations

import math
import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

KST = ZoneInfo('Asia/Seoul')
HORIZONS = (5, 10, 20)


class Followups:
    def __init__(self, max_pending=100):
        self.max_pending = max_pending
        self.pending = {}

    def restore(self, path, now):
        """Recover unfinished observations from the existing event index."""
        from sqlite_ro import ro_connect

        try:
            with ro_connect(path) as db:
                rows = db.execute(
                    "SELECT event,data FROM events_v2 WHERE event IN ('strength_volume_observation','strength_volume_outcome') "
                    "AND time>=? ORDER BY time,offset",
                    ((now - timedelta(minutes=25)).isoformat(),),
                ).fetchall()
        except sqlite3.Error:
            return
        for kind, raw in rows:
            try:
                event = json.loads(raw)
                key = (event.get('symbol'), event.get('cycle_id'))
                if kind == 'strength_volume_observation' and event.get('observed_at'):
                    self.add(*key, datetime.fromisoformat(event['observed_at']), event.get('ask'),
                             event.get('ask_qty'), event.get('quote_time'))
                elif kind == 'strength_volume_outcome' and key in self.pending:
                    remaining = self.pending[key]['remaining']
                    remaining.discard(event.get('horizon'))
                    if not remaining:
                        del self.pending[key]
            except (TypeError, ValueError, AttributeError):
                continue

    def add(self, symbol, cycle_id, at, ask, qty, quote_time):
        if (not isinstance(symbol, str) or not isinstance(cycle_id, str) or not cycle_id
                or not isinstance(at, datetime) or at.utcoffset() is None
                or type(ask) not in (int, float) or not math.isfinite(ask) or ask <= 0
                or type(qty) is not int or qty < 0):
            return None
        try:
            quote_at = datetime.fromisoformat(quote_time)
            if quote_at.utcoffset() is None or abs((quote_at - at).total_seconds()) > 10:
                return None
        except (TypeError, ValueError, OverflowError):
            return None
        key = (symbol, cycle_id)
        if key in self.pending or len(self.pending) >= self.max_pending:
            return None
        event = {'symbol': symbol, 'cycle_id': cycle_id, 'observed_at': at.isoformat(),
                 'ask': ask, 'ask_qty': qty, 'quote_time': quote_at.isoformat()}
        self.pending[key] = {'event': event, 'at': at.astimezone(KST), 'remaining': {'next', *HORIZONS}}
        return event

    def advance(self, now, rows_for_symbol):
        if not isinstance(now, datetime) or now.utcoffset() is None:
            return []
        now = now.astimezone(KST)
        events, snapshots = [], {}
        for key, state in list(self.pending.items()):
            at = state['at']
            if now.date() != at.date():
                for horizon in sorted(state['remaining'], key=lambda x: 0 if x == 'next' else x):
                    events.append({**state['event'], 'horizon': horizon, 'status': 'incomplete',
                                   'close': None, 'return_pct': None, 'max_drawdown_pct': None})
                del self.pending[key]
                continue
            first_end = at.replace(second=0, microsecond=0) + timedelta(minutes=1)
            if all(now < (first_end if horizon == 'next' else at + timedelta(minutes=horizon))
                   for horizon in state['remaining']):
                continue
            symbol = key[0]
            if symbol not in snapshots:
                snapshots[symbol] = self._minute_rows(now, rows_for_symbol, symbol)
            by_minute = snapshots[symbol]
            for horizon in ('next', *HORIZONS):
                if horizon not in state['remaining']:
                    continue
                boundary = first_end if horizon == 'next' else at + timedelta(minutes=horizon)
                if now < boundary:
                    continue
                last_end = boundary.replace(second=0, microsecond=0)
                expected = [first_end + timedelta(minutes=i) for i in range(int((last_end-first_end).total_seconds() // 60)+1)]
                complete = all(stamp in by_minute for stamp in expected)
                close, low = by_minute.get(last_end, (None, None))
                if not complete and now < boundary + timedelta(minutes=2):
                    continue
                # The first candle began before the quote and cannot prove the post-quote low.
                complete_lows = [by_minute[stamp][1] for stamp in expected[1:] if stamp in by_minute]
                base = state['event']['ask']
                events.append({**state['event'], 'horizon': horizon,
                               'status': 'observed' if complete else 'incomplete',
                               'bar_end': last_end.isoformat(), 'close': close, 'bar_low': low, 'return_pct': round((close / base - 1) * 100, 3) if close else None,
                               'max_drawdown_pct': round(min(0, *(100 * (low / base - 1) for low in complete_lows)), 3)
                               if complete and complete_lows else None,
                               'drawdown_scope': 'complete_bars_after_quote'})
                state['remaining'].remove(horizon)
            if not state['remaining']:
                del self.pending[key]
        return events


    @staticmethod
    def _minute_rows(now, rows_for_symbol, symbol):
        try:
            rows = rows_for_symbol(symbol) or []
        except Exception:
            return {}
        by_minute = {}
        for row in rows:
            try:
                end = datetime.strptime(now.strftime('%Y%m%d') + row['bsop_time'], '%Y%m%d%H%M%S').replace(tzinfo=KST)
                close, low = float(row['stck_prpr']), float(row['stck_lwpr'])
                if end <= now and math.isfinite(close) and math.isfinite(low) and 0 < low <= close:
                    by_minute[end] = (close, low)
            except (TypeError, KeyError, ValueError, OverflowError):
                continue
        return by_minute
