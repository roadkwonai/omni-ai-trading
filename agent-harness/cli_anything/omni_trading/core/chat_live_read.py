"""Private, bounded summaries of complete NH live-account balance reads."""
from __future__ import annotations

from datetime import datetime
import math
import re

from .output import KST, Refused, clean
from .actions import live_record
from ..utils import omni_backend

ACCOUNT = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,40}\Z')
MAX_HOLDINGS = 12


def _amount(value, *, signed=False):
    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 10**15 or (not signed and value < 0):
        return '확인 불가'
    return f'{value:+,.0f}원' if signed else f'{value:,.0f}원'


def read_live(account: str) -> str:
    """Return a private summary; account identity and pagination are checked by NH's shared reader."""
    if not isinstance(account, str) or not ACCOUNT.fullmatch(account):
        raise Refused('실계좌 키가 올바르지 않습니다.', code=2)
    root = omni_backend.nhplug()
    record = live_record(root, account)
    try:
        from etf_universe import is_code
        from live_fills import record_balance
        from nh_live_broker import orderable_cash, read_linked_balance

        balance, observed = read_linked_balance(omni_backend.readonly(), account, record)
        if (not isinstance(balance, dict) or balance.get('_pagination_complete') is not True
                or not isinstance(balance.get('Output_0'), dict) or not isinstance(balance.get('Output_1'), list)
                or not isinstance(observed, datetime) or observed.tzinfo is None or observed.utcoffset() is None):
            raise ValueError('incomplete balance')
        summary, holdings = balance['Output_0'], balance['Output_1']
        active = []
        for row in holdings:
            if not isinstance(row, dict):
                raise ValueError('invalid holding')
            qty = row.get('rsdl_qty')
            if type(qty) is not int or not 0 <= qty <= 10**9:
                raise ValueError('invalid quantity')
            if qty == 0:
                continue
            code = row.get('iem_cd')
            if not is_code(code):
                raise ValueError('invalid symbol')
            active.append((code, qty, row))
        if active and summary.get('tot_aet_amt') == 0:
            raise ValueError('zero total with holdings')
        lines = [f'실계좌 {clean(account)} · 증권사 조회 {observed.astimezone(KST):%Y-%m-%d %H:%M:%S} KST',
                 f"총자산 {_amount(summary.get('tot_aet_amt'))} · 주문가능금액 {_amount(orderable_cash(summary))}"]
        for code, qty, row in active[:MAX_HOLDINGS]:
            name = row.get('iem_nm')
            name = clean(name) if isinstance(name, str) else ''
            name = ''.join(ch if ch.isalnum() or ch in ' .·()-' else ' ' for ch in name).strip()[:40]
            label = f'{name} ({code})' if name else code
            lines.append(f"{label} · {qty:,}주 · 현재가 {_amount(row.get('now_pr'))} · 평가손익 {_amount(row.get('eal_pls_amt'), signed=True)}")
        if not active:
            lines.append('보유 종목 없음')
        elif len(active) > MAX_HOLDINGS:
            lines.append(f'그 밖의 보유 {len(active) - MAX_HOLDINGS}종목은 CLI에서 확인')
        record_balance(root, account, balance, observed.astimezone(KST), every=0)
        return '\n'.join(lines)
    except Exception as exc:
        raise Refused(f'실계좌 잔고를 조회하지 못했습니다({type(exc).__name__}).', code=6) from None
