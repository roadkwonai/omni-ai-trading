import hashlib
import json
import sqlite3

from click.testing import CliRunner

from cli_anything.omni_trading.omni_trading_cli import cli

DAY = '2026-11-27'
CYCLE = 'a' * 32
DIGEST = 'b' * 64


def _databases(home):
    root = home / 'shared-etf-paper'
    with sqlite3.connect(root / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(source TEXT, offset INTEGER, digest TEXT, time TEXT, event TEXT, data TEXT)')
        events = [
            {'event': 'jev_shadow', 'cycle_id': CYCLE, 'jev_input_digest': DIGEST},
            {'event': 'entry_market_check', 'cycle_id': CYCLE, 'symbol': '005930', 'reason': 'market_weak'},
            {'event': 'v2_entry_gate', 'cycle_id': CYCLE, 'choice': '005930', 'permitted': False},
            {'event': 'submitted', 'cycle_id': 'c' * 32, 'symbol': '005930'},
        ]
        for index, event in enumerate(events):
            event['time'] = f'{DAY}T10:00:0{index}+09:00'
            raw = json.dumps(event)
            digest = hashlib.sha256(raw.encode()).hexdigest()
            db.execute('INSERT INTO events_v2 VALUES (?,?,?,?,?,?)', ('source', index, digest, event['time'], event['event'], raw))
            if index == 0:
                db.execute('INSERT INTO events_v2 VALUES (?,?,?,?,?,?)', ('copy', index, digest, event['time'], event['event'], raw))
    with sqlite3.connect(root / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE model_inputs(digest TEXT, time TEXT, engine TEXT, question TEXT, inputs TEXT, response TEXT)')
        inputs = {'criteria': {'005930': '삼성전자'}, 'state': {'recent_news_headlines': ['기사'],
                  'market_tone_v1': {'KOSPI': 'weak'}}}
        db.execute('INSERT INTO model_inputs VALUES (?,?,?,?,?,?)',
                   (DIGEST, f'{DAY}T10:00:00+09:00', 'jev', 'candidate', json.dumps(inputs), json.dumps({'choice': 'WAIT'})))
    with sqlite3.connect(root / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE intents(id TEXT, symbol TEXT, side TEXT, qty INTEGER, status TEXT)')
        db.execute('CREATE TABLE decision_order_links(order_id TEXT, cycle_id TEXT)')
        db.execute('CREATE TABLE fills(order_id TEXT, quantity INTEGER, price REAL, time TEXT)')
        db.execute("INSERT INTO intents VALUES ('i', '005930', 'BUY', 3, 'terminal')")
        db.execute('INSERT INTO decision_order_links VALUES (?,?)', ('i', CYCLE))
        db.execute('INSERT INTO fills VALUES (?,?,?,?)', ('i', 2, 70000, f'{DAY}T10:01:00+09:00'))


def test_jev_symbol_and_cycle_join_actual_evidence_without_other_cycle(home):
    _databases(home)
    result = CliRunner().invoke(cli, ['--json', 'jev', 'explain', '--day', DAY, '--symbol', '005930', '--cycle', CYCLE])
    assert result.exit_code == 0, result.output
    body = json.loads(result.output)
    decision = body['data']['decisions'][0]
    assert decision['input']['state']['recent_news_headlines'] == ['기사']
    assert decision['input']['state']['market_tone_v1']['KOSPI'] == 'weak'
    cycle = decision['cycles'][0]
    assert len(cycle['events']) == 3
    assert cycle['events'][-1]['permitted'] is False
    assert cycle['paper_orders'][0]['filled_quantity'] == 2
    assert '실계좌 체결' in ' '.join(body['warnings'])


def test_missing_order_db_is_explicit_and_does_not_claim_no_orders(home):
    _databases(home)
    (home / 'shared-etf-paper/orders.sqlite3').unlink()
    result = CliRunner().invoke(cli, ['--json', 'jev', 'explain', '--day', DAY, '--symbol', '005930'])
    assert result.exit_code == 0, result.output
    body = json.loads(result.output)
    assert '모의 주문 원장이 없습니다.' in body['warnings']
    assert 'paper_orders' not in body['data']['decisions'][0]['cycles'][0]


def test_api_failure_filters_and_counts_full_results(home):
    with sqlite3.connect(home / 'api-calls.sqlite3') as db:
        db.execute('CREATE TABLE failures(time TEXT, provider TEXT, endpoint TEXT, caller TEXT, kind TEXT, status INTEGER, detail TEXT)')
        for index, provider in enumerate(('nh', 'nh', 'kiwoom')):
            db.execute('INSERT INTO failures VALUES (?,?,?,?,?,?,?)',
                       (f'{DAY}T10:00:0{index}+09:00', provider, 'quote', 'runner', 'http', 429, 'rate_limit'))
    result = CliRunner().invoke(cli, ['--json', 'ops', 'api', '--day', DAY, '--provider', 'nh', '--status', '429', '--limit', '1'])
    assert result.exit_code == 0, result.output
    body = json.loads(result.output)['data']
    assert body['count'] == 2 and body['truncated'] is True
    assert len(body['failures']) == 1 and body['failures'][0]['provider'] == 'nh'


def test_jev_rejects_combined_legacy_and_cycle_options(home):
    result = CliRunner().invoke(cli, ['--json', 'jev', 'explain', '--at', '09:30', '--day', DAY])
    assert result.exit_code == 2


def test_symbol_explain_includes_cycle_wide_wait_and_news_failure(home):
    _databases(home)
    path = home / 'shared-etf-paper/trading-ledger.sqlite3'
    events = [
        {'event': 'v2_news_error', 'cycle_id': CYCLE, 'error_type': 'TimeoutError'},
        {'event': 'v2_entry_gate', 'cycle_id': CYCLE, 'choice': 'WAIT',
         'permitted': False, 'reason': 'stale_market_bars'},
        {'event': 'v2_execution_gate', 'cycle_id': CYCLE, 'symbol': '000660',
         'permitted': False, 'reason': 'learning_filter'},
        {'event': 'jev_holding_decision', 'cycle_id': CYCLE, 'symbol': '000660', 'input_digest': 'other'},
    ]
    with sqlite3.connect(path) as db:
        for index, event in enumerate(events, start=10):
            event['time'] = f'{DAY}T10:01:{index}+09:00'
            raw = json.dumps(event)
            db.execute('INSERT INTO events_v2 VALUES (?,?,?,?,?,?)',
                       ('source', index, hashlib.sha256(raw.encode()).hexdigest(), event['time'], event['event'], raw))
    result = CliRunner().invoke(cli, ['--json', 'jev', 'explain', '--day', DAY, '--symbol', '005930'])
    assert result.exit_code == 0, result.output
    events = json.loads(result.output)['data']['decisions'][0]['cycles'][0]['events']
    assert any(event.get('reason') == 'stale_market_bars' for event in events)
    assert any(event['event'] == 'v2_news_error' for event in events)
    assert not any(event.get('symbol') == '000660' for event in events)


def test_other_holding_judgment_is_not_matched_by_market_context(home):
    _databases(home)
    path = home / 'shared-etf-paper/market-research.sqlite3'
    inputs = {'state': {'position': {'symbol': '000660'},
                        'intraday_summary': {'005930': {'change': 1}}}}
    with sqlite3.connect(path) as db:
        db.execute('INSERT INTO model_inputs VALUES (?,?,?,?,?,?)',
                   ('other', f'{DAY}T10:02:00+09:00', 'jev', 'holding', json.dumps(inputs), json.dumps({'choice': 'HOLD'})))
    result = CliRunner().invoke(cli, ['--json', 'jev', 'explain', '--day', DAY, '--symbol', '005930'])
    assert result.exit_code == 0, result.output
    assert [decision['digest'] for decision in json.loads(result.output)['data']['decisions']] == [DIGEST]
