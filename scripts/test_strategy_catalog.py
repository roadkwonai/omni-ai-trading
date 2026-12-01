import sqlite3
from datetime import date

from strategy_catalog import CATALOG, find, url
from strategy_evidence import recent, round_evidence

DAY = date(2026, 12, 1)
STAMP = '2026-12-01T09:02:00+09:00'
DIGEST = 'a' * 64


def test_catalog_filters_aliases_and_validates_ids():
    assert find('산일전기')[0].id == 'fade-study'
    assert find('30000000') == ()
    assert {item.scope for item in CATALOG.values()} == {'공유 모의', '실계좌 미러', '공통 자료', '관찰', '재현'}
    assert 'flow=fade-study' in url('fade-study')


def test_cycle_evidence_uses_only_exact_symbol_day_order_and_digest(tmp_path):
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2 (event,time,data)')
        db.execute('CREATE INDEX events_v2_event_time ON events_v2(event,time)')
        db.executemany('INSERT INTO events_v2 VALUES (?,?,?)', [
            ('jev_holding_decision', STAMP, '{"symbol":"062040","cycle_id":"same"}'),
            ('jev_holding_decision', STAMP, '{"symbol":"005930","cycle_id":"same"}'),
            ('jev_holding_decision', STAMP, 'invalid'),
            ('jev_holding_decision', '2026-11-30T09:02:00+09:00', '{"symbol":"062040","cycle_id":"same"}'),
        ])
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript("""
            CREATE TABLE decision_order_links(order_id TEXT PRIMARY KEY,cycle_id TEXT);
            CREATE TABLE intents(id TEXT PRIMARY KEY, day, symbol, side, qty, price, status);
            CREATE TABLE fills(order_id TEXT PRIMARY KEY, symbol, side, quantity, price, time TEXT);
            CREATE TABLE cancels(order_id TEXT PRIMARY KEY, intent_id TEXT, created REAL);
            INSERT INTO cancels VALUES ('a','cancel-a',0);
        """)
        for oid, symbol, day, cid in [('a', '062040', '20261201', 'same'), ('b', '005930', '20261201', 'same'),
                                      ('c', '062040', '20261130', 'same'), ('d', '062040', '20261201', 'other')]:
            db.execute('INSERT INTO decision_order_links VALUES (?,?)', (oid, cid))
            db.execute("INSERT INTO intents VALUES (?,?,?,'BUY',5,100,'terminal')", (oid, day, symbol))
            db.execute("INSERT INTO fills VALUES (?,?,'BUY',2,100,?)", (oid, symbol, STAMP))
    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE model_inputs(digest TEXT PRIMARY KEY,time,engine,question,inputs)')
        db.execute('''INSERT INTO model_inputs VALUES (?,?,'jev','holding','{"state":{"position":{"symbol":"062040"}}}')''', (DIGEST, STAMP))
    status, rows = recent(tmp_path, DAY, ('jev_holding_decision',))
    assert status == '기록 확인'
    chosen = next(row for row in rows if row['symbol'] == '062040')
    result = round_evidence(tmp_path, DAY, dict(chosen, input_digest=DIGEST))
    assert result['input']['time'] == STAMP
    assert [(row['qty'], row['filled_qty'], row['cancel_requested']) for row in result['orders']] == [(5, 2, True)]
    assert round_evidence(tmp_path, DAY, dict(chosen, symbol='005930', input_digest=DIGEST))['input'] is None
    assert round_evidence(tmp_path, DAY, dict(chosen, event='jev_shadow', input_digest=DIGEST))['input'] is None
    assert round_evidence(tmp_path, DAY, dict(chosen, model_response_time='2026-12-01T09:03:00+09:00',
                                               input_digest=DIGEST))['input'] is None
    assert round_evidence(tmp_path / 'different-account', DAY, chosen)['orders'] == []
    assert round_evidence(tmp_path, DAY, dict(chosen, time='2026-11-30T09:02:00+09:00'))['orders'] == []


def test_missing_and_unreadable_ledgers_are_distinct(tmp_path):
    assert recent(tmp_path, DAY, ('jev_holding_decision',))[0] == '원장 없음'
    (tmp_path / 'trading-ledger.sqlite3').write_bytes(b'corrupt')
    assert recent(tmp_path, DAY, ('jev_holding_decision',))[0] == '원장 읽기 실패'


def test_watchlist_refresh_description_uses_opening_and_regular_periods():
    from strategy_catalog import watchlist_schedule
    from watchlist import OPENING_REFRESH, REFRESH, SIZE

    label = watchlist_schedule()
    assert '장전' in label
    assert f'{OPENING_REFRESH.total_seconds() / 60:g}분' in label
    assert f'{REFRESH.total_seconds() / 60:g}분' in label
    assert f'{SIZE}종목' in label


def test_recent_cache_tracks_wal_and_root_without_repeating_sql(tmp_path, monkeypatch):
    import strategy_evidence as evidence

    path = tmp_path / 'trading-ledger.sqlite3'
    scopes = []
    connect = evidence.ro_connect

    def trace(path, **kwargs):
        scopes.append(path)
        return connect(path, **kwargs)

    monkeypatch.setattr(evidence, 'ro_connect', trace)
    with sqlite3.connect(path) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('CREATE TABLE events_v2 (event,time,data)')
        writer.execute('CREATE INDEX events_v2_event_time ON events_v2(event,time)')
        assert recent(tmp_path, DAY, ('watchlist_strength',))[1] == []
        assert recent(tmp_path, DAY, ('watchlist_strength',))[1] == []
        assert recent(tmp_path / 'other-account', DAY, ('watchlist_strength',))[0] == '원장 없음'
        assert scopes == [path]
        writer.execute('INSERT INTO events_v2 VALUES (?,?,?)', ('watchlist_strength', STAMP, '{}'))
        writer.commit()
        assert len(recent(tmp_path, DAY, ('watchlist_strength',))[1]) == 1
        assert scopes == [path, path]


def test_live_fills_are_scoped_to_account_and_day(tmp_path):
    from strategy_evidence import live_fills

    with sqlite3.connect(tmp_path / 'live-fills.sqlite3') as db:
        db.execute('CREATE TABLE fills(account,day,order_no,time,symbol,side,quantity,price, PRIMARY KEY(account,day,order_no))')
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?,?,?)', [
            ('a', '20261201', 1, STAMP, '062040', 'SELL', 1, 100),
            ('b', '20261201', 1, STAMP, '062040', 'SELL', 2, 100),
            ('a', '20261130', 1, '2026-11-30T09:02:00+09:00', '062040', 'SELL', 3, 100),
        ])
    assert [r['quantity'] for r in live_fills(tmp_path, 'b', DAY)[1]] == [2]
    assert [r['quantity'] for r in live_fills(tmp_path, 'a', DAY)[1]] == [1]


def test_watchlist_history_can_select_only_premarket_and_ignores_other_days(tmp_path):
    from strategy_evidence import watchlist_snapshots

    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE snapshots(kind,time,payload)')
        db.execute('CREATE INDEX snapshots_kind_time ON snapshots(kind,time)')
        db.executemany('INSERT INTO snapshots VALUES (?,?,?)', [
            ('watchlist', STAMP, '{"selected":["062040"]}'),
            ('watchlist', '2026-12-01T08:51:00+09:00', '{"preopen":true,"selected":["000660"]}'),
            ('watchlist', '2026-12-01T08:50:59+09:00', '{"selected":["005930"]}'),
            ('watchlist', '2026-12-01T08:50:58+09:00', '{"preopen":false,"selected":["069500"]}'),
            ('watchlist', '2026-11-30T08:51:00+09:00', '{"preopen":true,"selected":["005930"]}'),
            ('movers', STAMP, '{"selected":["005930"]}'),
        ])
    assert [r['선정 종목'] for r in watchlist_snapshots(tmp_path, DAY)[1]] == ['062040', '000660', '005930', '069500']
    preopen = watchlist_snapshots(tmp_path, DAY, preopen_only=True)[1]
    assert [(r['선정 종목'], r['구간']) for r in preopen] == [('000660', '장전'), ('005930', '장전 추정 · 구버전')]


def test_detail_cache_reuses_each_database_and_refreshes_only_changed_ledger(tmp_path, monkeypatch):
    import strategy_evidence as evidence

    queries = []
    connect = evidence.ro_connect

    def trace(path, **kwargs):
        queries.append(path.name)
        return connect(path, **kwargs)

    monkeypatch.setattr(evidence, 'ro_connect', trace)
    model = tmp_path / 'market-research.sqlite3'
    orders = tmp_path / 'orders.sqlite3'
    with sqlite3.connect(model) as db:
        db.execute('CREATE TABLE model_inputs(digest TEXT PRIMARY KEY,time,engine,question,inputs)')
        db.execute("INSERT INTO model_inputs VALUES (?,?,'jev','holding',?)",
                   (DIGEST, STAMP, '{"state":{"position":{"symbol":"062040"}}}'))
    with sqlite3.connect(orders) as db:
        db.executescript("""
            CREATE TABLE decision_order_links(order_id TEXT PRIMARY KEY,cycle_id TEXT);
            CREATE TABLE intents(id TEXT PRIMARY KEY, day, symbol, side, qty, price, status);
            CREATE TABLE fills(order_id TEXT PRIMARY KEY, symbol, side, quantity, price, time TEXT);
            CREATE TABLE cancels(order_id TEXT PRIMARY KEY);
            INSERT INTO decision_order_links VALUES ('a','cycle');
            INSERT INTO intents VALUES ('a','20261201','062040','SELL',5,100,'acknowledged');
        """)
    row = dict(time=STAMP, event='jev_holding_decision', symbol='062040', cycle_id='cycle', input_digest=DIGEST)
    first = round_evidence(tmp_path, DAY, row)
    first['orders'][0]['status'] = 'modified by caller'
    assert round_evidence(tmp_path, DAY, row)['orders'][0]['status'] == 'acknowledged'
    assert queries == [model.name, orders.name]

    with sqlite3.connect(orders) as db:
        db.execute("UPDATE intents SET status='terminal'")
        db.execute("INSERT INTO fills VALUES ('a','062040','SELL',5,100,?)", (STAMP,))
    assert round_evidence(tmp_path, DAY, row)['orders'][0]['filled_qty'] == 5
    assert queries == [model.name, orders.name, orders.name]


def test_recent_ignores_malformed_identity_fields(tmp_path):
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(event,time,data)')
        db.execute('INSERT INTO events_v2 VALUES (?,?,?)',
                   ('watchlist_strength', STAMP, '{"symbol":["062040"],"cycle_id":12}'))
    _, rows = recent(tmp_path, DAY, ('watchlist_strength',))
    assert rows[0].get('symbol') is None
    assert rows[0].get('cycle_id') is None


def test_locked_detail_is_retried_without_a_poisoned_cache(tmp_path):
    from strategy_evidence import round_evidence

    path = tmp_path / 'orders.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE decision_order_links(order_id TEXT PRIMARY KEY,cycle_id TEXT);
            CREATE TABLE intents(id TEXT PRIMARY KEY, day, symbol, side, qty, price, status);
            CREATE TABLE fills(order_id TEXT PRIMARY KEY, symbol, side, quantity, price, time TEXT);
            INSERT INTO decision_order_links VALUES ('first','round');
            INSERT INTO intents VALUES ('first','20261201','062040','SELL',2,100,'acknowledged');
        """)
        row = dict(time=STAMP, symbol='062040', cycle_id='round')
        db.execute('BEGIN EXCLUSIVE')
        assert round_evidence(tmp_path, DAY, row)['order_status'] == '주문 원장 확인 실패'
        db.rollback()
        assert round_evidence(tmp_path, DAY, row)['orders'][0]['order_id'] == 'first'
