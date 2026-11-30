from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import nxt_quotes_ws as q

KST = ZoneInfo('Asia/Seoul')
NOW = datetime(2026, 11, 30, 8, 30, tzinfo=KST)


def message(code='005930', stamp='08:29:59', bid='70000', ask='70100'):
    return {'header': {'tr_cd': 'nb', 'tr_key': code}, 'body': {
        'code': code, 'hotime': stamp, 'bid': bid, 'offer': ask, 'bidrem': '3', 'offerrem': '4'}}


def test_quote_requires_matching_nxt_channel_fresh_session_and_valid_book():
    result = q.parse_quote(message(), {'005930'}, NOW)
    assert result['as_of'] == '2026-11-30T08:29:59+09:00'
    assert (result['bid'], result['ask'], result['bid_size'], result['ask_size']) == (70000, 70100, 3, 4)
    assert q.parse_quote(message(stamp='08:20:00'), {'005930'}, NOW) is None
    assert q.parse_quote(message(stamp='08:30:30'), {'005930'}, NOW) is None
    assert q.parse_quote(message(bid='70200'), {'005930'}, NOW) is None
    wrong = message()
    wrong['header']['tr_cd'] = 'mb'
    assert q.parse_quote(wrong, {'005930'}, NOW) is None
    assert q.parse_quote(message(), {'000660'}, NOW) is None


def test_market_closed_and_weekend_do_not_connect(monkeypatch):
    monkeypatch.setattr(q, '_connect', lambda: (_ for _ in ()).throw(AssertionError('unexpected connection')))
    assert q.collect(['005930'], NOW.replace(hour=9))['status'] == 'closed'
    assert q.collect(['005930'], NOW - timedelta(days=1))['status'] == 'closed'


def test_premarket_reuses_recent_snapshot_and_preserves_after_close(monkeypatch):
    import premarket
    old = {'source': 'NH NXT 실시간 호가', 'status': 'partial', 'observed_at': NOW.isoformat(),
           'data': [q.parse_quote(message(), {'005930'}, NOW)], 'requested': 1, 'symbols': ['005930']}
    monkeypatch.setattr(premarket, '_nxt_quotes', lambda *_: (_ for _ in ()).throw(AssertionError('unexpected request')))
    assert premarket._nxt_snapshot(NOW + timedelta(seconds=30), ['005930'], old) == old
    result = premarket._nxt_snapshot(NOW.replace(minute=51), ['005930'], old)
    assert result['data'] == old['data']
    assert '종료' in result['note']


def test_disconnected_connection_reports_error_without_leaking_credentials(monkeypatch):
    monkeypatch.setattr(q, '_connect', lambda: (_ for _ in ()).throw(RuntimeError('secret')))
    result = q.collect(['005930'], NOW)
    assert result['status'] == 'error'
    assert 'secret' not in str(result)
    assert result['data'] == []


def test_rejected_subscription_cannot_be_reported_as_success(monkeypatch):
    import json
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    class Socket:
        def send(self, value):
            pass
        def settimeout(self, value):
            pass
        def recv(self):
            if not hasattr(self, 'done'):
                self.done = True
                return json.dumps({'header': {'tr_cd': 'nb', 'tr_type': '1', 'rsp_cd': 'failed'}})
            return ''
        def close(self):
            pass
    monkeypatch.setattr(q, 'datetime', Clock)
    monkeypatch.setattr(q, '_connect', lambda: (Socket(), 'secret'))
    monkeypatch.setattr(q.time, 'sleep', lambda _: None)
    assert q.collect(['005930'], NOW)['status'] == 'error'


def test_nxt_push_is_recorded_with_exchange_and_receipt_times(monkeypatch):
    import json
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    class Socket:
        def __init__(self):
            self.messages = iter(map(json.dumps, [
                {'header': {'tr_cd': 'nb', 'rsp_cd': '00000'}},
                message(),
                message(stamp='08:29:50', bid='69900'),
                message(code='000660'),
            ]))
            self.sent = []
            self.closed = False
        def send(self, value):
            self.sent.append(json.loads(value))
        def settimeout(self, value):
            pass
        def recv(self):
            return next(self.messages, '')
        def close(self):
            self.closed = True
    sock = Socket()
    monkeypatch.setattr(q, 'datetime', Clock)
    monkeypatch.setattr(q, '_connect', lambda: (sock, 'secret'))
    monkeypatch.setattr(q.time, 'sleep', lambda _: None)
    result = q.collect(['005930', '000660'], NOW)
    assert result['status'] == 'ok'
    assert result['data'][0]['as_of'] == '2026-11-30T08:29:59+09:00'
    assert result['data'][0]['bid'] == 70000
    assert result['data'][0]['received_at'] == NOW.isoformat()
    assert sock.sent[0]['body'] == {'tr_cd': 'nb', 'tr_key': '005930'}
    assert sock.closed


def test_empty_book_or_ack_are_not_quotes():
    frame = message()
    frame['body']['bidrem'] = '0'
    assert q.parse_quote(frame, {'005930'}, NOW) is None
    frame = message()
    frame['header']['rsp_cd'] = '00000'
    assert q.parse_quote(frame, {'005930'}, NOW) is None


def test_watchlist_change_invalidates_quote_cache(monkeypatch):
    import premarket

    old = {'source': q.SOURCE, 'status': 'ok', 'observed_at': NOW.isoformat(),
           'data': [q.parse_quote(message(), {'005930'}, NOW)], 'symbols': ['005930']}
    fresh = {'data': [{'code': '000660'}]}
    monkeypatch.setattr(premarket, '_nxt_quotes', lambda now, codes: fresh if codes == ['000660'] else None)
    assert premarket._nxt_snapshot(NOW + timedelta(seconds=30), ['000660'], old) is fresh


def test_fractional_and_boolean_book_values_are_not_integer_quotes():
    for field, value in [('bid', True), ('offer', 70100.5), ('bidrem', True), ('offerrem', 4.5)]:
        frame = message()
        frame['body'][field] = value
        assert q.parse_quote(frame, {'005930'}, NOW) is None


def test_previous_failure_does_not_keep_premarket_open_after_boundary(monkeypatch):
    import premarket

    old = {'source': q.SOURCE, 'status': 'error', 'data': [], 'symbols': ['005930'],
           'observed_at': NOW.replace(minute=49).isoformat()}
    monkeypatch.setattr(q, '_connect', lambda: (_ for _ in ()).throw(AssertionError('unexpected connection')))
    assert premarket._nxt_snapshot(NOW.replace(minute=50), ['005930'], old)['status'] == 'closed'


def test_preopen_or_undated_observation_does_not_skip_opening_sample(monkeypatch):
    import premarket

    now = NOW.replace(minute=0)
    fresh = {'status': 'ok', 'data': [{'code': '005930'}]}
    monkeypatch.setattr(premarket, '_nxt_quotes', lambda *_: fresh)
    for at in ('2026-11-30T07:59:55+09:00', '2026-11-30T08:00:00'):
        old = {'source': q.SOURCE, 'observed_at': at, 'symbols': ['005930'], 'status': 'closed'}
        assert premarket._nxt_snapshot(now, ['005930'], old) is fresh


def test_failed_refresh_preserves_last_valid_quote_only_for_closed_session(monkeypatch):
    import premarket

    old = {'source': q.SOURCE, 'status': 'ok', 'observed_at': NOW.isoformat(),
           'data': [q.parse_quote(message(), {'005930'}, NOW)], 'symbols': ['005930']}
    failed_at = NOW.replace(minute=45)
    failure = {'source': q.SOURCE, 'status': 'error', 'data': [], 'observed_at': failed_at.isoformat(),
               'symbols': ['005930']}
    monkeypatch.setattr(premarket, '_nxt_quotes', lambda now, _: {**failure, 'observed_at': now.isoformat()})
    failed = premarket._nxt_snapshot(failed_at, ['005930'], old)
    assert failed['status'] == 'error' and failed['data'] == []
    failed_again = premarket._nxt_snapshot(NOW.replace(minute=48), ['005930'], failed)
    assert failed_again['last_valid'] == old
    closed = premarket._nxt_snapshot(NOW.replace(minute=50), ['005930'], failed_again)
    assert closed['status'] == 'closed' and closed['data'] == old['data']
    assert closed['observed_at'] == old['observed_at']
    next_day = premarket._nxt_snapshot(NOW + timedelta(days=1), ['005930'], failed_again)
    assert next_day['data'] == [] and 'last_valid' not in next_day
