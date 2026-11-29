"""Review IPO start times and strength-candidate timing without sending orders."""
import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
from statistics import median

from ipo_shadow import rules, simulate
from etf_universe import SYMBOLS
from session_times import shifted
from sqlite_ro import ro_connect


def outcomes(rows, at, base):
    if type(base) not in (int, float) or not math.isfinite(base) or base <= 0:
        return {'r5_pct': None, 'r15_pct': None, 'r30_pct': None, 'max_drawdown_30m_pct': None}
    start = at.replace(second=0, microsecond=0)
    if at != start:
        start += timedelta(minutes=1)
    until = start + timedelta(minutes=30)
    marks, peak, drawdown = {}, base, 0.0
    for bar in sorted(rows, key=lambda item: item[0]):
        ended = datetime.combine(start.date(), datetime.strptime(bar[0], '%H:%M').time(), start.tzinfo) + timedelta(minutes=1)
        if start < ended <= until:
            peak = max(peak, bar[1])
            drawdown = min(drawdown, (bar[3] / peak - 1) * 100)
            peak = max(peak, bar[2])
            marks[int((ended - start).total_seconds() // 60)] = round(100 * (bar[4] / base - 1), 3)
    return {'r5_pct': marks.get(5), 'r15_pct': marks.get(15), 'r30_pct': marks.get(30),
            'max_drawdown_30m_pct': round(drawdown, 3) if len(marks) == 30 else None}


def replay_rows(chart, observed):
    combined = dict(observed)
    journal = chart.get('bars') if chart.get('interval') == '1m' else None
    if journal:
        combined.update({row[0]: row for row in journal})
    source = 'journal+ledger' if journal and len(combined) > len(journal) else 'journal' if journal else 'ledger'
    return sorted(combined.values(), key=lambda row: row[0]), source


def review(root, start, end):
    ipo, strength, fresh_strength = [], [], []
    with ro_connect(root / 'trading-journal.sqlite3') as journal, \
         ro_connect(root / 'market-research.sqlite3') as research, \
         ro_connect(root / 'trading-ledger.sqlite3') as ledger:
        for day, raw in journal.execute('SELECT day,data FROM days WHERE day>=? AND day<=? ORDER BY day', (start, end)):
            charts = json.loads(raw).get('charts') or {}
            session = date.fromisoformat(day)
            clock = rules(root, session)
            bases = {c: (n, b) for c, n, b in research.execute(
                "SELECT code,name,base FROM ipo_shadow WHERE day=? AND variant='current' AND base>0", (day,))}
            observed = defaultdict(dict)
            grouped = defaultdict(dict)
            end_day = (session + timedelta(days=1)).isoformat()
            for raw_event, in ledger.execute(
                    "SELECT data FROM events_v2 WHERE time>=? AND time<? AND event IN "
                    "('market_context','decision','ipo_open_observation','strength_priority_review','watchlist_strength') ORDER BY time",
                    (day, end_day)):
                event = json.loads(raw_event)
                if event['event'] == 'ipo_open_observation' and event.get('listed') == day.replace('-', '') and event.get('offer_price'):
                    bases.setdefault(event['symbol'], (event['symbol'], event['offer_price']))
                for key, bars in (event.get('market_bars') or {}).items():
                    code = SYMBOLS.get(key, key)
                    for bar in bars:
                        hhmm = bar['bsop_time'][:2] + ':' + bar['bsop_time'][2:4]
                        observed[code].setdefault(hhmm, [hhmm, *(float(bar[k]) for k in
                                                                ('stck_oprc','stck_hgpr','stck_lwpr','stck_prpr','vol'))])
                if event.get('cycle_id') and (event['event'] != 'market_context' or event.get('context') == 'entry'):
                    events = grouped[event['cycle_id']]
                    if event['event'] == 'strength_priority_review':
                        events.setdefault('priority', {})[event.get('symbol')] = event
                    else:
                        events[event['event']] = event
            for code, (name, base) in bases.items():
                rows, source = replay_rows(charts.get(code) or {}, observed[code])
                if not rows or rows[0][0] != shifted('09:00', session):
                    continue
                first = datetime.strptime(rows[0][0], '%H:%M')
                contiguous = []
                for i, row in enumerate(rows):
                    if row[0] != (first + timedelta(minutes=i)).strftime('%H:%M'):
                        break
                    contiguous.append(row)
                arms = {}
                for start_time in ('09:10', '09:20'):
                    trades = simulate(contiguous, base, 'current', {**clock, 'start': shifted(start_time, session)})
                    arms[start_time] = [{**t, **outcomes(rows, datetime.fromisoformat(f"{day}T{t['buy']}:00+09:00"), t['buy_price'])}
                                        for t in trades]
                ipo.append({'day': day, 'code': code, 'name': name, 'arms': arms, 'bars_source': source,
                            'last_contiguous_bar': contiguous[-1][0], 'full_exit_window': contiguous[-1][0] >= clock['flatten']})
            seen = set()
            first_eligible = set()
            for events in grouped.values():
                for code, priority in (events.get('priority') or {}).items():
                    if code in first_eligible or priority.get('why') != 'eligible' or not priority.get('bar_end') or not priority.get('price'):
                        continue
                    first_eligible.add(code)
                    at = datetime.fromisoformat(priority['time'])
                    bar_end = datetime.fromisoformat(priority['bar_end'])
                    rows, source = replay_rows(charts.get(code) or {}, observed[code])
                    fresh_strength.append({'day': day, 'code': code, 'at': at.isoformat(),
                                           'bar_end_to_review_s': round((at - bar_end).total_seconds(), 3), 'bars_source': source,
                                           **outcomes(rows, at, priority['price'])})
                pick = events.get('watchlist_strength')
                if pick is None or (code := pick.get('symbol')) in seen:
                    continue
                at = datetime.fromisoformat(pick['time'])
                context = events.get('market_context') or {}
                bars = (context.get('market_bars') or {}).get(code) or []
                priority = (events.get('priority') or {}).get(code)
                if priority and priority.get('bar_end') and priority.get('price'):
                    bar_end, price = datetime.fromisoformat(priority['bar_end']), priority['price']
                elif bars:
                    bar_end = datetime.strptime(day + bars[0]['bsop_time'], '%Y-%m-%d%H%M%S').replace(tzinfo=at.tzinfo)
                    bar_end += timedelta(minutes=1)
                    price = float(bars[0]['stck_prpr'])
                else:
                    continue
                if bar_end > at or price <= 0:
                    continue
                seen.add(code)
                rows, source = replay_rows(charts.get(code) or {}, observed[code])
                strength.append({'day': day, 'code': code, 'at': at.isoformat(),
                                 'bar_end_to_pick_s': round((at - bar_end).total_seconds(), 3), 'bars_source': source,
                                 'context_to_pick_s': round((at - datetime.fromisoformat(context['time'])).total_seconds(), 3)
                                 if context.get('time') else None,
                                 'priority_to_pick_s': round((at - datetime.fromisoformat(priority['time'])).total_seconds(), 3)
                                 if priority and priority.get('bar_end') else None,
                                 **outcomes(rows, at, price)})
    return {'ipo': ipo, 'strength': strength, 'fresh_strength': fresh_strength,
            'strength_bar_end_to_pick_median_s': median(x['bar_end_to_pick_s'] for x in strength) if strength else None}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--from-day', type=date.fromisoformat, required=True)
    parser.add_argument('--through-day', type=date.fromisoformat, required=True)
    args = parser.parse_args()
    print(json.dumps(review(args.root, args.from_day.isoformat(), args.through_day.isoformat()),
                     ensure_ascii=False, indent=2))
