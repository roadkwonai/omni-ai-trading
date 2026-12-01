from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nh_paper_isolated import entry_candidate_observation

KST = ZoneInfo('Asia/Seoul')
NOW = datetime(2026, 12, 1, 9, 56, 35, tzinfo=KST)


@pytest.fixture(autouse=True)
def chart_clock(monkeypatch):
    import nh_paper_isolated as runner

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(runner, 'datetime', Clock)


def response(code='010140'):
    return {'status': 'ok', 'source': 'nh', 'bars_requested_at': '2026-12-01T09:56:03+09:00',
            'bars_received_at': '2026-12-01T09:56:05+09:00',
            'data': {'rsp_cd': '00000', 'Output_0': {'iem_cd': code}, 'Output_1': [
                {'bsop_date': '20261201', 'bsop_time': '095500', 'market': 'KRX', 'stck_oprc': '15940',
                 'stck_hgpr': '15970', 'stck_lwpr': '15900', 'stck_prpr': '15970', 'vol': '11517'},
                {'bsop_date': '20261201', 'bsop_time': '095500', 'market': 'NXT', 'stck_oprc': '15970',
                 'stck_hgpr': '16000', 'stck_lwpr': '15920', 'stck_prpr': '15990', 'vol': '112'},
                {'bsop_date': '20261130', 'bsop_time': '153000', 'stck_oprc': '15970',
                 'stck_hgpr': '16000', 'stck_lwpr': '15920', 'stck_prpr': '15990', 'vol': '112'},
            ]}}


def test_candidate_observation_preserves_source_receipt_and_unknown_timestamp_semantics():
    item = entry_candidate_observation('010140', 'a' * 32, {'010140': response()}, NOW,
                                       market_open='2026-12-01T09:00:00+09:00')
    assert item['bars_requested_at'].endswith('09:56:03+09:00')
    assert item['bars_received_at'].endswith('09:56:05+09:00')
    assert item['status'] == 'unverified'
    assert item['reason'] == 'bar_time_semantics_unverified'
    assert item['bars'] == []
    assert item['market_open'].endswith('09:00:00+09:00')


def test_explicit_verified_end_stamps_exclude_incomplete_and_wrong_symbols():
    item = entry_candidate_observation('010140', 'a' * 32, {'010140': response()}, NOW,
                                       market_open='2026-12-01T09:00:00+09:00',
                                       verified_bar_stamp='end')
    assert item['status'] == 'observed'
    assert item['bars'][0]['time'].endswith('09:55:00+09:00')
    assert item['bars'][0]['volume'] == 11517
    bad = response()
    bad['data']['Output_0']['iem_cd'] = '999999'
    assert entry_candidate_observation('010140', 'a' * 32, {'010140': bad}, NOW,
                                       market_open='2026-12-01T09:00:00+09:00',
                                       verified_bar_stamp='end')['status'] == 'unverified'


def test_future_received_and_future_or_stale_quote_are_not_available():
    got = response()
    got['bars_received_at'] = '2026-12-01T09:57:00+09:00'
    item = entry_candidate_observation('010140', 'a' * 32, {'010140': got}, NOW,
                                       market_open='2026-12-01T09:00:00+09:00',
                                       verified_bar_stamp='end',
                                       quote={'askp': 16000, 'askp1': 16000,
                                              'askp_rsqn1': 10, 'hoga_bsop_hour': '09:57:00',
                                              'stck_oprc': 15900})
    assert item['status'] == 'unverified'
    assert item['ask'] is None
    assert item['open_price'] is None


def test_blocked_quote_is_reused_without_an_extra_call(tmp_path):
    from nh_paper_isolated import record_blocked_quotes

    class Reader:
        calls = 0

        def call_tool(self, name, args):
            self.calls += 1
            return {'status': 'ok', 'data': {'Output_0': {'askp1': 16000,
                    'askp_rsqn1': 11, 'hoga_bsop_hour': '09:56:35', 'stck_oprc': 15900}}}

    reader = Reader()
    captured = []
    record_blocked_quotes(reader, tmp_path, {'010140': 'trend_not_rising'}, 'a' * 32, NOW,
                          observer=lambda code, quote: captured.append(
                              entry_candidate_observation(code, 'a' * 32, {'010140': response()}, NOW,
                                                          market_open='2026-12-01T09:00:00+09:00',
                                                          verified_bar_stamp='end', quote=quote)))
    assert reader.calls == 1
    assert captured[0]['ask'] == 16000
    assert captured[0]['ask_qty'] == 11
    assert captured[0]['open_price'] == 15900


def test_only_verified_completed_bars_are_usable():
    got = response()
    got['data']['Output_1'][0]['bsop_time'] = '095600'
    item = entry_candidate_observation('010140', 'a' * 32, {'010140': got}, NOW,
                                       market_open='2026-12-01T09:00:00+09:00',
                                       verified_bar_stamp='start')
    assert item['status'] == 'unverified'
    assert item['bars'] == []


def test_failed_quote_is_not_reported_as_observed(tmp_path):
    from nh_paper_isolated import record_blocked_quotes

    class Reader:
        def call_tool(self, name, args):
            return {'status': 'error', 'data': {'Output_0': {'askp1': 16000,
                    'askp_rsqn1': 11, 'hoga_bsop_hour': '09:56:35'}}}

    observed = []
    record_blocked_quotes(Reader(), tmp_path, {'010140': 'trend_not_rising'}, 'a' * 32, NOW,
                          observer=lambda code, quote: observed.append(quote))
    assert observed == []


def test_blocked_quote_does_not_attach_another_symbols_order_book(tmp_path):
    import json

    from nh_paper_isolated import record_blocked_quotes

    class Reader:
        def call_tool(self, name, args):
            return {'status': 'ok', 'data': {'Output_0': {'iem_cd': '000660', 'askp1': 16000,
                    'askp_rsqn1': 11, 'hoga_bsop_hour': '09:56:35'}}}

    observed = []
    record_blocked_quotes(Reader(), tmp_path, {'010140': 'trend_not_rising'}, 'a' * 32, NOW,
                          observer=lambda code, quote: observed.append(quote))
    event = json.loads((tmp_path / 'events.jsonl').read_text())
    assert event['quote_status'] == 'unavailable'
    assert 'ask_price' not in event
    assert observed == []


def test_observer_failure_never_interrupts_other_blocked_quotes(tmp_path, capsys):
    from nh_paper_isolated import record_blocked_quotes

    class Reader:
        calls = 0

        def call_tool(self, name, args):
            self.calls += 1
            return {'status': 'ok', 'data': {'Output_0': {'askp1': 16000,
                    'askp_rsqn1': 11, 'hoga_bsop_hour': '09:56:35'}}}

    reader = Reader()

    def fail(code, quote):
        raise RuntimeError('secret broker text')

    record_blocked_quotes(reader, tmp_path, {'010140': 'trend_not_rising', '005930': 'trend_not_rising'},
                          'a' * 32, NOW, observer=fail)
    assert reader.calls == 2
    err = capsys.readouterr().err
    assert 'pullback_entry_observation_failed' in err
    assert 'secret broker text' not in err


def test_conflicting_rows_for_the_same_minute_are_not_marked_confirmed():
    got = response()
    duplicate = dict(got['data']['Output_1'][0], stck_prpr='15960')
    got['data']['Output_1'].append(duplicate)
    item = entry_candidate_observation('010140', 'a' * 32, {'010140': got}, NOW,
                                       market_open='2026-12-01T09:00:00+09:00',
                                       verified_bar_stamp='end')
    assert item['status'] == 'unverified'
    assert item['reason'] == 'conflicting_bar'
    assert item['bars'] == []


def test_priority_candidate_observations_exclude_existing_holdings():
    from nh_paper_isolated import observe_entry_candidates

    observed = []
    observe_entry_candidates({'010140': '09:55', '062040': '09:55'},
                             {'010140': 39}, observed.append)
    assert observed == ['062040']


def test_observation_does_not_add_quote_calls_and_preserves_rejection_records(tmp_path):
    import json
    from nh_paper_isolated import record_blocked_quotes

    class Reader:
        calls = 0

        def call_tool(self, name, args):
            self.calls += 1
            return {'status': 'ok', 'data': {'Output_0': {'askp1': 16000,
                    'askp_rsqn1': 11, 'hoga_bsop_hour': '09:56:35'}}}

    reasons = {'010140': 'trend_not_rising', '062040': 'volume_not_rising'}
    original = Reader()
    first = tmp_path / 'first'
    first.mkdir()
    record_blocked_quotes(original, first, reasons, 'a' * 32, NOW)
    observed = Reader()
    second = tmp_path / 'second'
    second.mkdir()
    captured = []
    record_blocked_quotes(observed, second, reasons, 'a' * 32, NOW,
                          observer=lambda code, quote: captured.append((code, quote['askp'])))
    assert observed.calls == original.calls == 2
    assert captured == [('010140', 16000), ('062040', 16000)]
    def records(path):
        return [{key: row[key] for key in ('symbol', 'reason', 'cycle_id', 'ask_price', 'ask_qty')}
                for line in (path / 'events.jsonl').read_text().splitlines()
                if (row := json.loads(line))['event'] == 'blocked_entry_quote']
    assert records(first) == records(second)


def test_explicit_nh_read_deferral_is_not_retried_in_the_same_cycle(monkeypatch):
    import nh_paper_isolated as runner

    class Reader:
        calls = 0

        def call_tool(self, *args):
            self.calls += 1
            return {'status': 'error', 'error_type': 'NHReadBudgetDeferred'}

    reader = Reader()
    fallback_calls = []
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner.time, 'sleep', lambda _: None)
    monkeypatch.setattr(runner, 'kiwoom_bars', lambda *args: fallback_calls.append(args))
    cycle = {}
    for _ in range(2):
        assert runner.minute_bars(reader, '010140', cycle)['error_type'] == 'NHReadBudgetDeferred'
    assert reader.calls == 1
    assert fallback_calls == []
    runner.minute_bars(reader, '010140', {})
    assert reader.calls == 2


def test_reusing_a_chart_cannot_turn_a_preliminary_bar_into_a_completed_bar(monkeypatch):
    import nh_paper_isolated as runner

    received = NOW.replace(hour=10, minute=0, second=30)
    code = '069500'
    chart = {'status': 'ok', 'data': {'rsp_cd': '00000', 'Output_0': {'iem_cd': code}, 'Output_1': [
        {'bsop_date': received.strftime('%Y%m%d'), 'bsop_time': (received - timedelta(minutes=i)).strftime('%H%M00'),
         'stck_oprc': 1300, 'stck_hgpr': 1300, 'stck_lwpr': 1300, 'stck_prpr': 1300, 'vol': 10}
        for i in range(10)
    ]}}

    class Reader:
        calls = 0

        def call_tool(self, *_):
            self.calls += 1
            return chart

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return received

    reader, cache = Reader(), {}
    monkeypatch.setattr(runner, 'datetime', Clock)
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    runner.minute_bars(reader, code, cache)

    rows = runner.fresh_rows(reader, code, received + timedelta(minutes=1), bar_cache=cache)
    assert rows[0]['bsop_time'] == '095800'
    assert runner.fresh_rows(reader, code, received + timedelta(minutes=3), bar_cache=cache) is None
    assert reader.calls == 1
    assert chart['data']['Output_1'][0]['bsop_time'] == '100000'


def test_wrong_symbol_on_nh_retry_is_not_cached_as_a_success(monkeypatch):
    import nh_paper_isolated as runner

    requested = []
    attempts = iter(({'status': 'error'}, response()))

    class Reader:
        def call_tool(self, _, params):
            requested.append(params['input']['iem_cd'])
            return next(attempts)

    cache = {'010140': response()}
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner.time, 'sleep', lambda _: None)
    monkeypatch.setattr(runner, 'kiwoom_bars', lambda *_: None)

    for _ in range(2):
        assert runner.minute_bars(Reader(), '062040', cache) == {'status': 'error', 'error_type': 'InvalidMinuteChart'}
    assert runner.minute_bars(Reader(), '010140', cache)['status'] == 'ok'
    assert requested == ['062040', '062040']


@pytest.mark.parametrize('fallback_symbol', [None, '', '062040'])
@pytest.mark.parametrize('app_limit', [True, False])
def test_unverified_kiwoom_symbol_is_rejected_and_retried_only_in_next_cycle(monkeypatch, fallback_symbol, app_limit):
    import kiwoom_data
    import nh_paper_isolated as runner

    requested, fallback_requests = [], []
    expected = '010140'
    nh_failure = {'status': 'error', 'error': 'IGW42902' if app_limit else 'timeout'}
    nh_attempts = 1 if app_limit else 2

    class Reader:
        def call_tool(self, _, params):
            requested.append(params['input']['iem_cd'])
            return nh_failure

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    def kiwoom_page(_, body, headers, timeout):
        fallback_requests.append(body['stk_cd'])
        row = {'cntr_tm': '20261201095400', 'open_pric': '1000', 'high_pric': '1010',
               'low_pric': '990', 'cur_prc': '1005', 'trde_qty': '100'}
        future = {**row, 'cntr_tm': '20261202095400'}
        page = {'return_code': 0, 'stk_min_pole_chart_qry': [row, future]}
        if fallback_symbol is not None:
            page['stk_cd'] = fallback_symbol
        return {}, page

    monkeypatch.setattr(runner, 'datetime', Clock)
    monkeypatch.setattr(kiwoom_data, 'datetime', Clock)
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner, 'KIWOOM_BARS', True)
    monkeypatch.setattr(kiwoom_data, 'configured', lambda: True)
    monkeypatch.setattr(kiwoom_data, '_token', lambda: 'synthetic-token')
    monkeypatch.setattr(kiwoom_data, '_post', kiwoom_page)
    monkeypatch.setattr(runner.time, 'sleep', lambda _: None)

    first = {}
    for _ in range(2):
        failed = runner.minute_bars(Reader(), expected, first, prior=True)
        assert failed['status'] == 'error' and failed['error'] == nh_failure['error']
        assert failed['fallback_error_type'] == 'KiwoomMinuteIdentityError'
        assert 'data' not in failed
    if app_limit:
        assert runner.minute_bars(Reader(), expected, first)['status'] == 'error'
    assert requested == [expected] * nh_attempts
    assert fallback_requests == [expected]

    fallback_symbol = expected
    second = {}
    recovered = runner.minute_bars(Reader(), expected, second, prior=True)
    assert recovered['source'] == 'kiwoom'
    assert [row['bsop_date'] for row in recovered['data']['Output_1']] == ['20261201']
    assert runner.minute_bars(Reader(), expected, second) is recovered
    assert requested == [expected] * (2 * nh_attempts)
    assert fallback_requests == [expected, expected]
    assert runner.minute_bars(Reader(), expected, first, prior=True)['status'] == 'error'


def test_unverified_kiwoom_first_response_does_not_block_a_verified_nh_chart(monkeypatch):
    import nh_paper_isolated as runner

    nh_calls, kiwoom_calls = [], []

    class Reader:
        def call_tool(self, _, params):
            code = params['input']['iem_cd']
            nh_calls.append(code)
            return response(code)

    def reject(code, prior):
        kiwoom_calls.append(code)
        return {'status': 'error', 'error_type': 'KiwoomMinuteIdentityError'}

    monkeypatch.setattr(runner, '_NH_BARS_REST', [float('inf')])
    monkeypatch.setattr(runner, 'kiwoom_bars', reject)
    cache = {}
    result = runner.minute_bars(Reader(), '010140', cache)
    assert result['status'] == 'ok' and result['source'] == 'nh'
    assert runner.minute_bars(Reader(), '010140', cache) is result
    assert nh_calls == kiwoom_calls == ['010140']


def test_nh_recovery_keeps_kiwoom_rejection_across_chart_ranges_until_next_cycle(monkeypatch):
    import nh_paper_isolated as runner

    nh_calls, kiwoom_calls = [], []
    corrected = False

    class Reader:
        def call_tool(self, _, params):
            fields = params['input']
            nh_calls.append((fields['iem_cd'], fields['today_cls_code']))
            return response(fields['iem_cd'])

    def kiwoom(code, prior):
        kiwoom_calls.append((code, prior))
        if code == '010140' and not corrected:
            return {'status': 'error', 'error_type': 'KiwoomMinuteIdentityError'}
        return {**response(code), 'source': 'kiwoom'}

    monkeypatch.setattr(runner, '_NH_BARS_REST', [float('inf')])
    monkeypatch.setattr(runner, 'kiwoom_bars', kiwoom)
    read, cycle = Reader(), {}
    assert runner.minute_bars(read, '010140', cycle)['source'] == 'nh'
    assert runner.minute_bars(read, '010140', cycle, prior=True)['source'] == 'nh'
    assert runner.minute_bars(read, '062040', cycle)['source'] == 'kiwoom'
    assert nh_calls == [('010140', '1'), ('010140', '0')]
    assert kiwoom_calls == [('010140', True), ('062040', True)]

    corrected = True
    assert runner.minute_bars(read, '010140', {})['source'] == 'kiwoom'
    assert kiwoom_calls[-1] == ('010140', True) and len(kiwoom_calls) == 3


def test_nh_budget_deferral_keeps_the_kiwoom_reason_only_for_the_affected_symbol(monkeypatch):
    import nh_paper_isolated as runner

    nh_calls, kiwoom_calls = [], []
    deferred = {'status': 'error', 'error_type': 'NHReadBudgetDeferred'}

    class Reader:
        def call_tool(self, _, params):
            nh_calls.append(params['input']['iem_cd'])
            return deferred

    def kiwoom(code, prior):
        kiwoom_calls.append((code, prior))
        return {'status': 'error', 'error_type': 'KiwoomMinuteIdentityError'}

    monkeypatch.setattr(runner, '_NH_BARS_REST', [float('inf')])
    monkeypatch.setattr(runner, 'kiwoom_bars', kiwoom)
    read, cycle = Reader(), {}
    expected = {**deferred, 'fallback_error_type': 'KiwoomMinuteIdentityError'}
    assert runner.minute_bars(read, '010140', cycle) == expected
    assert runner.minute_bars(read, '010140', cycle, prior=True) == expected
    assert runner.minute_bars(read, '062040', cycle) == deferred
    assert nh_calls == ['010140']
    assert kiwoom_calls == [('010140', True)]


def test_repeated_nh_recovery_and_deferral_keep_identity_failures_local(monkeypatch):
    import nh_paper_isolated as runner

    nh_calls, kiwoom_calls = [], []
    deferred = {'status': 'error', 'error_type': 'NHReadBudgetDeferred'}

    class Reader:
        def call_tool(self, _, params):
            code = params['input']['iem_cd']
            period = params['input']['today_cls_code']
            nh_calls.append((code, period))
            return response(code) if period == '1' else deferred

    def kiwoom(code, prior):
        kiwoom_calls.append((code, prior))
        if code == rejected:
            return {'status': 'error', 'error_type': 'KiwoomMinuteIdentityError'}
        return {**response(code), 'source': 'kiwoom'}

    monkeypatch.setattr(runner, '_NH_BARS_REST', [float('inf')])
    monkeypatch.setattr(runner, 'kiwoom_bars', kiwoom)
    read = Reader()
    for rejected, healthy in [('010140', '062040'), ('062040', '010140'), ('010140', '062040')]:
        nh_calls.clear()
        kiwoom_calls.clear()
        cycle = {}
        assert runner.minute_bars(read, rejected, cycle)['source'] == 'nh'
        healthy_chart = runner.minute_bars(read, healthy, cycle)
        assert healthy_chart['source'] == 'kiwoom'
        expected = {**deferred, 'fallback_error_type': 'KiwoomMinuteIdentityError'}
        for _ in range(3):
            assert runner.minute_bars(read, rejected, cycle, prior=True) == expected
            assert runner.minute_bars(read, healthy, cycle, prior=True) == deferred
            assert runner.minute_bars(read, healthy, cycle) is healthy_chart
        assert nh_calls == [(rejected, '1'), (rejected, '0')]
        assert kiwoom_calls == [(rejected, True), (healthy, True)]


@pytest.mark.parametrize('unavailable', ['empty', 'timeout'])
def test_unavailable_kiwoom_chart_does_not_repeat_the_broker_calls_in_same_scope(monkeypatch, unavailable):
    import kiwoom_data
    import nh_paper_isolated as runner

    nh_calls, kiwoom_calls = [], []
    code = '010140'
    timed_out = {'status': 'error', 'error': 'timeout'}

    class Reader:
        def call_tool(self, _, params):
            nh_calls.append(params['input']['iem_cd'])
            return timed_out

    def kiwoom(symbol, prior):
        kiwoom_calls.append((symbol, prior))
        if unavailable == 'timeout':
            raise TimeoutError
        if unavailable == 'empty':
            return []
        return response()['data']['Output_1']

    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner, 'KIWOOM_BARS', True)
    monkeypatch.setattr(runner.time, 'sleep', lambda _: None)
    monkeypatch.setattr(kiwoom_data, 'configured', lambda: True)
    monkeypatch.setattr(kiwoom_data, 'krx_minute_rows', kiwoom)

    read, cycle = Reader(), {}
    for _ in range(3):
        failed = runner.minute_bars(read, code, cycle)
        assert failed['status'] == 'error' and 'data' not in failed
        assert failed['fallback_error_type'] == 'KiwoomMinuteUnavailable'
    assert nh_calls == [code, code]
    assert kiwoom_calls == [(code, True)]

    unavailable = 'recovered'
    assert runner.minute_bars(read, code, {})['source'] == 'kiwoom'
    assert nh_calls == [code] * 4 and kiwoom_calls == [(code, True)] * 2
    assert runner.minute_bars(read, code, cycle)['status'] == 'error'


def test_no_today_kiwoom_rows_does_not_hide_prior_session_bars(monkeypatch):
    import kiwoom_data
    import nh_paper_isolated as runner

    requested = []
    limited = {'status': 'error', 'error': 'IGW42902'}

    class Reader:
        def call_tool(self, _, params):
            return limited

    def kiwoom(code, prior):
        requested.append((code, prior))
        return [response()['data']['Output_1'][-1]] if prior else []

    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner, 'KIWOOM_BARS', True)
    monkeypatch.setattr(kiwoom_data, 'configured', lambda: True)
    monkeypatch.setattr(kiwoom_data, 'krx_minute_rows', kiwoom)
    read, cycle = Reader(), {}
    assert runner.minute_bars(read, '010140', cycle)['fallback_error_type'] == 'KiwoomMinuteUnavailable'
    prior = runner.minute_bars(read, '010140', cycle, prior=True)
    assert prior['source'] == 'kiwoom'
    assert [bar['bsop_date'] for bar in prior['data']['Output_1']] == ['20261130']
    assert requested == [('010140', True)]


@pytest.mark.parametrize('first_prior', [False, True])
@pytest.mark.parametrize('outcome', ['empty', 'timeout', 'prior_only', 'both'])
def test_kiwoom_ranges_share_one_wire_response_and_keep_original_time(monkeypatch, first_prior, outcome):
    import kiwoom_data
    import nh_paper_isolated as runner

    code, peer = '010140', '062040'
    nh_requests, kiwoom_requests = [], []
    now = NOW
    wire_delay = timedelta(seconds=7)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    class Reader:
        def call_tool(self, _, params):
            nh_requests.append(params['input']['iem_cd'])
            return {'status': 'error', 'error': 'IGW42902'}

    def post(_, body, headers, timeout):
        nonlocal now
        symbol = body['stk_cd']
        kiwoom_requests.append(symbol)
        now += wire_delay
        current = {'cntr_tm': '20261201095400', 'open_pric': '1000', 'high_pric': '1010',
                   'low_pric': '990', 'cur_prc': '1005', 'trde_qty': '100'}
        prior = {**current, 'cntr_tm': '20261130151900'}
        if symbol == code and outcome == 'timeout':
            raise TimeoutError
        rows = [current, prior] if symbol == peer or outcome == 'both' else [prior] if outcome == 'prior_only' else []
        return {}, {'return_code': 0, 'stk_cd': symbol, 'stk_min_pole_chart_qry': rows}

    monkeypatch.setattr(runner, 'datetime', Clock)
    monkeypatch.setattr(kiwoom_data, 'datetime', Clock)
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner, 'KIWOOM_BARS', True)
    monkeypatch.setattr(kiwoom_data, 'configured', lambda: True)
    monkeypatch.setattr(kiwoom_data, '_token', lambda: 'synthetic-token')
    monkeypatch.setattr(kiwoom_data, '_post', post)

    read, cache = Reader(), {}
    first = runner.minute_bars(read, code, cache, prior=first_prior)
    now += timedelta(minutes=1)
    second = runner.minute_bars(read, code, cache, prior=not first_prior)
    current, prior = (second, first) if first_prior else (first, second)
    assert kiwoom_requests == [code]
    assert nh_requests == [code]
    for chart, allowed in ((current, outcome == 'both'), (prior, outcome in ('both', 'prior_only'))):
        if allowed:
            assert chart['status'] == 'ok' and chart['bars_requested_at'] == NOW.isoformat()
            assert chart['bars_received_at'] == (NOW + wire_delay).isoformat()
        else:
            assert chart['status'] == 'error' and 'data' not in chart
    if outcome == 'both':
        assert [bar['bsop_date'] for bar in current['data']['Output_1']] == ['20261201']

    peer_chart = runner.minute_bars(read, peer, cache)
    assert peer_chart['data']['Output_0']['iem_cd'] == peer
    assert 'fallback_error_type' not in peer_chart
    outcome = 'both'
    next_requested = now
    recovered = runner.minute_bars(read, code, {})
    assert recovered['status'] == 'ok' and recovered['bars_requested_at'] == next_requested.isoformat()
    assert recovered['bars_received_at'] == (next_requested + wire_delay).isoformat()
    assert kiwoom_requests == [code, peer, code]


def test_nh_limit_in_response_body_uses_the_same_cycle_limit(monkeypatch):
    import nh_paper_isolated as runner

    calls = []

    class Reader:
        def call_tool(self, _, params):
            calls.append(params['input']['iem_cd'])
            return {'status': 'ok', 'data': {'rsp_cd': 'IGW42902'}}

    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner, 'kiwoom_bars', lambda *_: None)
    cache = {}
    assert runner.minute_bars(Reader(), '010140', cache)['error'] == 'IGW42902'
    assert runner.minute_bars(Reader(), '062040', cache)['error'] == 'IGW42902'
    assert calls == ['010140']


def test_explicit_provider_limit_skips_short_retry_but_uses_existing_fallback(monkeypatch):
    import nh_paper_isolated as runner

    class Reader:
        calls = 0

        def call_tool(self, *args):
            self.calls += 1
            return {'status': 'error', 'error': 'IGW42903'}

    reader = Reader()
    fallback = {**response(), 'source': 'kiwoom'}
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner.time, 'sleep', lambda _: None)
    monkeypatch.setattr(runner, 'kiwoom_bars', lambda *args: fallback)
    cycle = {}
    for _ in range(2):
        assert runner.minute_bars(reader, '010140', cycle)['source'] == 'kiwoom'
    assert reader.calls == 1


@pytest.mark.parametrize(('first', 'with_fallback'), [('chart', False), ('chart', True), ('book', False)])
def test_app_wide_provider_limit_stops_repeat_nh_reads_but_keeps_kiwoom_fallback(tmp_path, monkeypatch, first, with_fallback):
    import json

    import nh_paper_isolated as runner
    from sqlite_ro import ro_connect
    from trading_ledger import ingest

    calls, fallback_calls = [], []
    limited = {'status': 'error', 'error': {'code': 'IGW42902'}}

    class Reader:
        def call_tool(self, _, params):
            calls.append((params['operationId'], params['input']['iem_cd']))
            return limited if len(calls) == 1 else response(params['input']['iem_cd'])

    def fallback(code, prior):
        fallback_calls.append((code, prior))
        if with_fallback and code == '010140':
            return {**response(), 'source': 'kiwoom'}
        return None

    read, cache = Reader(), {}
    reasons = {'005930': 'trend_not_rising', '000660': 'volume_not_rising'}
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner, 'kiwoom_bars', fallback)
    if first == 'book':
        runner.record_blocked_quotes(read, tmp_path, reasons, 'a' * 32, NOW, bar_cache=cache)
    first_chart = runner.minute_bars(read, '010140', cache)
    if first == 'chart':
        runner.record_blocked_quotes(read, tmp_path, reasons, 'a' * 32, NOW, bar_cache=cache)
    if with_fallback:
        assert first_chart['status'] == 'ok' and first_chart['source'] == 'kiwoom'
    else:
        assert first_chart == limited
    for _ in range(2):
        assert runner.minute_bars(read, '062040', cache, prior=True) == limited
    assert len(calls) == 1
    assert fallback_calls == [('010140', True), ('062040', True)]
    assert ingest(tmp_path / 'events.jsonl', tmp_path / 'trading-ledger.sqlite3') == 2
    with ro_connect(tmp_path / 'trading-ledger.sqlite3') as db:
        statuses = [json.loads(payload)['quote_status'] for payload, in db.execute('SELECT data FROM events_v2')]
    assert statuses == ['provider_limited', 'provider_limited']
    assert runner.minute_bars(read, '062040', {}, prior=True)['status'] == 'ok'
    assert len(calls) == 2


def test_same_query_provider_limit_does_not_pause_a_different_symbol(monkeypatch):
    import nh_paper_isolated as runner

    class Reader:
        def call_tool(self, _, params):
            if params['input']['iem_cd'] == '010140':
                return {'status': 'error', 'error': 'IGW42903'}
            return response(params['input']['iem_cd'])

    read, cache = Reader(), {}
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner, 'kiwoom_bars', lambda *_: None)
    assert runner.minute_bars(read, '010140', cache)['status'] == 'error'
    assert runner.minute_bars(read, '062040', cache)['status'] == 'ok'


def test_successful_prior_range_replaces_failed_today_range_without_another_request(monkeypatch):
    import nh_paper_isolated as runner

    ranges = []

    class Reader:
        def call_tool(self, _, params):
            period = params['input']['today_cls_code']
            ranges.append(period)
            return response() if period == '0' else {'status': 'error', 'error': 'IGW42903'}

    read, cache = Reader(), {}
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    monkeypatch.setattr(runner, 'kiwoom_bars', lambda *_: None)
    assert runner.minute_bars(read, '010140', cache)['status'] == 'error'
    prior = runner.minute_bars(read, '010140', cache, prior=True)
    observed = runner.entry_candidate_observation('010140', 'a' * 32, cache, runner.datetime.now(KST),
                                                   market_open=None)
    today = runner.minute_bars(read, '010140', cache)
    assert today['status'] == 'ok'
    assert today['bars_requested_at'] == observed['bars_requested_at'] == prior['bars_requested_at']
    assert ranges == ['1', '0']


def test_local_minute_budget_deferral_stops_other_chart_ranges_in_that_cycle(monkeypatch):
    import nh_paper_isolated as runner

    class Reader:
        calls = 0

        def call_tool(self, *args):
            self.calls += 1
            return {'status': 'error', 'error_type': 'NHReadBudgetDeferred'}

    reader = Reader()
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    cached = response()
    cycle = {'069500': cached}
    for code, prior in [('010140', True), ('010140', False), ('062040', False)]:
        assert runner.minute_bars(reader, code, cycle, prior=prior)['error_type'] == 'NHReadBudgetDeferred'
    assert reader.calls == 1
    assert runner.minute_bars(reader, '069500', cycle) is cached
    runner.minute_bars(reader, '062040', {})
    assert reader.calls == 2


def test_blocked_quote_observation_stops_a_batch_on_local_deferral(tmp_path):
    import json
    from nh_paper_isolated import record_blocked_quotes

    class Reader:
        calls = 0

        def call_tool(self, *args):
            self.calls += 1
            return {'status': 'error', 'error_type': 'NHReadBudgetDeferred'}

    reader = Reader()
    reasons = {'010140': 'trend_not_rising', '062040': 'volume_not_rising', '005930': 'volume_not_rising'}
    record_blocked_quotes(reader, tmp_path, reasons, 'a' * 32, NOW)
    assert reader.calls == 1
    rows = [json.loads(line) for line in (tmp_path / 'events.jsonl').read_text().splitlines()]
    assert [row['symbol'] for row in rows] == list(reasons)
    assert all(row['quote_status'] == 'budget_deferred' for row in rows)
    from sqlite_ro import ro_connect
    from trading_ledger import ingest
    assert ingest(tmp_path / 'events.jsonl', tmp_path / 'trading-ledger.sqlite3') == 3
    with ro_connect(tmp_path / 'trading-ledger.sqlite3') as db:
        stored = [json.loads(payload) for payload, in db.execute('SELECT data FROM events_v2')]
    assert len(stored) == 3
    assert all(item['quote_status'] == 'budget_deferred' for item in stored)


def test_local_read_budget_is_shared_by_chart_and_diagnostic_book_in_one_cycle(tmp_path, monkeypatch):
    import json
    import nh_paper_isolated as runner

    class Reader:
        calls = 0

        def call_tool(self, *args):
            self.calls += 1
            return {'status': 'error', 'error_type': 'NHReadBudgetDeferred'}

    read, cache = Reader(), {}
    monkeypatch.setattr(runner, '_NH_BARS_REST', [0.0])
    assert runner.minute_bars(read, '010140', cache)['error_type'] == 'NHReadBudgetDeferred'
    runner.record_blocked_quotes(read, tmp_path, {'062040': 'trend_not_rising'}, 'b' * 32,
                                 NOW, bar_cache=cache)
    assert read.calls == 1
    [event] = [json.loads(line) for line in (tmp_path / 'events.jsonl').read_text().splitlines()]
    assert event['quote_status'] == 'budget_deferred'
    # A fresh cycle can try a quote, and its deferral also prevents a subsequent chart read.
    fresh = {}
    runner.record_blocked_quotes(read, tmp_path, {'062040': 'trend_not_rising'}, 'c' * 32,
                                 NOW, bar_cache=fresh)
    runner.minute_bars(read, '010140', fresh, prior=True)
    assert read.calls == 2
