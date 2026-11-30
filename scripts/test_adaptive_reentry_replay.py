import json
import sqlite3

from adaptive_reentry_replay import replay


def test_replay_links_verified_stop_to_later_candidate_without_future_evidence(tmp_path):
    day = '2026-11-30'
    order_path = tmp_path / 'orders.sqlite3'
    ledger_path = tmp_path / 'trading-ledger.sqlite3'
    with sqlite3.connect(order_path) as db:
        db.executescript("""
            CREATE TABLE fills (order_id TEXT, symbol TEXT, side TEXT, quantity INTEGER, price REAL, time TEXT);
            CREATE TABLE sell_order_triggers (order_id TEXT, trigger TEXT);
            CREATE TABLE decision_order_links (order_id TEXT, cycle_id TEXT);
            CREATE TABLE intents (id TEXT, status TEXT);
            CREATE TRIGGER add_terminal AFTER INSERT ON fills BEGIN INSERT OR IGNORE INTO intents VALUES (new.order_id, 'terminal'); END;
        """)
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?)', [
            ('buy', '005930', 'BUY', 10, 100, f'{day}T09:01:00+09:00'),
            ('sell', '005930', 'SELL', 10, 99, f'{day}T09:06:00+09:00')])
        db.execute("INSERT INTO sell_order_triggers VALUES ('sell','risk')")
        db.execute("INSERT INTO decision_order_links VALUES ('sell','stop-cycle')")
    with sqlite3.connect(ledger_path) as db:
        db.execute('CREATE TABLE events_v2 (time TEXT,event TEXT,data TEXT)')
        rows = [
            ('09:05:59', 'v2_risk_exit', {'cycle_id':'stop-cycle','symbol':'005930','reason':'stop_loss'}),
            ('09:07:00', 'strength_priority_review', {'symbol':'005930','cycle_id':'before','price':98,'why':'eligible','bar_end':f'{day}T09:06:00+09:00'}),
            ('09:12:00', 'strength_priority_review', {'symbol':'005930','cycle_id':'after','price':98,'why':'eligible','bar_end':f'{day}T09:11:00+09:00'}),
            ('09:13:00', 'entry_market_check', {'symbol':'005930','cycle_id':'after','source':'watchlist_strength',
                                                 'market_index':'코스피','market_tone_v1':{'as_of':f'{day}T09:12:00+09:00',
                                                 'markets':{'코스피':{'status':'observed','regime':'하락장','tone':'약세'}}}}),
        ]
        db.executemany('INSERT INTO events_v2 VALUES (?,?,?)', [
            (f'{day}T{stamp}+09:00', event, json.dumps(data, ensure_ascii=False))
            for stamp,event,data in rows])
    result = replay(tmp_path, day)
    assert result['scope']['orders_placed'] is False
    assert len(result['results']) == 2
    assert result['results'][0]['elapsed_seconds'] == 60
    assert result['results'][1]['market'] == 'unknown'
    assert result['results'][1]['evidence']['sector_support'] is None
    assert result['results'][1]['policies']['adaptive']['status'] != 'allowed'


def test_replay_excludes_partial_and_unverified_exits(tmp_path):
    day = '2026-11-30'
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript("""
            CREATE TABLE fills (order_id TEXT, symbol TEXT, side TEXT, quantity INTEGER, price REAL, time TEXT);
            CREATE TABLE sell_order_triggers (order_id TEXT, trigger TEXT);
            CREATE TABLE decision_order_links (order_id TEXT, cycle_id TEXT);
            CREATE TABLE intents (id TEXT, status TEXT);
            CREATE TRIGGER add_terminal AFTER INSERT ON fills BEGIN INSERT OR IGNORE INTO intents VALUES (new.order_id, 'terminal'); END;
        """)
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?)', [
            ('buy', '005930', 'BUY', 10, 100, f'{day}T09:01:00+09:00'),
            ('sell', '005930', 'SELL', 5, 99, f'{day}T09:06:00+09:00')])
        db.execute("INSERT INTO sell_order_triggers VALUES ('sell','risk')")
        db.execute("INSERT INTO decision_order_links VALUES ('sell','stop')")
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2 (time TEXT,event TEXT,data TEXT)')
        db.executemany('INSERT INTO events_v2 VALUES (?,?,?)', [
            (f'{day}T09:06:00+09:00','v2_risk_exit',json.dumps({'cycle_id':'stop','symbol':'005930','reason':'stop_loss'})),
            (f'{day}T09:12:00+09:00','strength_priority_review',json.dumps({'cycle_id':'a','symbol':'005930','price':98,'why':'eligible','bar_end':f'{day}T09:11:00+09:00'}))])
    assert replay(tmp_path, day)['results'] == []


def test_recorded_bar_end_must_be_fresh_and_known_block_remains_blocked(tmp_path):
    day = '2026-11-30'
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript("""
            CREATE TABLE fills (order_id TEXT, symbol TEXT, side TEXT, quantity INTEGER, price REAL, time TEXT);
            CREATE TABLE sell_order_triggers (order_id TEXT, trigger TEXT);
            CREATE TABLE decision_order_links (order_id TEXT, cycle_id TEXT);
            CREATE TABLE intents (id TEXT, status TEXT);
            CREATE TRIGGER add_terminal AFTER INSERT ON fills BEGIN INSERT OR IGNORE INTO intents VALUES (new.order_id, 'terminal'); END;
        """)
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?)', [
            ('buy','005930','BUY',10,100,f'{day}T09:01:00+09:00'),
            ('sell','005930','SELL',10,99,f'{day}T09:06:00+09:00')])
        db.execute("INSERT INTO sell_order_triggers VALUES ('sell','risk')")
        db.execute("INSERT INTO decision_order_links VALUES ('sell','stop')")
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2 (time TEXT,event TEXT,data TEXT)')
        db.execute('INSERT INTO events_v2 VALUES (?,?,?)', (
            f'{day}T09:05:59+09:00','v2_risk_exit',json.dumps({'symbol':'005930','cycle_id':'stop','reason':'stop_loss'})))
        for minute,end,why in [('12','09:11:45','trend_not_rising'),('13','09:09:59','eligible')]:
            db.execute('INSERT INTO events_v2 VALUES (?,?,?)', (
                f'{day}T09:{minute}:00+09:00','strength_priority_review',
                json.dumps({'symbol':'005930','cycle_id':minute,'price':100,'why':why,'bar_end':f'{day}T{end}+09:00'})))
    result = replay(tmp_path, day)
    assert len(result['results']) == 1
    assert all(value['status'] == 'blocked' for value in result['results'][0]['policies'].values())
    assert result['results'][0]['existing_gate'] is False


def test_no_stop_candidates_skips_orders_history(monkeypatch, tmp_path):
    import adaptive_reentry_replay as replay_module

    monkeypatch.setattr(replay_module, '_recorded_events', lambda *args: [])
    monkeypatch.setattr(replay_module, '_fills', lambda *args: (_ for _ in ()).throw(AssertionError('unexpected fill scan')))
    assert replay_module.replay(tmp_path, '2026-11-30')['results'] == []


def test_trailing_stop_replay_uses_past_market_bars_and_never_assumes_order_gate(tmp_path):
    day = '2026-11-30'
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript('''
            CREATE TABLE fills (order_id TEXT, symbol TEXT, side TEXT, quantity INTEGER, price REAL, time TEXT);
            CREATE TABLE sell_order_triggers (order_id TEXT, trigger TEXT);
            CREATE TABLE decision_order_links (order_id TEXT, cycle_id TEXT);
            CREATE TABLE intents (id TEXT, status TEXT);
        ''')
        db.executemany('INSERT INTO intents VALUES (?,?)', [('b', 'terminal'), ('s', 'terminal')])
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?)', [
            ('b', '437730', 'BUY', 10, 70000, f'{day}T09:01:00+09:00'),
            ('s', '437730', 'SELL', 10, 71700, f'{day}T09:49:54+09:00')])
        db.execute("INSERT INTO sell_order_triggers VALUES ('s','risk')")
        db.execute("INSERT INTO decision_order_links VALUES ('s','stop')")
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2 (time TEXT,event TEXT,data TEXT)')
        rows = [
            ('09:49:53', 'v2_risk_exit', {'cycle_id':'stop','symbol':'437730','reason':'trailing_stop'}),
            ('11:46:42', 'strength_priority_review', {'cycle_id':'one','symbol':'437730','price':71700,'why':'eligible','bar_end':f'{day}T11:45:00+09:00'}),
            ('11:49:10', 'strength_priority_review', {'cycle_id':'two','symbol':'437730','price':72100,'why':'eligible','bar_end':f'{day}T11:48:00+09:00'}),
            ('11:49:12', 'entry_market_check', {'cycle_id':'two','symbol':'437730','source':'watchlist_strength','market_index':'코스닥','market_tone_v1':{'as_of':f'{day}T11:48:00+09:00','markets':{'코스닥':{'status':'observed','intraday_as_of':f'{day}T11:49:00+09:00'}}}}),
            ('11:49:13', 'careful_reentry_review', {'cycle_id':'two','symbol':'437730','choice':'WAIT','confidence':.9,'permitted':False}),
            ('11:49:14', 'v2_entry_gate', {'cycle_id':'two','strength_reasons':{'437730':'careful_reentry_jev_wait'}}),
        ]
        db.executemany('INSERT INTO events_v2 VALUES (?,?,?)', [(f'{day}T{stamp}+09:00', kind, json.dumps(data)) for stamp, kind, data in rows])
    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE snapshots (id INTEGER PRIMARY KEY, kind TEXT, time TEXT, payload TEXT)')
        movers = {'time':f'{day}T11:40:00+09:00','rows':{'437730':{'index':'KOSDAQ'}}}
        early = {'time':f'{day}T11:42:55+09:00', 'index_intraday':{'markets':{'KOSDAQ':{'as_of':'11:44','last_30':[['11:40',731.41],['11:41',731.93],['11:42',731.82],['11:43',731.50],['11:44',731.44]]}}}}
        later = {'time':f'{day}T11:48:02+09:00', 'index_intraday':{'markets':{'KOSDAQ':{'as_of':'11:49','last_30':[['11:45',732.20],['11:46',732.97],['11:47',733.06],['11:48',732.94],['11:49',732.88]]}}}}
        for kind, row in [('movers', movers), ('market_context', early), ('market_context', later)]:
            db.execute('INSERT INTO snapshots(kind,time,payload) VALUES (?,?,?)',(kind,row['time'],json.dumps(row)))
    result = replay(tmp_path, day)['results']
    assert len(result) == 2
    assert result[0]['exit_reason'] == 'trailing_stop'
    assert result[0]['market'] == 'unknown'
    assert result[0]['price_source'] == 'recorded_bar_close'
    assert result[0]['policies']['adaptive']['status'] != 'allowed'
    assert result[1]['market'] == 'recovered'
    assert result[1]['existing_gate'] is False
    assert result[1]['review']['choice'] == 'WAIT'
    assert result[1]['policies']['adaptive']['status'] != 'allowed'
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute("UPDATE intents SET status='acknowledged' WHERE id='s'")
    assert replay(tmp_path, day)['results'] == []
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute("UPDATE intents SET status='terminal' WHERE id='s'")
        db.execute("UPDATE fills SET quantity=9 WHERE order_id='s'")
    assert replay(tmp_path, day)['results'] == []


def test_late_review_and_unrelated_market_snapshot_do_not_confirm_gate(tmp_path):
    day = '2026-11-30'
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript('''
            CREATE TABLE fills(order_id TEXT,symbol TEXT,side TEXT,quantity INTEGER,price REAL,time TEXT);
            CREATE TABLE intents(id TEXT,status TEXT);
            CREATE TABLE sell_order_triggers(order_id TEXT,trigger TEXT);
            CREATE TABLE decision_order_links(order_id TEXT,cycle_id TEXT);
        ''')
        db.executemany('INSERT INTO intents VALUES (?,?)', [('b','terminal'),('s','terminal')])
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?)', [
            ('b','437730','BUY',1,100,f'{day}T09:00:00+09:00'),
            ('s','437730','SELL',1,99,f'{day}T09:10:00+09:00')])
        db.execute("INSERT INTO sell_order_triggers VALUES ('s','risk')")
        db.execute("INSERT INTO decision_order_links VALUES ('s','stop')")
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        for stamp, kind, data in [
            ('09:09:59','v2_risk_exit',{'cycle_id':'stop','symbol':'437730','reason':'trailing_stop'}),
            ('09:20:00','strength_priority_review',{'cycle_id':'a','symbol':'437730','price':98,'why':'eligible','bar_end':f'{day}T09:19:00+09:00'}),
            ('09:23:00','careful_reentry_review',{'cycle_id':'a','symbol':'437730','choice':'BUY','confidence':.9,'permitted':True}),
        ]:
            db.execute('INSERT INTO events_v2 VALUES (?,?,?)',(f'{day}T{stamp}+09:00',kind,json.dumps(data)))
    result = replay(tmp_path, day)['results'][0]
    assert result['review'] is None
    assert result['market'] == 'unknown'
    assert result['existing_gate'] is None
    assert result['policies']['adaptive']['status'] != 'allowed'
