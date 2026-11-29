from datetime import date
import json
import sqlite3

import journal_account_summary as summary


def _day(day, paper, real):
    def book(value):
        return {'label': '계좌', 'fills': [{'side': 'BUY', 'amount': 1000}, {'side': 'SELL', 'pnl': value}]}
    return {'day': day, 'system': {'trading_day': True}, 'books': {'paper': book(paper), 'live-1': book(real)}}


def test_historical_balance_streak_and_partial_coverage(tmp_path):
    runtime = tmp_path / 'nhplug'
    path = runtime / 'shared-etf-paper' / 'account-snapshots.jsonl'
    path.parent.mkdir(parents=True)
    snapshots = [{'time': '2026-11-27T09:00:00+09:00', 'total_assets': 9000, 'invested': 1000, 'evaluation': 1100},
                 {'time': '2026-11-27T15:00:00+09:00', 'total_assets': 10000, 'invested': 1000, 'evaluation': 1200},
                 {'time': '2026-11-30T15:00:00+09:00', 'total_assets': 90000, 'invested': 1000, 'evaluation': 1500}]
    path.write_text('\n'.join(map(json.dumps, snapshots)))
    live = runtime / 'live-balance-live-1.jsonl'
    live.write_text(json.dumps({'time': '2026-11-30T15:00:00+09:00', 'total_assets': 99000}))
    with sqlite3.connect(runtime / 'settings-history.sqlite3') as conn:
        conn.execute('CREATE TABLE changes (time TEXT, kind TEXT, key TEXT, new TEXT)')
        conn.executemany('INSERT INTO changes VALUES (?,?,?,?)', [
            ('2026-11-26T10:00:00+09:00', 'accounts', 'paper-shared.principal_krw', '8000'),
            ('2026-11-28T10:00:00+09:00', 'accounts', 'paper-shared.principal_krw', '70000')])
    db = runtime / 'shared-etf-paper' / 'trading-journal.sqlite3'
    records = [_day('2026-11-26', 5, -5), _day('2026-11-27', 10, -10)]
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE days (day TEXT PRIMARY KEY, data TEXT)')
        conn.executemany('INSERT INTO days VALUES (?,?)', [(row['day'], json.dumps(row)) for row in records])
    result = summary.collect(records[-1], runtime=runtime, db=db)
    paper, real = result['scopes']['paper'], result['scopes']['real']
    assert paper['assets'] == 10000 and paper['valuation'] == 200 and paper['valuation_pct'] == 20
    assert paper['overall'] == 2000 and paper['overall_pct'] == 25
    assert paper['realized'] == 10 and paper['realized_pct'] == 1
    assert paper['streak'] == {'days': 2, 'direction': '수익', 'profit': 15}
    assert real['assets'] is None and not real['complete'] and real['realized'] == -10
    assert real['streak'] == {'days': 2, 'direction': '손실', 'profit': -15}


def test_weekend_skips_but_unknown_weekday_and_missing_accounts_stop():
    friday = _day('2026-11-27', 10, -10)
    monday = _day('2026-11-30', 20, -20)
    records = [(date(2026, 11, 30), monday), (date(2026, 11, 27), friday)]
    assert summary._streak(date(2026, 11, 30), ('paper',), records)['days'] == 2
    assert summary._streak(date(2026, 12, 1), ('paper',), records) is None
    del friday['books']['live-1']
    assert summary._streak(date(2026, 11, 30), ('live-1',), records)['days'] == 1


def test_live_summary_keeps_the_day_and_account_scope_even_without_fills(tmp_path):
    record = _day('2026-11-27', 10, -10)
    record['books']['live-2'] = {'label': '실계좌 2 (장기투자)', 'fills': []}
    path = tmp_path / 'live-balance-live-2.jsonl'
    path.write_text('\n'.join(json.dumps({'time': time, 'total_assets': value}) for time, value in [
        ('2026-11-27T09:00:00+09:00', 100), ('2026-11-27T15:30:00+09:00', 110),
        ('2026-11-30T15:30:00+09:00', 130)]))
    [(row, totals)] = summary.live_summaries(record, runtime=tmp_path, keys=('live-2',))
    assert row['key'] == 'live-2' and row['stamp'].strftime('%H:%M') == '15:30'
    assert totals['assets'] == 110 and totals['realized'] == 0 and totals['overall_pct'] is None
    assert summary.live_asset_history(tmp_path, 'live-2', date(2026, 11, 26), date(2026, 11, 27)) == {date(2026, 11, 27): 110}
