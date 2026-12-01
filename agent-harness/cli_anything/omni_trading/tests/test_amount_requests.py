import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event, current_thread

import pytest

from cli_anything.omni_trading.core import actions, approval
from cli_anything.omni_trading.core.output import KST, Refused

from .test_actions import day, go, held
from .test_core import Box
from .test_more import run


def amount(value=30_000):
    return {'amount_krw': value, 'day': datetime.now(KST).date().isoformat()}


def enable_paper(nh):
    path = nh / 'shared-etf-paper/account-state.json'
    state = json.loads(path.read_text())
    state['manual_amount_supported'] = True
    path.write_text(json.dumps(state))


def enable_live(nh, *, age=0, buy=True, sell=True):
    event = {'time': (datetime.now(KST) - timedelta(minutes=age)).isoformat(), 'account': 'live-1',
             'manual_buy_amount_supported': buy, 'manual_sell_amount_supported': sell}
    (nh / 'live-follow.jsonl').write_text(json.dumps(event) + '\n')


def test_paper_amount_requests_require_support_and_use_existing_runner(day):
    from nh_paper_isolated import exit_requests, manual_buys

    nh, _ = day
    with pytest.raises(Refused, match='금액 매매 지원'):
        approval.plan_action(nh, 'paper_buy', '시험', code='069500', qty=amount())
    enable_paper(nh)
    go(nh, 'paper_buy', code='069500', qty=amount())
    assert manual_buys(nh / 'shared-etf-paper') == {'069500': amount()}
    go(nh, 'request_cancel', where='paper', code='069500')
    go(nh, 'paper_sell', code='069500', qty=amount())
    assert exit_requests(nh / 'shared-etf-paper', {'069500'}) == {'069500': amount()}
    go(nh, 'request_cancel', where='paper', code='069500')
    assert not exit_requests(nh / 'shared-etf-paper', {'069500'})


def test_amount_plan_rechecks_support_and_holdings_before_apply(day):
    nh, _ = day
    enable_paper(nh)
    made, box = approval.plan_action(nh, 'paper_sell', '시험', code='069500', qty=amount()), Box()
    approval.approve(nh, made['plan'], box)
    held(nh, 5)
    enable_paper(nh)
    with pytest.raises(Refused, match='상황이 바뀌었'):
        approval.apply(nh, made['plan'], box.code)
    assert not (nh / 'shared-etf-paper/exit-requests.json').exists()


def test_live_amount_uses_fresh_capability_and_order_limit(day, monkeypatch):
    from nh_live_follow import exit_requests, manual_buy_requests

    nh, _ = day
    monkeypatch.setattr(actions, 'live_held', lambda *args: {'069500': 3})
    enable_live(nh, age=6)
    with pytest.raises(Refused, match='금액 매매 지원'):
        approval.plan_action(nh, 'live_sell', '시험', account='live-1', code='069500', qty=amount())
    enable_live(nh)
    go(nh, 'live_sell', account='live-1', code='069500', qty=amount())
    assert exit_requests(nh, 'live-1') == {'069500': amount()}
    go(nh, 'request_cancel', where='live-1', code='069500')
    at = datetime.now(KST).replace(hour=10, minute=0)
    monkeypatch.setattr(actions, 'clock', lambda: at)
    import engine_compare
    monkeypatch.setattr(engine_compare, 'latest_follow', lambda root: {'live-1': {
        'time': actions.clock().isoformat(), 'manual_buy_amount_supported': True}})
    monkeypatch.setattr(actions, 'no_loss_latch', lambda nh: None)
    monkeypatch.setattr(actions, 'live_unresolved', lambda nh: [])
    with pytest.raises(Refused, match='이하여야'):
        approval.plan_action(nh, 'live_buy', '시험', account='live-1', code='069500', qty=amount(1_000_001))
    go(nh, 'live_buy', account='live-1', code='069500', qty=amount())
    assert manual_buy_requests(nh, 'live-1') == {'069500': amount()}


def test_cli_rejects_missing_and_conflicting_sizes(day):
    for args in [('--qty', '1', '--amount-krw', '10000'), ('--all', '--amount-krw', '10000'), ()]:
        code, _ = run('trade', 'paper-sell', '069500', *args, '--reason', '시험')
        assert code == 2


def test_amount_plan_refuses_stale_runner_support_before_consuming_approval(day):
    nh, _ = day
    enable_paper(nh)
    made = approval.plan_action(nh, 'paper_buy', '시험', code='069500', qty=amount())
    box = Box()
    approval.approve(nh, made['plan'], box)
    state_path = nh / 'shared-etf-paper/account-state.json'
    state = json.loads(state_path.read_text())
    state.pop('manual_amount_supported')
    state_path.write_text(json.dumps(state))
    with pytest.raises(Refused, match='금액 매매 지원'):
        approval.apply(nh, made['plan'], box.code)
    assert not (nh / 'shared-etf-paper/manual-buys.json').exists()
    enable_paper(nh)
    result = approval.apply(nh, made['plan'], box.code, sender=box)
    assert result['filed'] is True


def test_amount_from_another_day_is_never_filed(day):
    nh, _ = day
    enable_paper(nh)
    yesterday = (datetime.now(KST) - timedelta(days=1)).date().isoformat()
    with pytest.raises(Refused, match='오늘의 유효한'):
        approval.plan_action(nh, 'paper_buy', '시험', code='069500', qty={'amount_krw': 30_000, 'day': yesterday})
    assert not (nh / 'shared-etf-paper/manual-buys.json').exists()


def test_live_amount_plan_rechecks_reduced_order_limit_before_approval_use(day, monkeypatch):
    from .conftest import account, write

    nh, _ = day
    now = datetime.now(KST).replace(hour=10, minute=0)
    monkeypatch.setattr(actions, 'clock', lambda: now)
    monkeypatch.setattr(actions, 'live_held', lambda *args: {'069500': 3})
    monkeypatch.setattr(actions, 'no_loss_latch', lambda root: None)
    monkeypatch.setattr(actions, 'live_unresolved', lambda root: [])
    import engine_compare
    monkeypatch.setattr(engine_compare, 'latest_follow', lambda root: {'live-1': {
        'time': now.isoformat(), 'manual_buy_amount_supported': True}})
    made = approval.plan_action(nh, 'live_buy', '시험', account='live-1', code='069500', qty=amount(100_000))
    box = Box()
    approval.approve(nh, made['plan'], box)
    write(nh, {'paper-shared': account(False), 'live-1': account(limits={'order_max_krw': 50_000})})
    with pytest.raises(Refused, match='이하여야'):
        approval.apply(nh, made['plan'], box.code)
    assert not (nh / 'live-manual-buys-live-1.json').exists()


def test_cli_and_dashboard_keep_concurrent_live_amount_requests(day, monkeypatch):
    import app
    import nh_live_follow

    nh, _ = day
    path = nh_live_follow.manual_buy_path(nh, 'live-1')
    first_writing, second_started, release = Event(), Event(), Event()
    write = nh_live_follow.write_request_file

    def delayed_write(path, requests):
        if current_thread().name.startswith('cli-request'):
            first_writing.set()
            assert release.wait(5)
        write(path, requests)

    def dashboard():
        second_started.set()
        app.request_live_buy(nh, 'live-1', '000660', {'amount_krw': 50_000})

    monkeypatch.setattr(nh_live_follow, 'write_request_file', delayed_write)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='cli-request') as cli, \
         ThreadPoolExecutor(max_workers=1, thread_name_prefix='dashboard-request') as ui:
        first = cli.submit(actions.rewrite, path, lambda: {'005930': amount()})
        assert first_writing.wait(5)
        second = ui.submit(dashboard)
        assert second_started.wait(5)
        try:
            second_done = Event()
            second.add_done_callback(lambda _: second_done.set())
            second_done.wait(0.2)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert set(nh_live_follow.manual_buy_requests(nh, 'live-1')) == {'005930', '000660'}


def test_cancel_does_not_delete_request_changed_during_approval(day, monkeypatch):
    from nh_live_follow import write_request_file

    nh, _ = day
    path = nh / 'shared-etf-paper/manual-buys.json'
    old, new = amount(30_000), amount(50_000)
    write_request_file(path, {'069500': old})
    made = approval.plan_action(nh, 'request_cancel', '시험', where='paper', code='069500')
    box = Box()
    approval.approve(nh, made['plan'], box)
    check = approval.check_code

    def changed(nh, pid, code):
        check(nh, pid, code)
        write_request_file(path, {'069500': new})

    monkeypatch.setattr(approval, 'check_code', changed)
    with pytest.raises(Refused):
        approval.apply(nh, made['plan'], box.code)
    assert json.loads(path.read_text()) == {'069500': new}


def test_dashboard_cancel_refuses_claim_and_preserves_new_requests(day):
    import app
    from nh_live_follow import exit_request_path, exit_requests, write_request_file

    nh, _ = day
    path = exit_request_path(nh, 'live-1')
    write_request_file(path, {'005930': 1})
    path.rename(path.with_name(path.name + '.claim'))
    assert app.cancel_live_exit(nh, 'live-1', {'005930': 1}) is False
    assert path.with_name(path.name + '.claim').exists()
    path.with_name(path.name + '.claim').unlink()
    write_request_file(path, {'005930': 1, '000660': 2})
    assert app.cancel_live_exit(nh, 'live-1', {'005930': 1}) is True
    assert exit_requests(nh, 'live-1') == {'000660': 2}


def test_dashboard_can_create_request_directory(tmp_path):
    import app
    from nh_live_follow import manual_buy_requests

    import accounts

    root = tmp_path / 'missing' / 'nhplug'
    linked = [{'acct_no': '00000000001', 'acct_type': '01'}]
    accounts.register_live(linked, accounts.digest(linked[0]['acct_no']), '요청 디렉터리', root / 'accounts.json')
    assert not (root / '.manual-locks').exists()
    app.request_live_buy(root, 'live-1', '005930', 2)
    assert manual_buy_requests(root, 'live-1') == {'005930': 2}
