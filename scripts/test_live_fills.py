import tempfile
import unittest

import live_fills as lf


def row(no, side, qty, price, at='093015', filled=None):
    return {'itg_orr_no': no, 'iem_cd': '005930', 'sby_dit_cd_nm': side, 'orr_qty': qty, 'tot_cns_qty': filled if filled is not None else qty,
            'cns_avg_uit_pr': price, 'orr_tmd': at}


class LiveFillsTests(unittest.TestCase):
    def test_filled_orders_are_kept_and_partial_fills_update_in_place(self):
        with tempfile.TemporaryDirectory() as d:
            history = {'_day': '20261113', 'Output_0': [row(11, '현금매수', 2, '213,000', filled=1), row(12, '현금매도', 1, 0, filled=0),
                                                        {'itg_orr_no': 'x'}]}
            self.assertEqual(lf.record(d, 'live-1', history), 1)
            history['Output_0'][0] = row(11, '현금매수', 2, 212500)
            lf.record(d, 'live-1', history)
            lf.record(d, 'live-2', {'_day': '20261113', 'Output_0': [row(21, '현금매도', 1, 9800, '110000')]})
            self.assertEqual(lf.rows(d, 'live-1'), [{'time': '2026-11-13T09:30:15+09:00', 'symbol': '005930', 'side': 'BUY',
                                                     'qty': 2, 'price': 212500.0, 'order_no': 11}])
            self.assertEqual(lf.rows(d, 'live-2')[0]['side'], 'SELL')
            self.assertEqual(lf.rows(d, 'live-3'), [])
        self.assertEqual(lf.record('/nonexistent/dir', 'live-1', {'_day': '20261113', 'Output_0': [row(1, '매수', 1, 1)]}), 0)


if __name__ == '__main__':
    unittest.main()


def test_record_balance_keeps_totals_every_five_minutes(tmp_path):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from live_fills import balances, record_balance
    at = datetime(2026, 11, 18, 9, 40, tzinfo=ZoneInfo('Asia/Seoul'))
    page = {'Output_0': {'orr_pbl_amt1': '0', 'tot_aet_amt': '1,000,000', 'tot_byn_amt': '990000', 'tot_eal_amt': '1000000'}}
    assert record_balance(tmp_path, 'live-1', page, at)  # all invested: cash 0 is a real balance
    assert not record_balance(tmp_path, 'live-1', page, at + timedelta(minutes=2))  # within 5 minutes
    no_total = {'Output_0': {'orr_pbl_amt1': '400000', 'tot_eal_amt': '610000'}}
    assert record_balance(tmp_path, 'live-1', no_total, at + timedelta(minutes=6))  # falls back to cash + evaluation
    assert not record_balance(tmp_path, 'live-1', {'Output_0': {}}, at + timedelta(minutes=20))  # nothing to record
    assert not record_balance(tmp_path, 'live-1', None, at + timedelta(minutes=30))  # never raises
    rows = balances(tmp_path, 'live-1', '2026-11-18')
    assert [r['total_assets'] for r in rows] == [1000000, 1010000] and rows[0]['cash'] == 0
    assert balances(tmp_path, 'live-2', '2026-11-18') == []


def test_an_impossible_balance_is_rejected_and_never_read(tmp_path):
    """11-23: a paged balance's first page has cash but zero totals; 7 such rows showed the account at -100%."""
    import json
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from live_fills import REJECTED, balances, plausible, record_balance
    at = datetime(2026, 11, 23, 14, 42, tzinfo=ZoneInfo('Asia/Seoul'))
    zero = {'Output_0': {'orr_pbl_amt1': 1322754, 'tot_aet_amt': 0, 'tot_byn_amt': 0, 'tot_eal_amt': 0}}
    held = {'Output_0': {'orr_pbl_amt1': 1322754, 'tot_aet_amt': 1500255, 'tot_byn_amt': 0, 'tot_eal_amt': 0},
            'Output_1': [{'iem_cd': '005930', 'rsdl_qty': 1}]}
    assert not record_balance(tmp_path, 'live-1', zero, at) and not record_balance(tmp_path, 'live-1', held, at)
    assert balances(tmp_path, 'live-1', '2026-11-23') == [] and not (tmp_path / 'live-balance-live-1.jsonl').exists()
    kept = [json.loads(line) for line in (tmp_path / REJECTED).read_text().splitlines()]
    assert [r['account'] for r in kept] == ['live-1', 'live-1'] and all(r['reason'] for r in kept)
    empty = {'Output_0': {'orr_pbl_amt1': 0, 'tot_aet_amt': 0, 'tot_byn_amt': 0, 'tot_eal_amt': 0}}
    assert record_balance(tmp_path, 'live-1', empty, at + timedelta(minutes=6))  # an empty account really is 0
    (tmp_path / 'live-balance-live-2.jsonl').write_text(json.dumps({'time': at.isoformat(), 'cash': 5.0, 'total_assets': 0.0}) + '\n')
    assert balances(tmp_path, 'live-2', '2026-11-23') == []  # an old bad row is not read either
    assert not plausible({'total_assets': None}) and not plausible({'total_assets': float('nan')}) and not plausible('x')


def test_rows_take_the_submission_time_when_nh_gives_no_clock(tmp_path):
    import json
    import sqlite3
    from live_fills import NAME, SCHEMA, rows
    with sqlite3.connect(tmp_path / NAME) as db:
        db.execute(SCHEMA)
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?,?,?,?)', [
            ('live-1', '20261118', 20, '005930', 'SELL', 1, 195100, '2026-11-18T00:00:00+09:00', 'x'),
            ('live-1', '20261118', 10, '005930', 'BUY', 1, 197200, '2026-11-18T00:00:00+09:00', 'x'),
            ('live-1', '20261118', 30, '114800', 'BUY', 5, 1354, '2026-11-18T00:00:00+09:00', 'x')])  # never logged
    with sqlite3.connect(tmp_path / 'live-orders.sqlite3') as db:
        db.execute('CREATE TABLE live_intents (fingerprint TEXT, day TEXT, order_number INTEGER)')
        db.executemany('INSERT INTO live_intents VALUES (?,?,?)', [('a', '20261118', 10), ('b', '20261118', 20)])
    (tmp_path / 'live-follow.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in [
        {'time': '2026-11-18T09:58:17+09:00', 'account': 'live-1', 'action': 'BUY', 'intent': 'a'},
        {'time': '2026-11-18T10:10:14+09:00', 'account': 'live-1', 'action': 'SELL', 'intent': 'b'},
        {'time': '2026-11-18T10:10:14+09:00', 'account': 'live-2', 'action': 'SELL', 'intent': 'a'}]))
    got = [(r['order_no'], r['time'][11:19]) for r in rows(tmp_path, 'live-1')]
    assert got == [(10, '09:58:17'), (20, '10:10:14'), (30, '00:00:00')]  # order-number order; unknown stays as stored


def test_rows_read_each_executor_log_once_for_any_number_of_days(tmp_path, monkeypatch):
    """Review 3 M7: every recorded live fill has no clock, so one log read per day made rows() quadratic in days.
    Order numbers repeat across days (they restart daily): a day's time must come from that day's intent only."""
    import json
    import sqlite3
    from pathlib import Path
    from live_fills import NAME, SCHEMA, order_times, rows
    days = ['2026-11-16', '2026-11-17', '2026-11-18']
    with sqlite3.connect(tmp_path / NAME) as db:
        db.execute(SCHEMA)
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?,?,?,?)', [
            ('live-1', d.replace('-', ''), 10, '005930', 'BUY', 1, 197200, f'{d}T00:00:00+09:00', 'x') for d in days])
    with sqlite3.connect(tmp_path / 'live-orders.sqlite3') as db:
        db.execute('CREATE TABLE live_intents (fingerprint TEXT, day TEXT, order_number INTEGER)')
        db.executemany('INSERT INTO live_intents VALUES (?,?,?)', [(f'fp{i}', d.replace('-', ''), 10) for i, d in enumerate(days)])
    (tmp_path / 'live-follow.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in [
        {'time': f'{d}T09:0{i}:00+09:00', 'account': 'live-1', 'action': 'BUY', 'intent': f'fp{i}'} for i, d in enumerate(days)]))
    reads = []
    real = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda self, *a, **k: reads.append(self.name) or real(self, *a, **k))
    got = [(r['time'][:10], r['time'][11:19]) for r in rows(tmp_path, 'live-1')]
    assert got == [('2026-11-16', '09:00:00'), ('2026-11-17', '09:01:00'), ('2026-11-18', '09:02:00')]
    assert reads.count('live-follow.jsonl') == 1
    assert order_times(tmp_path, 'live-1', '2026-11-17') == {10: '2026-11-17T09:01:00+09:00'}  # the dashboard's one-day form


def test_a_fill_keeps_the_time_it_was_first_confirmed(tmp_path):
    """NH gives live fills no clock (time 00:00): the first look that showed the fill is the closest record there is. 11-24
    every later look overwrote it with 15:17."""
    import sqlite3
    from datetime import datetime
    from unittest.mock import patch
    import live_fills
    row = {'itg_orr_no': 7, 'iem_cd': '005930', 'sby_dit_cd_nm': '현금매도', 'tot_cns_qty': 1, 'cns_avg_uit_pr': 187600}
    class Clock(datetime):
        at = None
        @classmethod
        def now(cls, tz=None): return cls.at.replace(tzinfo=tz)
    recorded = []
    for hhmm, qty in ((937, 1), (1517, 1), (1518, 2)):  # seen, seen again, more filled
        Clock.at = datetime(2026, 11, 24, hhmm // 100, hhmm % 100)
        with patch.object(live_fills, 'datetime', Clock):
            live_fills.record(tmp_path, 'live-1', {'_day': '20261124', 'Output_0': [{**row, 'tot_cns_qty': qty}]})
        with sqlite3.connect(tmp_path / live_fills.NAME) as db:
            recorded.append(db.execute('SELECT quantity,substr(recorded,12,5) FROM fills').fetchall())
    assert recorded == [[(1, '09:37')], [(1, '09:37')], [(2, '15:18')]]


def test_display_refresh_reuses_fresh_balance_and_backs_off_on_failure(tmp_path):
    from datetime import datetime, timedelta

    now = datetime(2026, 11, 30, 8, 20, tzinfo=lf.KST)
    balance = {'Output_0': {'tot_aet_amt': 5_042_616}}
    assert lf.record_balance(tmp_path, 'live-1', {'Output_0': {'tot_aet_amt': 1_543_893}},
                             now - timedelta(days=3))
    calls = []

    def fetch():
        calls.append(True)
        return balance, observed

    observed = now + timedelta(seconds=2)
    assert lf.refresh_balance(tmp_path, 'live-1', fetch, now) is None
    assert lf.balances(tmp_path, 'live-1', '2026-11-30')[-1]['total_assets'] == 5_042_616
    assert lf.refresh_balance(tmp_path, 'live-1', fetch, now + timedelta(seconds=20)) is None
    assert len(calls) == 1
    observed = now + timedelta(seconds=22)
    assert lf.refresh_balance(tmp_path, 'live-1', fetch, now + timedelta(seconds=20), force=True) is None
    assert len(calls) == 2

    def unavailable():
        calls.append(False)
        raise TimeoutError

    later = now + timedelta(minutes=6)
    assert lf.refresh_balance(tmp_path, 'live-1', unavailable, later) == '잔고 조회 실패'
    assert lf.refresh_balance(tmp_path, 'live-1', unavailable, later + timedelta(seconds=1), force=True)
    assert calls.count(False) == 1
    latest = lf.balances(tmp_path, 'live-1', '2026-11-30')[-1]
    assert latest['total_assets'] == 5_042_616
    assert latest['time'] == observed.isoformat()


def test_concurrent_dashboard_refresh_uses_one_broker_call(tmp_path):
    from datetime import datetime

    now = datetime(2026, 11, 30, 8, 20, tzinfo=lf.KST)

    def concurrent_fetch():
        raise AssertionError('second screen must not reach the broker')

    def fetch():
        assert lf.refresh_balance(tmp_path, 'live-1', concurrent_fetch, now, force=True) == '다른 화면에서 잔고 갱신 중'
        return {'Output_0': {'tot_aet_amt': 5_042_616}}, now

    assert lf.refresh_balance(tmp_path, 'live-1', fetch, now, force=True) is None
    assert lf.refresh_balance(tmp_path, 'live-1', concurrent_fetch, now, force=True) is None


def test_latest_balance_uses_observation_time_and_skips_bad_records(tmp_path):
    path = tmp_path / 'live-balance-live-1.jsonl'
    path.write_text(
        '{"time":"2026-11-30T09:30:00+09:00","total_assets":200}\n'
        '{"time":"2026-11-30T09:00:00+09:00","total_assets":100}\n'
        '{"time":"2026-11-30T10:00:00+09:00","total_assets":0,"cash":100}\n'
        '{"time":'
    )
    with path.open('ab') as stream:
        stream.write(b'\xff\n')
    latest, first = lf.balance_snapshots(path, '2026-11-30')
    assert (latest['total_assets'], first['total_assets']) == (200, 100)


def test_first_manual_refresh_sees_deposit_after_recent_automatic_snapshot(tmp_path):
    from datetime import datetime, timedelta

    now = datetime(2026, 11, 30, 8, 20, tzinfo=lf.KST)
    assert lf.record_balance(tmp_path, 'live-1', {'Output_0': {'tot_aet_amt': 100}}, now)
    observed = now + timedelta(seconds=3)
    assert lf.refresh_balance(tmp_path, 'live-1', lambda: (
        {'Output_0': {'tot_aet_amt': 200}}, observed), observed, force=True) is None
    latest, _ = lf.balance_snapshots(lf.balance_file(tmp_path, 'live-1'), '2026-11-30')
    assert latest['total_assets'] == 200


def test_slow_failed_query_gets_full_backoff_after_completion(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    import time

    now = datetime(2026, 11, 30, 8, 20, tzinfo=lf.KST)
    ticks = iter((0.0, 70.0, 71.0))
    monkeypatch.setattr(time, 'monotonic', lambda: next(ticks))

    def fetch():
        raise TimeoutError

    assert lf.refresh_balance(tmp_path, 'live-1', fetch, now) == '잔고 조회 실패'
    assert lf.refresh_balance(tmp_path, 'live-1', fetch, now + timedelta(seconds=71), force=True) == '잠시 후 다시 조회할 수 있습니다'


def test_new_snapshot_remains_readable_after_an_interrupted_append(tmp_path):
    from datetime import datetime

    path = lf.balance_file(tmp_path, 'live-1')
    path.write_bytes(b'{"time":"2026-11-30T08:00:00+09:00","total_assets":100}\n{"broken":"\xff')
    now = datetime(2026, 11, 30, 8, 20, tzinfo=lf.KST)
    assert lf.record_balance(tmp_path, 'live-1', {'Output_0': {'tot_aet_amt': 200}}, now)
    latest, first = lf.balance_snapshots(path, '2026-11-30')
    assert (latest['total_assets'], first['total_assets']) == (200, 100)
    assert [row['total_assets'] for row in lf.balances(tmp_path, 'live-1', '2026-11-30')] == [100, 200]


def test_late_partial_snapshot_cannot_replace_newer_fill(tmp_path):
    import live_fills
    row = {'itg_orr_no': 42, 'iem_cd': '005930', 'tot_cns_qty': 2,
           'cns_avg_uit_pr': 100, 'sby_dit_cd_nm': '매수'}
    live_fills.record(tmp_path, 'live-3', {'_day': '20261201', 'Output_0': [row]})
    live_fills.record(tmp_path, 'live-3', {'_day': '20261201',
                                         'Output_0': [{**row, 'tot_cns_qty': 1, 'cns_avg_uit_pr': 99}]})
    fill, = live_fills.rows(tmp_path, 'live-3')
    assert (fill['qty'], fill['price']) == (2, 100)
