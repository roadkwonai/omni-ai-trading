"""Create owner-bound live plans through the existing CLI approval ledger."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import approval
from .output import KST, Refused, clean

ACCOUNT = re.compile(r'live-[1-9][0-9]{0,3}\Z')
IDENTITY = re.compile(r'[A-Za-z0-9:_-]{1,128}\Z')


class LiveAccess:
    def __init__(self, accounts: frozenset[str], root=None):
        if not accounts or any(not isinstance(key, str) or not ACCOUNT.fullmatch(key) for key in accounts):
            raise Refused('허용할 실계좌 키를 확인하세요.', code=2)
        self.accounts = frozenset(accounts)
        if root is None:
            from ..utils.omni_backend import nhplug
            root = nhplug()
        self.root = Path(root)

    @staticmethod
    def _identity(value):
        if not isinstance(value, str) or not IDENTITY.fullmatch(value):
            raise Refused('요청자 또는 요청 식별자가 올바르지 않습니다.', code=2)

    @staticmethod
    def _schema(db):
        db.execute('CREATE TABLE IF NOT EXISTS chat_live_requests '
                   '(actor TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, '
                   'plan_id TEXT UNIQUE, state TEXT NOT NULL, PRIMARY KEY(actor, request_id))')

    def plan(self, actor, request_id, account, symbol, side, *, qty=None, amount_krw=None, all_shares=False):
        self._identity(actor)
        self._identity(request_id)
        if not isinstance(account, str) or account not in self.accounts:
            raise Refused('허용된 실계좌를 지정하세요.', code=2)
        from etf_universe import is_code
        if not isinstance(symbol, str) or not is_code(symbol):
            raise Refused('종목코드는 6자리입니다.', code=2)
        if side not in ('buy', 'sell') or type(all_shares) is not bool or (all_shares and side != 'sell'):
            raise Refused('매수·매도 구분이 올바르지 않습니다.', code=2)
        if sum((qty is not None, amount_krw is not None, all_shares)) != 1:
            raise Refused('수량·금액·전량 중 하나를 지정하세요.', code=2)
        if qty is not None and (type(qty) is not int or not 1 <= qty <= 1_000_000):
            raise Refused('수량은 1~1,000,000주입니다.', code=2)
        if amount_krw is not None and (type(amount_krw) is not int or not 1 <= amount_krw <= 1_000_000_000):
            raise Refused('금액은 1~1,000,000,000원입니다.', code=2)
        from datetime import datetime
        size = {'amount_krw': amount_krw, 'day': datetime.now(KST).date().isoformat()} if amount_krw is not None else qty
        request = {'account': account, 'code': symbol, 'side': side, 'qty': size, 'all': all_shares}
        fingerprint = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        with approval.store(self.root) as db:
            self._schema(db)
            old = db.execute('SELECT fingerprint,plan_id,state FROM chat_live_requests WHERE actor=? AND request_id=?',
                             (actor, request_id)).fetchone()
            if old:
                if old[0] != fingerprint:
                    raise Refused('같은 요청 ID에 다른 내용이 들어왔습니다.')
                if old[2] != 'ready':
                    raise Refused('이 요청의 처리 결과를 확인할 수 없습니다. 기존 계획을 확인하세요.', code=5)
                plan_id = old[1]
            else:
                db.execute('INSERT INTO chat_live_requests VALUES (?,?,?,NULL,?)', (actor, request_id, fingerprint, 'creating'))
                plan_id = None
        if plan_id:
            return self.status(actor, plan_id)
        try:
            result = approval.plan_action(self.root, f'live_{side}', 'Discord 사용자 매매 계획 요청',
                                          account=account, code=symbol, qty=size, replace=False)
        except Exception:
            with approval.store(self.root) as db:
                db.execute("UPDATE chat_live_requests SET state='failed' WHERE actor=? AND request_id=?",
                           (actor, request_id))
            raise
        with approval.store(self.root) as db:
            db.execute("UPDATE chat_live_requests SET state='ready',plan_id=? WHERE actor=? AND request_id=?",
                       (result['plan'], actor, request_id))
        return self._display(result)

    def status(self, actor, plan_id):
        self._identity(actor)
        if not isinstance(plan_id, str) or not re.fullmatch(r'[a-f0-9]{8}', plan_id):
            raise Refused('계획 번호가 올바르지 않습니다.', code=2)
        with approval.store(self.root) as db:
            self._schema(db)
            owner = db.execute("SELECT 1 FROM chat_live_requests WHERE actor=? AND plan_id=? AND state='ready'",
                               (actor, plan_id)).fetchone()
            if not owner:
                raise Refused('이 대화의 실계좌 계획을 찾지 못했습니다.', code=5)
            result = approval.view(plan_id, *approval.get(db, plan_id))
        return self._display(result)

    @staticmethod
    def _display(plan):
        changes = '\n'.join(f"{part['setting']} · {part['before']} → {part['after']}" for part in plan['changes'])
        text = (f"실계좌 계획 {plan['plan']} · 상태 {plan['status']} · 만료 {plan['expires']}\n"
                f"{changes}\n계획 단계입니다. 별도 CLI 승인 코드와 적용이 필요합니다. "
                '미러가 요청을 접수한 뒤 주문 보호 조건을 다시 검사합니다.')
        return {'plan_id': plan['plan'], 'status': plan['status'], 'text': clean(text)}
