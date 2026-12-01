"""Plan and apply the same live-account changes offered in the dashboard."""
from __future__ import annotations

import hashlib
import json
import re

from ..utils import omni_backend as backend
from .output import Refused

MASK = re.compile(r'[0-9]{3}-[0-9]{2}-\*{4}[0-9]{2}')


def _linked():
    from nh_live_broker import read_linked_accounts

    try:
        adapter = backend.readonly()
        return adapter, read_linked_accounts(adapter)
    except Exception:
        raise Refused('NH 연결 계좌를 확인하지 못했습니다. 연결 설정을 확인하고 다시 시도하세요.', code=6) from None


def discover(nh):
    import accounts

    _, linked = _linked()
    records = accounts.stored(nh / 'accounts.json')
    available = accounts.available_live_accounts(linked, records)
    archived = {record.get('hash'): key for key, record in records.items()
                if record.get('kind') == 'live' and record.get('archived_at')}
    return {'candidates': [{'nh_account': mask, 'reconnects': archived.get(fingerprint)}
                           for fingerprint, mask in available.items()]}


def _confirmed_record(records, args):
    import accounts

    key = args['account']
    record = records.get(key)
    if not record or record.get('kind') != 'live' or record.get('archived_at') or accounts.problems(record):
        raise Refused('활성 실계좌를 찾을 수 없습니다. omni account list에서 확인하세요.')
    stamp = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    private = args.setdefault('hash', {})
    if private.setdefault('record', stamp) != stamp:
        raise Refused('계획을 만든 뒤 계좌가 변경됐습니다. 다시 계획하세요.')
    return record


def _candidate(records, args, linked=None):
    import accounts

    mask = args['nh_account']
    if not MASK.fullmatch(mask):
        raise Refused('omni account discover에 표시되는 가린 번호를 따옴표로 감싸서 입력하세요.', code=2)
    private = args.setdefault('hash', {})
    if linked is None and 'nh' not in private:
        _, linked = _linked()
    if linked is not None:
        available = accounts.available_live_accounts(linked, records)
        matches = [fingerprint for fingerprint, masked in available.items() if masked == mask]
        if len(matches) != 1:
            raise Refused('가린 번호가 일치하는 후보가 없거나 여러 개입니다. 계좌를 다시 조회하거나 대시보드에서 확인하세요.')
        if private.setdefault('nh', matches[0]) != matches[0]:
            raise Refused('계획의 NH 계좌와 현재 조회된 계좌가 달라졌습니다. 다시 계획하세요.')
    if any(not r.get('archived_at') and r.get('hash') == private['nh'] for r in records.values()):
        raise Refused('이미 Omni에 연결된 NH 계좌입니다.')
    return private['nh']


def _name(args):
    import accounts

    try:
        return accounts.live_label(args['name'])
    except ValueError as exc:
        raise Refused(str(exc), code=2) from exc


def prepare(operation):
    def plan(nh, args):
        import accounts

        records = accounts.stored(nh / 'accounts.json')
        record = None if operation == 'add' else _confirmed_record(records, args)
        name = None if operation == 'disconnect' else _name(args)
        if operation == 'rename':
            if name == record.get('label'):
                raise Refused('현재 표시 이름과 같습니다.')
            return [['표시 이름', record.get('label'), name]], [args['account']]
        if record:
            try:
                accounts.check_live_disconnect(records, args['account'], record)
            except ValueError as exc:
                raise Refused(str(exc)) from exc
        rows = []
        if operation in ('replace', 'disconnect'):
            rows.append(['현재 연결', f"{args['account']} · {record.get('label') or args['account']}", '연결 해제 · 조회 기록 보관'])
        if operation in ('add', 'replace'):
            candidate = _candidate(records, args)
            archived = next((key for key, rec in records.items() if rec.get('hash') == candidate and rec.get('archived_at')), None)
            rows.append(['NH 연결', f"{args['nh_account']} · {archived or '미등록'}", f'{name} · 읽기 전용'])
        return rows, [args['account']] if record else ['NH 실계좌 조회 연결']
    return plan


def run(operation):
    def apply(nh, args):
        import accounts
        from nh_live_broker import LiveOrderBlocked, verify_linked_disconnect

        path = nh / 'accounts.json'
        records = accounts.stored(path)
        expected = None if operation == 'add' else _confirmed_record(records, args)
        account = args.get('account')
        who = args['who']
        try:
            if operation == 'rename':
                accounts.rename_live(account, _name(args), path, expected=expected, who=who)
            else:
                adapter, linked = _linked()

                def verify(record):
                    verify_linked_disconnect(adapter, nh, account, record, linked)

                if operation == 'disconnect':
                    accounts.disconnect_live(account, path, expected=expected, verify=verify, who=who)
                else:
                    candidate = _candidate(records, args, linked)
                    if operation == 'replace':
                        account = accounts.replace_live(account, linked, candidate, _name(args), path,
                                                        expected=expected, verify=verify, who=who)
                    else:
                        account = accounts.register_live(linked, candidate, _name(args), path, who=who, require_available=True)
        except BlockingIOError:
            raise Refused('실행기가 계좌 주문을 확인 중입니다. 잠시 뒤 다시 시도해 주세요.') from None
        except LiveOrderBlocked:
            raise Refused('NH에서 잔고와 주문 상태를 확인하지 못해 변경할 수 없습니다.', code=6) from None
        except ValueError as exc:
            raise Refused(str(exc)) from exc
        return {'account': account}
    return apply
