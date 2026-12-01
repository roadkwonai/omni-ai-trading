from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from src.tools.nhplug_live_guard import LiveOrderBlocked, LiveOrderGuard
from nh_live_broker import collect_snapshots, quote_before_advance

A = '12345678901'
NOW = datetime(2026, 11, 6, 11, 0, 10, tzinfo=ZoneInfo('Asia/Seoul'))
FIELDS = {'act_no':A, 'iem_cd':'114800', 'orr_qty':1, 'orr_pr':1400, 'nmn_pr_tp_cd':'01',
          'rmt_mkt_cd':'KRX', 'sor_mkt_sli_yn':'N', 'orr_cnd_dit_cd':'00', 'ssl_nmn_pr_dit_cd':'00'}


class FakeReader:
    server_name = 'nhplug_readonly'
    server_config = SimpleNamespace(args=['--mode', 'readonly'])
    def __init__(self):
        self.quotes = 0
        self.calls = []
        self.meta = {'complete': True, 'cts':'x', 'cts_flag':'N'}
    def call_tool(self, tool, args):
        self.calls.append((tool, args))
        if tool == 'list_accounts':
            return {'status':'ok', 'data':{'rsp_cd':'00000','Output_0':[{'acct_no':A,'acct_type':'01'}]}}
        if tool == 'get_stock_price':
            self.quotes += 1
            stamp = '11:00:07' if self.quotes == 1 else '11:00:09'
            return {'status':'ok','data':{'rsp_cd':'00000','Output_0':{'iem_cd':'114800','market_status':'1','hoga_bsop_hour':stamp,'askp':1400,'bidp':1399}}}
        op = args['operationId']
        assert op.startswith('krstockInquiry')
        if op == 'krstockInquiryDailyOrderExecution':
            data={'rsp_cd':'11512','rsp_msg':'데이터가 존재하지 않습니다.', '_nh_pagination':self.meta}
        elif op == 'krstockInquiryBalance':
            data={'rsp_cd':'00166','rsp_msg':'조회가 완료되었습니다.','Output_0':{'orr_pbl_amt1':1000000,'tot_aet_amt':1000000,'tot_byn_amt':0},'Output_1':[],'_nh_pagination':self.meta}
        else:
            data={'rsp_cd':'00166','rsp_msg':'조회가 완료되었습니다.','Output_0':{'sby_pls_amt':0,'sdr_xps':0,'eal_pls_amt':0}}
        return {'status':'ok','data':data}


def test_empty_order_response_is_not_an_empty_order_list():
    from nh_live_broker import _pages

    reader = SimpleNamespace(call_tool=lambda *_: {
        'status': 'ok', 'data': {'raw': '', '_nh_pagination': {'complete': None}},
    })
    with pytest.raises(LiveOrderBlocked, match='response body empty'):
        _pages(reader, 'krstockInquiryDailyOrderExecution', {'act_no': A}, 'Output_0')


class FakeTransport:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def submit(self, operation, fields):
        self.calls.append((operation, fields))
        if self.fail:
            raise TimeoutError('mock transport disconnected')
        return {'rsp_cd':'00048','rsp_msg':'매수주문이 완료되었습니다', 'Output_0':{'mkt_orr_no':42}}


def test_readonly_collection_drives_fake_order_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path / 'runtime'))
    reader = FakeReader()
    snapshots = collect_snapshots(reader, A, NOW, sleep=lambda _: None)
    guard = LiveOrderGuard(A, tmp_path / 'guard')
    fingerprint = guard.reserve('krstockOrderCashBuy', FIELDS, now=NOW, **snapshots)
    transport = FakeTransport()
    guard.acknowledge(fingerprint, transport.submit('krstockOrderCashBuy', FIELDS))
    row = {'itg_orr_no':42,'iem_cd':'114800','orr_qty':1,'tot_cns_qty':1,'ny_cns_qty':0,
           'can_qty':0,'sby_dit_cd_nm':'현금매수'}
    history = {**snapshots['history'], 'rsp_cd':'00166','rsp_msg':'조회가 완료되었습니다.','Output_0':[row]}
    assert guard.reconcile(fingerprint, history) == {'filled':1, 'cancelled':0}
    assert len(transport.calls) == 1
    assert all(not params.get('operationId','').startswith('krstockOrder') for _, params in reader.calls)


def test_collection_rejects_missing_continuation_and_non_readonly():
    reader = FakeReader()
    reader.meta = {'complete':None}
    with pytest.raises(LiveOrderBlocked, match='completeness'):
        collect_snapshots(reader,A,NOW,sleep=lambda _:None)
    reader.server_config = SimpleNamespace(args=['--mode','paper'])
    with pytest.raises(LiveOrderBlocked, match='readonly'):
        collect_snapshots(reader,A,NOW,sleep=lambda _:None)


def test_collection_rejects_repeated_cursor():
    reader = FakeReader()
    reader.meta = {'complete':False,'cts':'same','cts_flag':'Y'}
    with pytest.raises(LiveOrderBlocked, match='cursor'):
        collect_snapshots(reader,A,NOW,sleep=lambda _:None)


def test_linked_balance_reads_only_registered_live_account(monkeypatch):
    from accounts import digest
    from nh_live_broker import read_linked_balance

    monkeypatch.setattr('nh_live_broker.PAGE_GAP', 0)
    record = {'kind': 'live', 'hash': digest(A)}

    class PaginatedReader(FakeReader):
        def call_tool(self, tool, args):
            response = super().call_tool(tool, args)
            if tool == 'call_api':
                data = response['data']
                data['Output_1'] = [{'iem_cd': '005930' if 'cts' not in args else '114800', 'rsdl_qty': 1}]
                if 'cts' not in args:
                    data.update(rsp_cd='00218', rsp_msg='계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다.',
                                _nh_pagination={'complete': False, 'cts': 'next', 'cts_flag': 'Y'})
            return response

    reader = PaginatedReader()
    before = datetime.now(NOW.tzinfo)
    data, observed_at = read_linked_balance(reader, 'live-1', record)
    assert before <= observed_at <= datetime.now(NOW.tzinfo)
    assert [row['iem_cd'] for row in data['Output_1']] == ['005930', '114800']
    assert [tool for tool, _ in reader.calls] == ['list_accounts', 'call_api', 'call_api']
    assert all(args['operationId'] == 'krstockInquiryBalance' and args['input']['act_no'] == A for _, args in reader.calls[1:])
    assert reader.calls[-1][1]['cts'] == 'next'

    reader = FakeReader()
    with pytest.raises(ValueError, match='연결 확인 불가'):
        read_linked_balance(reader, 'live-1', {'kind': 'live', 'hash': digest('99999999999')})
    assert reader.calls == [('list_accounts', {})]

    reader = FakeReader()
    reader.server_config = SimpleNamespace(args=['--mode', 'paper'])
    with pytest.raises(LiveOrderBlocked, match='readonly'):
        read_linked_balance(reader, 'live-1', record)
    assert reader.calls == []


def test_lost_transport_ack_stays_blocked(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path / 'runtime'))
    snapshots = collect_snapshots(FakeReader(),A,NOW,sleep=lambda _:None)
    guard = LiveOrderGuard(A,tmp_path/'guard')
    guard.reserve('krstockOrderCashBuy',FIELDS,now=NOW,**snapshots)
    transport = FakeTransport(fail=True)
    with pytest.raises(TimeoutError):
        transport.submit('krstockOrderCashBuy', FIELDS)
    with pytest.raises(LiveOrderBlocked, match='unresolved'):
        LiveOrderGuard(A,tmp_path/'guard').reserve('krstockOrderCashBuy',{**FIELDS,'orr_pr':1399},now=NOW,**snapshots)
    assert len(transport.calls) == 1


def test_cancel_and_reconciliation_with_fake_transport(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path / 'runtime'))
    snapshots = collect_snapshots(FakeReader(), A, NOW, sleep=lambda _:None)
    guard = LiveOrderGuard(A, tmp_path / 'guard')
    buy = guard.reserve('krstockOrderCashBuy', FIELDS, now=NOW, **snapshots)
    guard.acknowledge(buy, {'rsp_cd':'00048','rsp_msg':'매수주문이 완료되었습니다', 'Output_0':{'mkt_orr_no':42}})
    cancel = {'act_no':A, 'iem_cd':'114800', 'org_mkt_orr_no':42, 'all_pat_dit_cd':'1'}
    snapshots['history'] = {**snapshots['history'], 'rsp_cd':'00166', 'rsp_msg':'조회가 완료되었습니다.',
        'Output_0':[{'itg_orr_no':42,'iem_cd':'114800','orr_qty':1,'tot_cns_qty':0,
                     'ny_cns_qty':1,'can_qty':0,'sby_dit_cd_nm':'현금매수'}]}
    cancel_id = guard.reserve('krstockOrderCancel', cancel, now=NOW, **snapshots)
    guard.acknowledge(cancel_id, {'rsp_cd':'00192','rsp_msg':'취소주문이 완료되었습니다', 'Output_0':{'mkt_orr_no':43}})
    row={'itg_orr_no':42,'iem_cd':'114800','orr_qty':1,'tot_cns_qty':0,'ny_cns_qty':0,
         'can_qty':1,'sby_dit_cd_nm':'현금매수'}
    history = {**snapshots['history'], 'rsp_cd':'00166','rsp_msg':'조회가 완료되었습니다.','Output_0':[row]}
    assert guard.reconcile(buy, history) == {'filled':0, 'cancelled':1}
    with pytest.raises(LiveOrderBlocked):
        guard.reserve('krstockOrderCashBuy', {**FIELDS,'orr_pr':1399}, now=NOW, **snapshots)

def test_continued_page_uses_final_broker_status():
    reader=FakeReader()
    original=reader.call_tool
    counter={'n':0}
    def read(tool,args):
        if tool=='call_api' and args.get('operationId')=='krstockInquiryDailyOrderExecution':
            counter['n']+=1
            if counter['n']==1:
                return {'status':'ok','data':{'rsp_cd':'00218','rsp_msg':'계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다.','Output_0':[], '_nh_pagination':{'complete':False,'cts':'cursor','cts_flag':'Y'}}}
            return {'status':'ok','data':{'rsp_cd':'00166','rsp_msg':'조회가 완료되었습니다.','Output_0':[], '_nh_pagination':{'complete':True}}}
        return original(tool,args)
    reader.call_tool=read
    result=collect_snapshots(reader,A,NOW,sleep=lambda _:None)
    assert result['history']['rsp_cd']=='00166' and result['history']['_pagination_complete']


def test_rate_limit_is_retried_and_other_errors_are_not():
    import pytest
    from nh_live_broker import _request
    from src.tools.nhplug_live_guard import LiveOrderBlocked

    class Flaky:
        def __init__(self, errors):
            self.errors, self.calls = list(errors), 0

        def call_tool(self, tool, params):
            self.calls += 1
            if self.errors:
                return {'status': 'error', 'error': self.errors.pop(0)}
            return {'status': 'ok', 'data': {'rsp_cd': '00000'}}
    waits = []
    flaky = Flaky(['IGW42902 APP 호출 거래건수를 초과하였습니다.'] * 2)
    assert _request(flaky, 'call_api', {}, sleep=waits.append)['status'] == 'ok'
    assert (flaky.calls, waits) == (3, [0.5, 1.0])
    with pytest.raises(LiveOrderBlocked, match='rate limit'):
        _request(Flaky(['IGW42902'] * 5), 'call_api', {}, sleep=lambda s: None)
    # the same-query limit (IGW42903, 11-19) is retried too: the mirror's minute read and the order's own re-read of the
    # same history and balance can fall within a second of each other
    waits = []
    assert _request(Flaky(['IGW42903 API 호출 거래건수를 초과하였습니다.']), 'call_api', {}, sleep=waits.append)['status'] == 'ok'
    assert waits == [0.5]
    with pytest.raises(LiveOrderBlocked, match='rate limit'):
        _request(Flaky(['IGW42903'] * 5), 'call_api', {}, sleep=lambda s: None)
    other = Flaky(['IGW40043 unauthorized'])
    with pytest.raises(LiveOrderBlocked, match='request failed'):
        _request(other, 'call_api', {}, sleep=lambda s: None)
    assert other.calls == 1


def test_the_mirrors_per_minute_read_skips_quotes_and_the_account_list():
    """symbol=None is the live mirror's every-minute read: it uses neither the quotes nor the account list (review 3 M12)."""
    reader = FakeReader()
    snapshots = collect_snapshots(reader, A, NOW, sleep=lambda _: None, symbol=None)
    assert sorted(snapshots) == ['balance', 'history', 'pnl']
    assert [tool for tool, _ in reader.calls if tool != 'call_api'] == []


def test_a_second_page_waits_for_nhs_one_request_a_second():
    """Same NH limit on a live account (measured 11-19 on paper: a page asked within ~1 s of the previous one is refused
    with IGW42903, which _request does not retry, so the live cycle would BLOCK once the account lists >10 rows)."""
    from nh_live_broker import _pages
    clock = {'t': 0.0}
    starts = []

    class NH:
        def call_tool(self, tool, args):
            now = clock['t']
            refused = bool(starts) and now - starts[-1] < 1.0
            starts.append(now)
            clock['t'] += 0.27
            if refused:
                return {'status': 'error', 'error': 'IGW42903 API 호출 거래건수를 초과하였습니다.'}
            if 'cts' not in args:
                return {'status': 'ok', 'data': {'rsp_cd': '00218', 'rsp_msg': '계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다.',
                                                 'Output_1': [{'n': 1}], '_nh_pagination': {'complete': False, 'cts': 'c', 'cts_flag': 'Y'}}}
            return {'status': 'ok', 'data': {'rsp_cd': '00000', 'rsp_msg': '조회가 완료되었습니다.', 'Output_1': [{'n': 2}],
                                             '_nh_pagination': {'complete': True}}}
    def sleep(seconds):
        clock['t'] += seconds

    data = _pages(NH(), 'krstockInquiryBalance', {}, 'Output_1', clock=lambda: clock['t'], sleep=sleep)
    assert data['Output_1'] == [{'n': 1}, {'n': 2}] and len(starts) == 2 and starts[1] - starts[0] >= 1.0


def test_snapshots_pass_their_sleep_to_the_page_gap():
    """collect_snapshots(sleep=...) paces continuation pages with the caller's sleep, not a real 1.1 s (review 11-19)."""
    reader = FakeReader()
    original = reader.call_tool
    served = {'n': 0}

    def read(tool, args):
        if tool == 'call_api' and args.get('operationId') == 'krstockInquiryDailyOrderExecution':
            served['n'] += 1
            if served['n'] == 1:
                return {'status': 'ok', 'data': {'rsp_cd': '00218', 'rsp_msg': '계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다.',
                                                 'Output_0': [], '_nh_pagination': {'complete': False, 'cts': 'c', 'cts_flag': 'Y'}}}
            return {'status': 'ok', 'data': {'rsp_cd': '00166', 'rsp_msg': '조회가 완료되었습니다.', 'Output_0': [],
                                             '_nh_pagination': {'complete': True}}}
        return original(tool, args)
    reader.call_tool = read
    waits = []
    collect_snapshots(reader, A, NOW, sleep=waits.append, symbol=None)
    assert any(w > 0.5 for w in waits)  # the page gap went through the given sleep


class TwoPageBalance(FakeReader):
    """NH gives the balance totals only once every holding is read: 0 on the first page, real on the last (11-23 live-1)."""
    last = {'orr_pbl_amt1': 0, 'tot_aet_amt': 1500255, 'tot_byn_amt': 178700, 'tot_eal_amt': 177500, 'nas_amt': 1500255, 'tot_eal_pls': -1200, 'pft_rt': -0.67}

    def call_tool(self, tool, args):
        response = super().call_tool(tool, args)
        if tool == 'call_api' and args['operationId'] == 'krstockInquiryBalance':
            data = response['data']
            if 'cts' not in args:
                data.update(rsp_cd='00218', rsp_msg='계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다.',
                            Output_0={**dict.fromkeys(self.last or TwoPageBalance.last, 0), 'orr_pbl_amt1': 1322754},
                            _nh_pagination={'complete': False, 'cts': 'next', 'cts_flag': 'Y'})
            elif self.last is None:
                del data['Output_0']
            else:
                data['Output_0'] = dict(self.last)
        return response


def test_a_paged_balance_takes_its_totals_from_the_last_page(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path / 'runtime'))
    monkeypatch.setattr('nh_live_broker.PAGE_GAP', 0)
    snapshots = collect_snapshots(TwoPageBalance(), A, NOW, sleep=lambda _: None)
    summary = snapshots['balance']['Output_0']
    assert summary['orr_pbl_amt1'] == 1322754  # the cash is on the first page
    assert (summary['tot_aet_amt'], summary['tot_byn_amt'], summary['tot_eal_amt']) == (1500255, 178700, 177500)
    assert summary['pft_rt'] == -0.67  # 11-25: the desk showed +600원 with 0.00% and a grey card
    guard = LiveOrderGuard(A, tmp_path / 'guard')
    assert guard.reserve('krstockOrderCashBuy', FIELDS, now=NOW, **snapshots)  # was refused: 'capital limit exceeded'
    other = LiveOrderGuard(A, tmp_path / 'full')  # what is already held still counts against the capital
    with pytest.raises(LiveOrderBlocked, match='capital limit'):
        other.reserve('krstockOrderCashBuy', FIELDS, now=NOW, capital=179000, **snapshots)


def test_a_paged_balance_without_final_totals_blocks_buys(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path / 'runtime'))
    monkeypatch.setattr('nh_live_broker.PAGE_GAP', 0)
    reader = TwoPageBalance()
    reader.last = None
    snapshots = collect_snapshots(reader, A, NOW, sleep=lambda _: None)
    assert 'tot_aet_amt' not in snapshots['balance']['Output_0']  # unknown, never the first page's 0
    with pytest.raises(LiveOrderBlocked, match='unverified'):
        LiveOrderGuard(A, tmp_path / 'guard').reserve('krstockOrderCashBuy', FIELDS, now=NOW, **snapshots)


def test_orderable_cash_counts_a_sale_that_has_not_settled():
    # 2026-11-24 실계좌 1 after selling 005930: what NH lets it buy with no unpaid balance was 1,509,321
    from nh_live_broker import orderable_cash
    summary = {'orr_pbl_amt1': 1322755, 'orr_pbl_amt4': 1509321, 'nxt2_dd_dca': 1509321}
    assert orderable_cash(summary) == 1509321
    assert orderable_cash({**summary, 'nxt2_dd_dca': 1400000}) == 1400000  # never above the money settled by D+2
    assert orderable_cash({'orr_pbl_amt1': 433910, 'orr_pbl_amt4': 433892, 'nxt2_dd_dca': 433910}) == 433892
    for bad in ({'orr_pbl_amt4': 0}, {'orr_pbl_amt4': None}, {'orr_pbl_amt4': '1509321'}, {'nxt2_dd_dca': None}):
        assert orderable_cash({**summary, **bad}) == 1322755  # unsure: the settled cash, as before
    assert orderable_cash({}) is None and orderable_cash(None) is None


class SlowQuotes(FakeReader):
    """A thinly traded ETF: its quote clock moves once in several seconds (357870 on 2026-11-25: 6~20 s)."""
    def __init__(self, stamps):
        super().__init__()
        self.stamps = [*stamps]

    def call_tool(self, tool, args):
        got = super().call_tool(tool, args)
        if tool == 'get_stock_price':
            got['data']['Output_0']['hoga_bsop_hour'] = self.stamps.pop(0) if len(self.stamps) > 1 else self.stamps[0]
        return got


def test_a_slow_quote_that_moved_on_is_handed_to_the_guard_as_the_previous_one(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path / 'runtime'))
    waits = []
    reader = SlowQuotes(['10:59:56', '10:59:56', '10:59:56', '11:00:05'])
    with pytest.raises(LiveOrderBlocked, match='market data stale'):  # the refusal of 09:41~09:48: two reads 2 s apart
        LiveOrderGuard(A, tmp_path / 'old').reserve('krstockOrderCashBuy', FIELDS, now=NOW,
                                                    **collect_snapshots(SlowQuotes(['11:00:05']), A, NOW, sleep=lambda _: None))
    previous = quote_before_advance(reader, '114800', sleep=waits.append)
    assert previous['data']['Output_0']['hoga_bsop_hour'] == '10:59:56' and waits == [2, 2, 2]
    snapshots = collect_snapshots(reader, A, NOW, sleep=waits.append, symbol='114800', previous_quote=previous)
    assert snapshots['previous_quote'] is previous and waits == [2, 2, 2]  # no second wait
    assert LiveOrderGuard(A, tmp_path / 'guard').reserve('krstockOrderCashBuy', FIELDS, now=NOW, **snapshots)


def test_a_quote_that_never_moves_or_cannot_be_read_leaves_the_guard_its_own_two_reads():
    waits = []
    assert quote_before_advance(SlowQuotes(['11:00:05']), '114800', sleep=waits.append) is None and sum(waits) == 20
    broken = SimpleNamespace(call_tool=lambda *a: {'status': 'error'})
    assert quote_before_advance(broken, '114800', sleep=waits.append) is None


def test_an_old_previous_quote_is_still_refused(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path / 'runtime'))
    old = SlowQuotes(['10:58:00']).call_tool('get_stock_price', {})
    snapshots = collect_snapshots(SlowQuotes(['11:00:05']), A, NOW, sleep=lambda _: None, symbol='114800', previous_quote=old)
    with pytest.raises(LiveOrderBlocked, match='market data stale'):
        LiveOrderGuard(A, tmp_path / 'guard').reserve('krstockOrderCashBuy', FIELDS, now=NOW, **snapshots)


def test_read_cash_flow_only_reads_complete_deposits_and_withdrawals(monkeypatch):
    from datetime import date
    from nh_live_broker import read_cash_flow

    reader = FakeReader()
    calls = []

    def pages(adapter, operation, fields, block):
        calls.append((adapter, operation, fields, block))
        return {'_pagination_complete': True, 'Output_0': [{'trd_dt': '20261130', 'trd_amt': 100}]}

    monkeypatch.setattr('nh_live_broker._pages', pages)
    deposits, withdrawals = read_cash_flow(reader, A, date(2026, 11, 29), date(2026, 11, 30))
    assert len(deposits) == len(withdrawals) == 1
    assert [entry[2]['act_trd_dtl_cd'] for entry in calls] == ['AA', 'BB']
    assert all(entry[1] == 'commonInquiryDepositWithdrawal' and entry[3] == 'Output_0' for entry in calls)
    assert calls[0][2] == {'act_no': A, 'iqr_tp_cd': '1', 'iqr_sta_dt': '20261129',
                           'iqr_end_dt': '20261130', 'act_trd_dtl_cd': 'AA'}


def test_read_cash_flow_rejects_incomplete_or_non_readonly(monkeypatch):
    from datetime import date
    from nh_live_broker import read_cash_flow

    reader = FakeReader()
    monkeypatch.setattr('nh_live_broker._pages', lambda *_: {'_pagination_complete': False, 'Output_0': []})
    with pytest.raises(ValueError, match='입출금'):
        read_cash_flow(reader, A, date(2026, 11, 29), date(2026, 11, 30))
    reader.server_config = SimpleNamespace(args=['--mode', 'paper'])
    with pytest.raises(LiveOrderBlocked, match='readonly'):
        read_cash_flow(reader, A, date(2026, 11, 29), date(2026, 11, 30))


def test_read_cash_flow_follows_continuation_and_rejects_failed_second_filter(monkeypatch):
    from datetime import date
    from nh_live_broker import read_cash_flow

    monkeypatch.setattr('nh_live_broker.PAGE_GAP', 0)

    class Reader(FakeReader):
        def call_tool(self, tool, args):
            self.calls.append((tool, args))
            kind = args['input']['act_trd_dtl_cd']
            if kind == 'BB':
                return {'status': 'ok', 'data': {'rsp_cd': '99999', 'rsp_msg': '조회 실패'}}
            if 'cts' not in args:
                return {'status': 'ok', 'data': {'rsp_cd': '00218',
                        'rsp_msg': '계속 조회시 다음(연속조회) 버튼을 누르시기 바랍니다.',
                        'Output_0': [{'trd_dt': '20261129', 'trd_amt': 100}],
                        '_nh_pagination': {'complete': False, 'cts': 'cursor', 'cts_flag': 'Y'}}}
            return {'status': 'ok', 'data': {'rsp_cd': '00000', 'rsp_msg': '조회가 완료되었습니다.',
                    'Output_0': [{'trd_dt': '20261130', 'trd_amt': 100}],
                    '_nh_pagination': {'complete': True}}}

    reader = Reader()
    with pytest.raises(LiveOrderBlocked, match='business failure'):
        read_cash_flow(reader, A, date(2026, 11, 29), date(2026, 11, 30))
    assert len(reader.calls) == 3
    assert reader.calls[1][1]['cts'] == 'cursor'


def test_cash_flow_verified_empty_response_is_not_a_request_failure(monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from nh_live_broker import read_cash_flow

    reader = SimpleNamespace(server_name='nhplug_readonly', server_config=SimpleNamespace(args=['--mode', 'readonly']))
    monkeypatch.setattr('nh_live_broker._request', lambda *a, **kw: {'data': {
        'rsp_cd': '13578', 'rsp_msg': '조회할 내역이 없습니다.', 'Output_0': [],
        '_nh_pagination': {'complete': True}}})
    assert read_cash_flow(reader, A, date(2026, 11, 30), date(2026, 11, 30)) == ([], [])


def test_longterm_account_snapshot_reads_only_history_and_balance():
    from nh_live_broker import read_trading_account

    reader = FakeReader()
    snapshot = read_trading_account(reader, A, NOW)
    assert snapshot['history']['_account'] == A
    assert snapshot['history']['_day'] == NOW.strftime('%Y%m%d')
    assert snapshot['history']['_pagination_complete'] is True
    assert snapshot['balance']['_account'] == A
    assert snapshot['balance']['_pagination_complete'] is True
    assert [args.get('operationId', tool) for tool, args in reader.calls] == [
        'krstockInquiryDailyOrderExecution', 'krstockInquiryBalance',
    ]
