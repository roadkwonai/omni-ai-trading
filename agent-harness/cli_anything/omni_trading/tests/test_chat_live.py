from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from cli_anything.omni_trading.core import actions, approval
from cli_anything.omni_trading.core.chat_live import LiveAccess
from cli_anything.omni_trading.core.output import KST, OmniError, Refused

from .test_actions import day
from .test_core import Box


@pytest.fixture
def live(day, monkeypatch):
    nh, _ = day
    monkeypatch.setattr(actions, 'live_held', lambda *args: {'069500': 3})
    monkeypatch.setattr(actions, 'clock', lambda: datetime.now(KST).replace(hour=10, minute=0))
    monkeypatch.setattr(actions, 'live_unresolved', lambda root: [])
    monkeypatch.setattr(actions, 'no_loss_latch', lambda root: None)
    return LiveAccess(frozenset({'live-1'}), nh)


def test_live_plan_needs_separate_approval_and_does_not_file_requests(live):
    made = live.plan('guild:channel:owner', 'message-1', 'live-1', '069500', 'sell', qty=2)
    assert '별도 CLI 승인 코드' in made['text'] and 'live-1' in made['text'] and '2주' in made['text']
    assert not (live.root / 'live-exit-requests-live-1.json').exists()
    with pytest.raises(OmniError) as refused:
        approval.apply(live.root, made['plan_id'])
    assert refused.value.code == 3
    assert not (live.root / 'live-exit-requests-live-1.json').exists()
    box = Box()
    approval.approve(live.root, made['plan_id'], box)
    assert not (live.root / 'live-exit-requests-live-1.json').exists()
    applied = approval.apply(live.root, made['plan_id'], box.code, sender=box)
    assert applied['filed'] and (live.root / 'live-exit-requests-live-1.json').exists()


def test_owner_and_allowlist_are_enforced(live):
    with pytest.raises(Refused):
        live.plan('owner', 'unallowed', 'live-2', '069500', 'sell', qty=1)
    result = live.plan('owner', 'allowed', 'live-1', '069500', 'sell', qty=1)
    with pytest.raises(Refused):
        live.status('other', result['plan_id'])
    assert live.status('owner', result['plan_id'])['status'] == 'open'


def test_repeated_concurrent_request_does_not_create_or_replace_plan(live):
    def submit(_):
        try:
            return live.plan('owner', 'same', 'live-1', '069500', 'sell', qty=1)
        except Refused:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(submit, range(4)))
    success = [result for result in outcomes if result]
    assert success and len({result['plan_id'] for result in success}) == 1
    first = success[0]
    assert live.plan('owner', 'same', 'live-1', '069500', 'sell', qty=1)['plan_id'] == first['plan_id']
    with pytest.raises(Refused, match='다른 내용'):
        live.plan('owner', 'same', 'live-1', '069500', 'sell', qty=2)
    with pytest.raises(Refused, match='대기 중인 계획'):
        live.plan('owner', 'new', 'live-1', '069500', 'sell', qty=2)
    assert live.status('owner', first['plan_id'])['status'] == 'open'


@pytest.mark.parametrize('bad', [
    {'qty': 0}, {'qty': True}, {'qty': 1, 'amount_krw': 100}, {'all_shares': True, 'qty': 1},
    {'amount_krw': -1}, {},
])
def test_invalid_size_is_rejected(live, bad):
    with pytest.raises(Refused):
        live.plan('owner', 'bad', 'live-1', '069500', 'sell', **bad)


def test_stopped_mirror_and_pending_orders_block_without_request(live, monkeypatch):
    monkeypatch.setattr(actions, 'service_up', lambda *args: (_ for _ in ()).throw(Refused('미러 정지')))
    with pytest.raises(Refused, match='미러 정지'):
        live.plan('owner', 'stopped', 'live-1', '069500', 'sell', qty=1)
    assert not (live.root / 'live-exit-requests-live-1.json').exists()


def test_buy_halt_pending_and_daily_loss_block_before_plan(live, monkeypatch):
    import src.live.halt as halt

    monkeypatch.setattr(halt, 'halt_flag_set', lambda broker: True)
    with pytest.raises(Refused, match='중단'):
        live.plan('owner', 'halt', 'live-1', '069500', 'buy', qty=1)
    monkeypatch.setattr(halt, 'halt_flag_set', lambda broker: False)
    monkeypatch.setattr(actions, 'live_unresolved', lambda root: 1)
    with pytest.raises(Refused, match='미확인 주문'):
        live.plan('owner', 'pending', 'live-1', '069500', 'buy', qty=1)
    monkeypatch.setattr(actions, 'live_unresolved', lambda root: 0)
    monkeypatch.setattr(actions, 'no_loss_latch', lambda root: (_ for _ in ()).throw(Refused('하루 손실 정지')))
    with pytest.raises(Refused, match='하루 손실'):
        live.plan('owner', 'loss', 'live-1', '069500', 'buy', qty=1)
    assert not (live.root / 'live-manual-buys-live-1.json').exists()


def test_failed_reservation_is_not_automatically_reissued(live, monkeypatch):
    monkeypatch.setattr(approval, 'plan_action', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('failure')))
    with pytest.raises(RuntimeError):
        live.plan('owner', 'uncertain', 'live-1', '069500', 'sell', qty=1)
    with pytest.raises(Refused, match='처리 결과'):
        live.plan('owner', 'uncertain', 'live-1', '069500', 'sell', qty=1)
