"""Read-only marks for KODEX inverse observation cycles. No broker or model calls."""
import argparse
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean

from position_paths import close_after, close_at, day_bars_from_connection, pct
from sqlite_ro import ro_connect

CODE = '114800'


def review(db, day):
    end = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    bars = day_bars_from_connection(db, day).get(CODE, [])
    seen, groups = set(), defaultdict(list)
    sql = ('SELECT data FROM events_v2 WHERE event IN (?,?) AND time>=? AND time<? '
           "AND json_extract(data,'$.observation_only_symbols[0]')=? ORDER BY time")
    for raw, in db.execute(sql, ('market_context', 'decision', day, end, CODE)):
        event = json.loads(raw)
        at = datetime.fromisoformat(event['time'])
        reason = event.get('inverse_market_reason') or 'market_gate_passed'
        market = event.get('market_tone_v1', {}).get('markets', {}).get('코스피', {})
        tone = market.get('tone') or 'unknown'
        key = (at.hour, at.minute // 30, reason, tone)
        if key in seen:
            continue
        base = close_at(bars, at, observed_only=True, max_age=timedelta(minutes=3))
        if base is None:
            continue
        seen.add(key)
        mark = close_after(bars, at + timedelta(minutes=30), observed_only=True)
        news = event.get('news') or []
        groups[(tone, reason)].append({'at': at.isoformat(), 'reference_close': base,
                                       'news_count': len(news),
                                       'news_topics': sorted({item['topic'] for item in news if item.get('topic')}),
                                       'r30_pct': pct(mark, base)})
    rows = []
    for (tone, reason), observations in groups.items():
        usable = [o['r30_pct'] for o in observations if o['r30_pct'] is not None]
        rows.append({'tone': tone, 'market_gate': reason, 'settled': len(usable),
                     'mean_hypothetical_30m_pct': round(mean(usable), 3) if usable else None,
                     'observations': observations})
    return {'day': day, 'symbol': CODE, 'basis': 'observed minute close to 30-minute close, before costs',
            'groups': rows}


def day_review(ledger, day):
    with ro_connect(ledger) as db:
        return review(db, day)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ledger', type=Path, required=True)
    parser.add_argument('--day', type=date.fromisoformat, required=True)
    args = parser.parse_args()
    print(json.dumps(day_review(args.ledger, args.day.isoformat()), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
