import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

KST = ZoneInfo('Asia/Seoul')
NOW = datetime(2026, 12, 1, 11, 2, 10, tzinfo=KST)


def test_unreadable_throttle_state_does_not_allow_a_second_attempt(tmp_path):
    from fade_post_observer import capture

    setup(tmp_path)
    (tmp_path / 'fade-post-observer-state.json').write_text('{truncated')

    class Reader:
        def call_tool(self, *args):
            raise AssertionError('damaged throttle state must not open a call')

    assert capture(tmp_path, Reader(), NOW)['status'] == 'unavailable'


def setup(root):
    decision = {'symbol': '062040', 'cycle_id': 'a' * 32, 'position_opened': '2026-12-01T10:05:12+09:00',
                'exit_reason': 'fade_exit', 'hard_exit': False, 'position_qty': 3, 'fade_support': {'status': 'confirmed'},
                'time': '2026-12-01T11:00:07+09:00'}
    with sqlite3.connect(root / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(time TEXT,event TEXT,data TEXT)')
        for event in ('v2_risk_exit', 'pullback_split_observation'):
            data = {**decision, 'reason': 'fade_exit'}
            db.execute('INSERT INTO events_v2 VALUES(?,?,?)', ('2026-12-01T11:00:07+09:00', event, json.dumps(data)))
    with sqlite3.connect(root / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE fills(order_id TEXT,symbol TEXT,side TEXT,quantity INTEGER,price REAL,time TEXT)')
        db.execute('CREATE TABLE decision_order_links(order_id TEXT,cycle_id TEXT)')
        db.execute('INSERT INTO fills VALUES(?,?,?,?,?,?)', ('o', '062040', 'SELL', 3, 125500, '2026-12-01T11:01:00+09:00'))
        db.execute('INSERT INTO decision_order_links VALUES(?,?)', ('o', 'a' * 32))


def test_sample_is_rate_limited_and_bound_to_fade(tmp_path, monkeypatch):
    from fade_post_observer import capture
    setup(tmp_path)
    class Reader:
        calls = 0
        def call_tool(self, name, args):
            self.calls += 1
            return {'status': 'ok', 'data': {'rsp_cd': '00000', 'Output_0': {'iem_cd': '062040',
                'market_status': '1', 'hoga_bsop_hour': '11:02:09', 'bidp': 126000, 'bidp1': 126000,
                'bidp_rsqn1': 10, 'askp': 126100}}}
    reader = Reader()
    assert capture(tmp_path, reader, NOW, clock=lambda: NOW)['status'] == 'observed'
    assert capture(tmp_path, reader, NOW + timedelta(seconds=1))['status'] == 'throttled'
    assert reader.calls == 1
    row = json.loads((tmp_path / 'fade-post-quotes.jsonl').read_text())
    assert row['fade_cycle_id'] == 'a' * 32 and row['bid_qty'] == 10
    assert 'hard_exit' not in row


def test_failed_lookup_is_also_rate_limited(tmp_path, monkeypatch):
    from fade_post_observer import capture
    setup(tmp_path)
    class Reader:
        calls = 0
        def call_tool(self, *args):
            self.calls += 1
            return {'status': 'error'}
    reader = Reader()
    assert capture(tmp_path, reader, NOW)['status'] == 'unavailable'
    assert capture(tmp_path, reader, NOW)['status'] == 'throttled'
    assert reader.calls == 1


def test_partial_fill_or_missing_risk_does_not_sample(tmp_path):
    from fade_post_observer import capture
    setup(tmp_path)
    class Reader:
        def call_tool(self, *args):
            raise AssertionError('unexpected request')
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute('UPDATE fills SET quantity=2')
    assert capture(tmp_path, Reader(), NOW)['status'] == 'no_candidate'
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute('UPDATE fills SET quantity=3')
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute("DELETE FROM events_v2 WHERE event='v2_risk_exit'")
    assert capture(tmp_path, Reader(), NOW)['status'] == 'no_candidate'


def test_received_time_after_request_and_older_minute_cannot_reset_throttle(tmp_path):
    from fade_post_observer import capture
    setup(tmp_path)
    class Reader:
        def call_tool(self, *args):
            return {'status': 'ok', 'data': {'rsp_cd': '00000', 'Output_0': {'iem_cd': '062040', 'market_status': '1',
                    'hoga_bsop_hour': '11:02:12', 'bidp': 126000, 'bidp1': 126000,
                    'bidp_rsqn1': 10, 'askp': 126100}}}
    assert capture(tmp_path, Reader(), NOW, clock=lambda: NOW + timedelta(seconds=3))['status'] == 'observed'
    assert capture(tmp_path, Reader(), NOW - timedelta(minutes=1))['status'] == 'throttled'


def test_throttle_crosses_wall_minute_and_bad_rows_are_ignored(tmp_path):
    from fade_post_observer import capture
    setup(tmp_path)
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('INSERT INTO events_v2 VALUES(?,?,?)', ('2026-12-01T11:01:00+09:00', 'v2_risk_exit', '{'))
    class Reader:
        calls = 0
        def call_tool(self, *args):
            self.calls += 1
            return {'status': 'error'}
    reader = Reader()
    assert capture(tmp_path, reader, NOW)['status'] == 'unavailable'
    assert capture(tmp_path, reader, NOW + timedelta(seconds=51))['status'] == 'throttled'
    assert reader.calls == 1


def test_post_fade_observer_does_not_save_a_quote_from_before_the_full_fill(tmp_path):
    from fade_post_observer import capture

    setup(tmp_path)
    now = NOW.replace(minute=1, second=5)

    class Reader:
        def call_tool(self, *args):
            return {'status': 'ok', 'data': {'rsp_cd': '00000', 'Output_0': {'iem_cd': '062040', 'market_status': '1',
                    'hoga_bsop_hour': '11:00:59', 'bidp': 126000, 'bidp1': 126000,
                    'bidp_rsqn1': 10, 'askp': 126100}}}

    assert capture(tmp_path, Reader(), now, clock=lambda: now)['status'] == 'unavailable'
    assert not (tmp_path / 'fade-post-quotes.jsonl').exists()


def test_post_fade_observer_skips_a_one_share_position(tmp_path):
    from fade_post_observer import capture

    setup(tmp_path)
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute('UPDATE fills SET quantity=1')
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute("UPDATE events_v2 SET data=json_set(data,'$.position_qty',1)")

    class Reader:
        def call_tool(self, *args):
            raise AssertionError('a one-share position cannot be split')

    assert capture(tmp_path, Reader(), NOW)['status'] == 'no_candidate'


def test_overlapping_capture_does_not_send_a_second_read(tmp_path):
    from fade_post_observer import capture

    setup(tmp_path)

    class Reader:
        calls = 0

        def call_tool(self, *args):
            self.calls += 1
            assert capture(tmp_path, self, NOW)['status'] == 'throttled'
            return {'status': 'error'}

    reader = Reader()
    assert capture(tmp_path, reader, NOW)['status'] == 'unavailable'
    assert reader.calls == 1
