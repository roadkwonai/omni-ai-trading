import json
from datetime import date, datetime

import pytest

from pullback_entry_report import entry_report
from trading_ledger import ingest


def at(hourminute, second='00'):
    return f'2026-12-01T{hourminute}:{second}+09:00'


def row(code, ask, minute='09:03'):
    return {
        'event': 'pullback_entry_observation', 'time': at(minute, '05'),
        'cycle_id': 'a' * 32, 'symbol': code, 'status': 'observed',
        'market_open': at('09:00'), 'open_price': 11190,
        'ask': ask, 'ask_qty': 10 if ask else None, 'quote_time': at(minute, '04'),
        'bars': [{'time': at('09:02'), 'received_at': at('09:02', '01'),
                  'open': 11200, 'high': 11220, 'low': 11180, 'close': 11190, 'volume': 500}],
    }


def test_first_entry_report_uses_indexed_candidate_data_without_fills(tmp_path):
    events = [row('417200', None), row('417200', 11180), row('121600', 11200), row('010140', None)]
    path = tmp_path / 'events.jsonl'
    path.write_text(''.join(json.dumps(event) + '\n' for event in events))
    ledger = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(path, ledger) == 4
    assert ingest(path, ledger) == 0
    report = entry_report(ledger, date(2026, 12, 1))
    assert len(report['entry_candidates']) == 3
    result = {item['symbol']: item for item in report['entry_candidates']}
    assert result['417200']['opening'] == 'wait'
    assert result['121600']['opening'] == 'pass'
    assert result['010140']['quote_state'] == 'unknown'
    assert entry_report(ledger, date(2026, 11, 30))['entry_candidates'] == []


def test_candidate_report_does_not_merge_symbols_or_cycles_with_equal_timestamps(tmp_path):
    events = [
        {**row('417200', 11180), 'cycle_id': 'a' * 32},
        {**row('417200', 11200), 'cycle_id': 'b' * 32},
        {**row('121600', 11210), 'cycle_id': 'a' * 32},
        {**row('121600', 11220), 'cycle_id': 'b' * 32},
    ]
    path, ledger = tmp_path / 'events.jsonl', tmp_path / 'trading-ledger.sqlite3'
    path.write_text(''.join(json.dumps(event) + '\n' for event in events), encoding='utf-8')
    assert ingest(path, ledger) == 4

    candidates = entry_report(ledger, date(2026, 12, 1))['entry_candidates']
    assert sorted((item['symbol'], item['ask']) for item in candidates) == [
        ('121600', 11210), ('121600', 11220), ('417200', 11180), ('417200', 11200),
    ]


def test_missing_ledger_is_distinguished_from_empty_day(tmp_path):
    assert entry_report(tmp_path / 'missing.sqlite3', date(2026, 12, 1))['status'] == 'unavailable'


def test_unverified_provider_bars_are_preserved_without_passing_opening(tmp_path):
    event = row('417200', 11180)
    event.update(status='unverified', reason='bar_time_semantics_unverified',
                 raw_bars=event['bars'], bars=[])
    path = tmp_path / 'events.jsonl'
    path.write_text(json.dumps(event) + '\n')
    ledger = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(path, ledger) == 1
    from sqlite_ro import ro_connect
    with ro_connect(ledger) as db:
        persisted = json.loads(db.execute('SELECT data FROM events_v2').fetchone()[0])
    assert len(persisted['raw_bars']) == 1
    assert persisted['bars'] == []
    result = entry_report(ledger, date(2026, 12, 1))['entry_candidates'][0]
    assert result['opening'] == result['pullback'] == 'unknown'


def test_report_compares_the_two_reconfirmation_rules_on_the_same_received_bars(tmp_path):
    def candle(minute, low, high, close, volume):
        return {'time': at(minute), 'received_at': at(minute, '01'), 'open': close,
                'low': low, 'high': high, 'close': close, 'volume': volume}

    dip = candle('10:02', 123400, 123900, 123800, 886)
    recovery_bar = candle('10:03', 123800, 124800, 124800, 2319)
    lowered = candle('10:04', 124100, 124800, 124700, 741)
    first = {**row('062040', 124700, '10:03'), 'bars': [dip, recovery_bar], 'market_relative_pct': 0.3}
    second = {**row('062040', 124300, '10:04'), 'cycle_id': 'b' * 32, 'bars': [dip, recovery_bar, lowered],
              'market_relative_pct': 0.2}
    log = tmp_path / 'events.jsonl'
    log.write_text(''.join(json.dumps(event) + '\n' for event in (first, second)))
    ledger = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(log, ledger) == 2
    before, after = entry_report(ledger, date(2026, 12, 1))['entry_candidates']
    assert before['pullback'] == 'pass'
    assert after['strict_reason'] == 'signal_close_weakened'
    assert after['level'] == 'pass'


@pytest.mark.parametrize(('market_at', 'figures_at', 'market_status', 'expected'), [
    ('09:56', '09:56', 'observed', 'pass'),
    ('09:55', '09:56', 'observed', 'unknown'),
    ('09:53', '09:53', 'observed', 'unknown'),
    ('09:57', '09:57', 'observed', 'unknown'),
    ('09:56', '09:56', 'stale_reused', 'unknown'),
    ('09:56', None, 'observed', 'unknown'),
])
def test_candidate_report_reuses_only_aligned_fresh_market_evidence(tmp_path, market_at, figures_at, market_status, expected):
    from nh_paper_isolated import entry_candidate_observation

    def bar(stamp, low, high, close, volume):
        return {'bsop_date': '20261201', 'bsop_time': stamp, 'stck_oprc': close,
                'stck_lwpr': low, 'stck_hgpr': high, 'stck_prpr': close, 'vol': volume}

    code = '417200'
    chart = {'status': 'ok', 'bars_requested_at': at('09:56', '04'), 'bars_received_at': at('09:56', '05'),
             'data': {'rsp_cd': '00000', 'Output_0': {'iem_cd': code}, 'Output_1': [
                 bar('095400', 9900, 10010, 10000, 100), bar('095500', 9950, 10030, 10020, 200)]}}
    tone = {'schema_version': 1, 'as_of': at(market_at),
            'markets': {'코스닥': {'status': market_status, 'change_pct': 0.5}},
            'candidates': {code: {'market': '코스닥', 'change_pct': 1.5, 'relative_change_pp': 1.0,
                                  'figures_as_of': at(figures_at) if figures_at else None}}}
    stamp = at('09:56', '06')
    event = entry_candidate_observation(code, 'a' * 32, {code: chart}, datetime.fromisoformat(stamp),
                                        market_open=at('09:00'), market_tone_v1=tone, verified_bar_stamp='end',
                                        quote={'askp': 10020, 'askp1': 10020, 'askp_rsqn1': 20,
                                               'hoga_bsop_hour': '09:56:05'})
    path, ledger = tmp_path / 'events.jsonl', tmp_path / 'trading-ledger.sqlite3'
    path.write_text(json.dumps({'event': 'pullback_entry_observation', 'time': stamp, **event}) + '\n')
    assert ingest(path, ledger) == 1
    [candidate] = entry_report(ledger, date(2026, 12, 1))['entry_candidates']
    assert candidate['pullback'] == expected


def test_late_stale_quote_cannot_replace_fresh_candidate_and_market_evidence(tmp_path):
    first = row('417200', 11180)
    first['open_price'] = 11190.0
    first['market_tone_v1'] = {
        'schema_version': 1, 'as_of': at('09:02'),
        'markets': {'코스닥': {'status': 'observed', 'from_open_pct': 0.4, 'intraday_as_of': at('09:02')}},
        'candidates': {'417200': {'market': '코스닥'}, '005930': {'market': '코스피'}},
    }
    later = {**first, 'time': at('09:03', '50'), 'ask': 11300}
    log = tmp_path / 'events.jsonl'
    log.write_text(''.join(json.dumps(event) + '\n' for event in (first, later)))
    ledger = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(log, ledger) == 2
    [result] = entry_report(ledger, date(2026, 12, 1))['entry_candidates']
    assert (result['ask'], result['opening']) == (11180, 'wait')
    from sqlite_ro import ro_connect
    with ro_connect(ledger) as db:
        persisted = json.loads(db.execute('SELECT data FROM events_v2 ORDER BY offset LIMIT 1').fetchone()[0])
    assert persisted['market_tone_v1']['markets']['코스닥']['from_open_pct'] == 0.4
    assert list(persisted['market_tone_v1']['candidates']) == ['417200']


def test_large_relative_value_does_not_stop_ledger_import(tmp_path):
    event = row('417200', 11180)
    event['market_relative_pct'] = 10**400
    log = tmp_path / 'events.jsonl'
    log.write_text(json.dumps(event) + '\n')
    assert ingest(log, tmp_path / 'trading-ledger.sqlite3') == 1


def test_report_reuses_unavailable_verdict_and_preserves_zero_depth(tmp_path, monkeypatch):
    import pullback_entry_report as report_module

    event = row('417200', 11180)
    event['ask_qty'] = 0
    log = tmp_path / 'events.jsonl'
    log.write_text(json.dumps(event) + '\n')
    ledger = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(log, ledger) == 1
    original = report_module.signal_evaluator
    calls = []

    def track(*args):
        evaluate = original(*args)

        def count(**kwargs):
            calls.append(kwargs['kind'])
            return evaluate(**kwargs)

        return count

    monkeypatch.setattr(report_module, 'signal_evaluator', track)
    [result] = entry_report(ledger, date(2026, 12, 1))['entry_candidates']
    assert calls == ['recovery']
    assert result['quote_state'] == 'empty'
    assert result['pullback'] == result['breakout'] == 'unknown'


def test_duplicate_quote_with_missing_depth_does_not_hide_observed_zero(tmp_path):
    original = {**row('417200', 11180), 'ask_qty': 0}
    retry = {**original, 'time': at('09:03', '06'), 'ask_qty': None}
    log = tmp_path / 'events.jsonl'
    log.write_text(''.join(json.dumps(event) + '\n' for event in (original, retry)))
    ledger = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(log, ledger) == 2
    [candidate] = entry_report(ledger, date(2026, 12, 1))['entry_candidates']
    assert candidate['quote_state'] == 'empty'


def test_report_normalizes_signal_window_once_per_candidate(tmp_path, monkeypatch):
    import pullback_entry_policy as policy

    event = {**row('417200', 11180), 'market_relative_pct': 0.2}
    log = tmp_path / 'events.jsonl'
    log.write_text(json.dumps(event) + '\n')
    ledger = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(log, ledger) == 1
    normalized = []
    original = policy._validated_bars

    def track(bars, now):
        normalized.append(now)
        return original(bars, now)

    monkeypatch.setattr(policy, '_validated_bars', track)
    [candidate] = entry_report(ledger, date(2026, 12, 1))['entry_candidates']
    assert candidate['opening'] == 'wait'
    assert candidate['pullback'] == candidate['breakout'] == 'unknown'
    assert len(normalized) == 2  # opening guard and shared signal inputs


def test_bad_candidate_rows_do_not_hide_other_observations(tmp_path):
    import sqlite3

    path = tmp_path / 'events.jsonl'
    path.write_text(json.dumps(row('417200', 11180)) + '\n')
    ledger = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(path, ledger) == 1
    with sqlite3.connect(ledger) as db:
        db.execute('''INSERT INTO events_v2
                      SELECT source, offset + 10000, digest, time, event, ?, schema_version
                      FROM events_v2''', (json.dumps({**row('010140', 10000), 'symbol': ['010140']}),))
    report = entry_report(ledger, date(2026, 12, 1))
    assert report['status'] == 'partial'
    assert report['discarded_candidates'] == 1
    assert [item['symbol'] for item in report['entry_candidates']] == ['417200']


def test_candidate_with_payload_time_in_another_session_is_discarded(tmp_path):
    import sqlite3

    path = tmp_path / 'events.jsonl'
    path.write_text(json.dumps(row('417200', 11180)) + '\n')
    ledger = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(path, ledger) == 1
    wrong_day = {**row('010140', 15800), 'time': '2026-11-30T09:03:05+09:00'}
    with sqlite3.connect(ledger) as db:
        db.execute('''INSERT INTO events_v2
                      SELECT source, offset + 10000, digest, time, event, ?, schema_version
                      FROM events_v2''', (json.dumps(wrong_day),))
    report = entry_report(ledger, date(2026, 12, 1))
    assert report['status'] == 'partial'
    assert report['discarded_candidates'] == 1
    assert [item['symbol'] for item in report['entry_candidates']] == ['417200']


def test_valid_utc_payload_reports_candidate_time_in_kst(tmp_path):
    import sqlite3

    event = row('010140', 15800)
    path = tmp_path / 'events.jsonl'
    path.write_text(json.dumps(event) + '\n')
    ledger = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(path, ledger) == 1
    with sqlite3.connect(ledger) as db:
        payload, = db.execute('SELECT data FROM events_v2').fetchone()
        data = {**json.loads(payload), 'time': '2026-12-01T00:03:05+00:00'}
        db.execute('UPDATE events_v2 SET data=?', (json.dumps(data),))
    report = entry_report(ledger, date(2026, 12, 1))
    assert report['status'] == 'available'
    assert report['entry_candidates'][0]['time'] == at('09:03', '05')
