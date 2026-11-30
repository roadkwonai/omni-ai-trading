from datetime import date, datetime, timedelta


from live_fills import KST


def entry(amount=100, kind='입금'):
    return {'trd_dt': '20261130', 'trd_amt': amount, 'act_trd_tp_nm': kind, 'opi_cus_fnm': 'private'}


def test_daily_sync_preserves_identical_deposits_and_replaces_complete_day(tmp_path):
    import cash_flow as flow

    now = datetime(2026, 11, 30, 8, 20, tzinfo=KST)
    anchor = date(2026, 11, 29)
    calls = []

    def fetch(start, end):
        calls.append((start, end))
        return [entry(), entry(), entry(50, '배당금입금')], [entry(25, '출금')]

    assert flow.sync(tmp_path, 'live-1', anchor, now, fetch, observe=lambda: now + timedelta(seconds=1)) is None
    assert flow.sync(tmp_path, 'live-1', anchor, now + timedelta(seconds=2), fetch, observe=lambda: now) is None
    assert len(calls) == 2
    value = flow.adjustment(tmp_path, 'live-1', anchor, now + timedelta(seconds=1))
    assert (value.net, value.today_net) == (175, 175)
    assert flow.sync(tmp_path, 'live-1', anchor, now + timedelta(minutes=6),
                     lambda *_: ([entry()], []), observe=lambda: now + timedelta(minutes=6, seconds=1)) is None
    assert flow.adjustment(tmp_path, 'live-1', anchor, now + timedelta(minutes=6, seconds=1)).net == 100
    assert b'private' not in (tmp_path / flow.DB).read_bytes()


def test_unknown_flow_blocks_performance_and_keeps_last_complete_rows(tmp_path):
    import cash_flow as flow

    now = datetime(2026, 11, 30, 8, 20, tzinfo=KST)
    anchor = date(2026, 11, 29)
    assert flow.sync(tmp_path, 'live-1', anchor, now, lambda *_: ([entry()], []), observe=lambda: now) is None
    later = now + timedelta(minutes=6)
    assert flow.sync(tmp_path, 'live-1', anchor, later, lambda *_: ([entry(kind='미등록')], []), observe=lambda: later)
    assert flow.adjustment(tmp_path, 'live-1', anchor, later + timedelta(seconds=1)) is None
    from sqlite_ro import ro_connect
    with ro_connect(tmp_path / flow.DB) as db:
        assert db.execute('SELECT deposits FROM cash_flow_day').fetchone() == (10000,)


def test_balance_hides_unverified_return_and_adjusts_confirmed_deposit(tmp_path):
    import cash_flow as flow
    import live_fills
    import overview

    now = datetime(2026, 11, 30, 8, 20, tzinfo=KST)
    anchor = date(2026, 11, 29)
    key = 'live-1'
    items = [{'key': key, 'label': '실계좌 1', 'kind': '실계좌'}]
    records = {key: {'principal_as_of': anchor.isoformat()}}
    assert live_fills.record_balance(tmp_path, key, {'Output_0': {'tot_aet_amt': 1000}}, now + timedelta(seconds=2))

    def rows():
        return overview.balance_overview(items, tmp_path, '2026-11-30', {key: 850}, flow_records=records)

    assert rows()[0]['전체 수익률'] is None
    assert rows()[1]['전체 손익'] is None
    assert flow.sync(tmp_path, key, anchor, now, lambda *_: ([entry()], []), observe=lambda: now + timedelta(seconds=2)) is None
    assert rows()[0]['원금'] == 950
    assert rows()[0]['전체 손익'] == rows()[1]['전체 손익'] == 50
    assert rows()[0]['오늘 변동'] is None


def test_latest_range_rechecks_previous_days_at_midnight(tmp_path):
    import cash_flow as flow

    first = datetime(2026, 11, 30, 23, 59, tzinfo=KST)
    following = datetime(2026, 12, 1, 8, 20, tzinfo=KST)
    anchor = date(2026, 11, 29)
    assert flow.sync(tmp_path, 'live-1', anchor, first, lambda *_: ([entry()], []), observe=lambda: first) is None

    def corrected(start, end):
        assert end == date(2026, 12, 1)
        return ([entry(200)], []) if start == date(2026, 11, 30) else ([], [])

    assert flow.sync(tmp_path, 'live-1', anchor, following, corrected, observe=lambda: following) is None
    checked = flow.adjustment(tmp_path, 'live-1', anchor, following)
    assert (checked.net, checked.today_net, checked.recent_day) == (200, 0, '2026-11-30')
    assert flow.adjustment(tmp_path, 'live-1', anchor, following + timedelta(minutes=11)) is None


def test_internal_transfer_moves_individual_principal_but_not_total(tmp_path):
    import cash_flow as flow
    import live_fills
    import overview

    now = datetime(2026, 11, 30, 8, 20, tzinfo=KST)
    anchor = date(2026, 11, 29)
    keys = ('live-1', 'live-2')
    items = [{'key': key, 'label': key, 'kind': '실계좌'} for key in keys]
    for key, assets, movements in zip(keys, (900, 1100), (([], [entry(kind='이체출금')]), ([entry(kind='이체입금')], []))):
        assert flow.sync(tmp_path, key, anchor, now, lambda *_: movements, observe=lambda: now) is None
        assert live_fills.record_balance(tmp_path, key, {'Output_0': {'tot_aet_amt': assets}}, now)
    rows = overview.balance_overview(items, tmp_path, '2026-11-30', dict.fromkeys(keys, 1000),
                                    flow_records={key: {'principal_as_of': anchor.isoformat()} for key in keys})
    assert [row['원금'] for row in rows] == [900, 1100, 2000, 2000]
    assert [row['전체 손익'] for row in rows] == [0, 0, 0, 0]


def test_cash_flow_must_match_on_both_sides_of_balance_read(tmp_path):
    import cash_flow as flow

    now = datetime(2026, 11, 30, 8, 20, tzinfo=KST)
    anchor = date(2026, 11, 29)
    observed = now + timedelta(seconds=1)
    responses = iter((([], []), ([entry()], [])))
    assert flow.sync(tmp_path, 'live-1', anchor, now, lambda *_: next(responses), observe=lambda: observed)
    assert flow.adjustment(tmp_path, 'live-1', anchor, observed) is None

    later = now + timedelta(minutes=2)
    assert flow.sync(tmp_path, 'live-1', anchor, later, lambda *_: ([entry()], []), observe=lambda: later) is None
    assert flow.adjustment(tmp_path, 'live-1', anchor, later).net == 100
    assert flow.adjustment(tmp_path, 'live-1', anchor, later + timedelta(seconds=1)) is None


def test_incomplete_confirmation_cannot_publish_zero_withdrawals(tmp_path):
    import cash_flow as flow

    now = datetime(2026, 11, 30, 8, 20, tzinfo=KST)
    anchor = date(2026, 11, 29)
    responses = iter((([], []), ([],)))
    assert flow.sync(tmp_path, 'live-1', anchor, now, lambda *_: next(responses), observe=lambda: now)
    assert flow.adjustment(tmp_path, 'live-1', anchor, now) is None


def test_new_day_sync_rechecks_recent_history_after_gap(tmp_path):
    import cash_flow as flow

    first = datetime(2026, 11, 30, 15, 0, tzinfo=KST)
    later = datetime(2026, 12, 3, 8, 20, tzinfo=KST)
    anchor = date(2026, 11, 29)
    assert flow.sync(tmp_path, 'live-1', anchor, first, lambda *_: ([entry()], []), observe=lambda: first) is None

    def corrected(start, end):
        return ([entry(200)], []) if start <= first.date() <= end else ([], [])

    assert flow.sync(tmp_path, 'live-1', anchor, later, corrected, observe=lambda: later) is None
    assert flow.adjustment(tmp_path, 'live-1', anchor, later).net == 200


def test_backfill_continues_after_one_minute_without_publishing_partial_data(tmp_path):
    import cash_flow as flow

    start = datetime(2026, 11, 30, 8, 20, tzinfo=KST)
    anchor = date(2026, 10, 1)
    calls = []

    def fetch(first, last):
        calls.append((first, last))
        return [], []

    assert flow.sync(tmp_path, 'live-1', anchor, start, fetch, observe=lambda: start) is None
    assert flow.adjustment(tmp_path, 'live-1', anchor, start) is None
    assert flow.sync(tmp_path, 'live-1', anchor, start + timedelta(seconds=30), fetch, observe=lambda: start) is None
    assert len(calls) == 1
    later = start + timedelta(seconds=61)
    assert flow.sync(tmp_path, 'live-1', anchor, later, fetch, observe=lambda: later) is None
    assert len(calls) == 2
    assert flow.adjustment(tmp_path, 'live-1', anchor, later) is None


def test_unchanged_daily_totals_are_not_rewritten(tmp_path):
    import cash_flow as flow
    import sqlite3

    now = datetime(2026, 11, 30, 8, 20, tzinfo=KST)
    anchor = date(2026, 11, 29)
    assert flow.sync(tmp_path, 'live-1', anchor, now, lambda *_: ([entry()], []), observe=lambda: now) is None
    with sqlite3.connect(tmp_path / flow.DB) as db:
        db.executescript("""
            CREATE TABLE writes (amount INTEGER);
            CREATE TRIGGER flow_insert AFTER INSERT ON cash_flow_day
            BEGIN INSERT INTO writes VALUES (new.deposits); END;
            CREATE TRIGGER flow_update AFTER UPDATE ON cash_flow_day
            BEGIN INSERT INTO writes VALUES (new.deposits); END;
        """)
        later = now + timedelta(minutes=6)
        assert flow.sync(tmp_path, 'live-1', anchor, later, lambda *_: ([entry()], []), observe=lambda: later) is None
        assert db.execute('SELECT amount FROM writes').fetchall() == []
        later += timedelta(minutes=6)
        assert flow.sync(tmp_path, 'live-1', anchor, later, lambda *_: ([entry(200)], []), observe=lambda: later) is None
        assert db.execute('SELECT amount FROM writes').fetchall() == [(20000,)]
