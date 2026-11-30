from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from strength_followup import Followups

KST = ZoneInfo('Asia/Seoul')
AT = datetime(2026, 11, 30, 10, 0, 15, tzinfo=KST)


def bars(count=21):
    start = AT.replace(second=0)
    return [{'bsop_time': (start + timedelta(minutes=i)).strftime('%H%M%S'),
             'stck_prpr': 100 + i, 'stck_lwpr': 99 + i} for i in range(1, count + 1)]


def test_followup_uses_next_complete_bar_and_exact_horizons():
    followups = Followups()
    assert followups.add('005930', 'cycle-1', AT, 100, 10, AT.isoformat())['ask'] == 100
    result = followups.advance(AT + timedelta(minutes=21), lambda _: bars())
    assert [(r['horizon'], r['status']) for r in result] == [
        ('next', 'observed'), (5, 'observed'), (10, 'observed'), (20, 'observed')]
    assert result[0]['close'] == 101
    assert (result[1]['return_pct'], result[1]['max_drawdown_pct']) == (5.0, 0.0)
    assert result[-1]['return_pct'] == 20.0
    assert followups.advance(AT + timedelta(minutes=22), lambda _: bars()) == []


def test_missing_bar_is_not_reported_as_complete_drawdown():
    followups = Followups()
    followups.add('005930', 'cycle-1', AT, 100, 10, AT.isoformat())
    missing = [r for r in bars() if r['bsop_time'] != '100300']
    result = followups.advance(AT + timedelta(minutes=23), lambda _: missing)
    assert result[0]['status'] == 'observed'
    assert all(r['status'] == 'incomplete' and r['max_drawdown_pct'] is None for r in result[1:])


def test_reject_bad_quote_or_ambiguous_timestamp():
    followups = Followups()
    assert followups.add('005930', 'x', AT, 0, 1, AT.isoformat()) is None
    assert followups.add('005930', 'x', AT, 100, 1, None) is None


def test_followup_marks_unfinished_observations_after_trading_day():
    followups = Followups(max_pending=1)
    assert followups.add('005930', 'one', AT, 100, 3, AT.isoformat())
    assert followups.add('016360', 'two', AT, 100, 3, AT.isoformat()) is None
    results = followups.advance(AT + timedelta(days=1), lambda _: [])
    assert [r['status'] for r in results] == ['incomplete'] * 4
    assert followups.add('016360', 'two', AT, 100, 3, AT.isoformat())


def test_followup_rejects_bad_or_outdated_quote():
    followups = Followups()
    assert followups.add('005930', 'x', AT, float('nan'), 1, AT.isoformat()) is None
    assert followups.add('005930', 'x', AT, 100, 1, (AT - timedelta(seconds=11)).isoformat()) is None


def test_followups_read_each_symbol_only_once_when_due():
    followups = Followups()
    calls = []

    def snapshot(symbol):
        calls.append(symbol)
        return bars()

    for cycle in ('a', 'b'):
        followups.add('005930', cycle, AT, 100, 10, AT.isoformat())
    assert followups.advance(AT + timedelta(seconds=5), snapshot) == []
    assert calls == []
    assert len(followups.advance(AT + timedelta(minutes=1), snapshot)) == 2
    assert calls == ['005930']


def test_intermediate_candle_can_recover_before_grace_expires():
    followups = Followups()
    followups.add('005930', 'cycle-1', AT, 100, 10, AT.isoformat())
    missing = [r for r in bars() if r['bsop_time'] != '100300']
    first = followups.advance(AT + timedelta(minutes=5), lambda _: missing)
    assert [r['horizon'] for r in first] == ['next']
    latest = followups.advance(AT + timedelta(minutes=6), lambda _: bars())
    assert [(r['horizon'], r['status']) for r in latest] == [(5, 'observed')]


def test_restart_recovers_only_unfinished_horizons(tmp_path):
    import json
    from trading_ledger import ingest

    cycle = 'a' * 32
    runner = Followups()
    first = runner.add('005930', cycle, AT, 100, 10, AT.isoformat())
    [outcome] = runner.advance(AT + timedelta(minutes=1), lambda _: bars())
    source, db = tmp_path / 'events.jsonl', tmp_path / 'ledger.sqlite3'
    source.write_text(''.join(json.dumps({'event': event, 'time': at.isoformat(), **fields}) + '\n'
                              for event, at, fields in (
                                  ('strength_volume_observation', AT, first),
                                  ('strength_volume_outcome', AT + timedelta(minutes=1), outcome),
                              )))
    ingest(source, db)
    restarted = Followups()
    restarted.restore(db, AT + timedelta(minutes=6))
    assert [(row['horizon'], row['status']) for row in
            restarted.advance(AT + timedelta(minutes=6), lambda _: bars())] == [(5, 'observed')]
