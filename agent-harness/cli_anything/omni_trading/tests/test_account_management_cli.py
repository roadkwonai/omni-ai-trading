import json

from click.testing import CliRunner
import pytest

from cli_anything.omni_trading.core import approval
from cli_anything.omni_trading.omni_trading_cli import cli
from cli_anything.omni_trading.utils import omni_backend as backend


def test_cli_register_plan_reports_mask_without_exposing_number(tmp_path, monkeypatch):
    import accounts
    import nh_live_broker

    number = '00000000001'
    monkeypatch.setattr(backend, 'nhplug', lambda: tmp_path)
    monkeypatch.setattr(backend, 'readonly', lambda: object())
    monkeypatch.setattr(nh_live_broker, 'read_linked_accounts', lambda _: [{'acct_no': number, 'acct_type': '01'}])
    mask = accounts.mask(number)
    runner = CliRunner()
    found = runner.invoke(cli, ['--json', 'account', 'discover'])
    assert found.exit_code == 0, found.output
    assert mask in found.output and number not in found.output
    plan = runner.invoke(cli, ['--json', 'account', 'add', mask, '--name', '조회용', '--reason', '계좌 확인'])
    assert plan.exit_code == 0 and number not in plan.output, plan.output
    assert not (tmp_path / 'accounts.json').exists()
    payload = json.loads(plan.output)['data']
    assert payload['level'] == 'H'
    pid = payload['plan']
    monkeypatch.setattr(approval, 'in_market', lambda _: False)
    monkeypatch.setattr(approval, 'check_code', lambda *args: None)
    assert approval.apply(tmp_path, pid, code='fixture')['account'] == 'live-1'
    assert accounts.load(tmp_path / 'accounts.json')['live-1']['live_orders'] is False


def test_cli_stale_rename_is_refused_before_approval_code(tmp_path, monkeypatch):
    import accounts
    from cli_anything.omni_trading.core.output import Refused

    linked = [{'acct_no': '00000000001', 'acct_type': '01'}]
    path = tmp_path / 'accounts.json'
    key = accounts.register_live(linked, accounts.digest(linked[0]['acct_no']), '처음', path)
    plan = approval.plan_action(tmp_path, 'account_rename', '이름 수정', account=key, name='CLI 이름')
    accounts.rename_live(key, '다른 화면 이름', path)
    monkeypatch.setattr(approval, 'check_code', lambda *args: pytest.fail('a stale plan must not consume the code'))
    with pytest.raises(Refused, match='계좌가 변경'):
        approval.apply(tmp_path, plan['plan'], code='fixture')
    assert accounts.load(path)[key]['label'] == '다른 화면 이름'


def test_cli_disconnect_checks_phrase_before_touching_nh(tmp_path, monkeypatch):
    import accounts
    import nh_live_broker
    from cli_anything.omni_trading.core.output import OmniError

    linked = [{'acct_no': '00000000001', 'acct_type': '01'}]
    path = tmp_path / 'accounts.json'
    key = accounts.register_live(linked, accounts.digest(linked[0]['acct_no']), '해제할 계좌', path)
    monkeypatch.setattr(backend, 'readonly', lambda: object())
    monkeypatch.setattr(nh_live_broker, 'read_linked_accounts', lambda _: linked)
    confirmed = []
    monkeypatch.setattr(nh_live_broker, 'verify_linked_disconnect', lambda *args: confirmed.append(True))
    monkeypatch.setattr(approval, 'in_market', lambda _: False)
    validated = []
    monkeypatch.setattr(approval, 'check_code', lambda *args: validated.append(True))
    plan = approval.plan_action(tmp_path, 'account_disconnect', '조회 종료', account=key)
    with pytest.raises(OmniError, match='확인 문구'):
        approval.apply(tmp_path, plan['plan'], code='fixture')
    assert key in accounts.load(path) and not confirmed and not validated
    result = approval.apply(tmp_path, plan['plan'], code='fixture', phrase=f'연결 해제 {key}', sender=lambda _: True)
    assert result['status'] == 'applied'
    assert key not in accounts.load(path) and confirmed == [True]
    assert accounts.load(path, include_archived=True)[key]['archived_at']


def test_cli_replace_binds_new_account_and_archives_old(tmp_path, monkeypatch):
    import accounts
    import nh_live_broker

    linked = [{'acct_no': f'{n:011d}', 'acct_type': '01'} for n in (1, 2)]
    path = tmp_path / 'accounts.json'
    key = accounts.register_live(linked, accounts.digest(linked[0]['acct_no']), '기존 계좌', path)
    monkeypatch.setattr(backend, 'readonly', lambda: object())
    monkeypatch.setattr(nh_live_broker, 'read_linked_accounts', lambda _: linked)
    monkeypatch.setattr(nh_live_broker, 'verify_linked_disconnect', lambda *args: None)
    monkeypatch.setattr(approval, 'in_market', lambda _: False)
    monkeypatch.setattr(approval, 'check_code', lambda *args: None)
    plan = approval.plan_action(tmp_path, 'account_replace', '조회 연결 교체', account=key,
                                nh_account=accounts.mask(linked[1]['acct_no']), name='새 계좌')
    result = approval.apply(tmp_path, plan['plan'], code='fixture', phrase=f'계좌 교체 {key}', sender=lambda _: True)
    new = result['account']
    records = accounts.load(path, include_archived=True)
    assert records[key]['archived_at'] and new != key
    assert records[new]['hash'] == accounts.digest(linked[1]['acct_no'])
    assert not records[new]['auto'] and not records[new]['live_orders']
