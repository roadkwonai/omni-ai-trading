"""Show verified broker order remainders and let the user queue a cancellation."""
from datetime import datetime
import math
from zoneinfo import ZoneInfo

import streamlit as st

from paper_balance_display import MAX_AGE_SECONDS as SNAPSHOT_MAX_AGE

KST = ZoneInfo("Asia/Seoul")


def pending_orders_view(snapshot, now, *, cancel_account=None, cancel_binding=None):
    snapshot = snapshot or {}
    orders = snapshot.get('orders')
    stamp = snapshot.get('orders_confirmed_at') or snapshot.get('confirmed_at') or snapshot.get('time')
    today = now.astimezone(KST).date()
    if cancel_account is not None:
        show_revision_history(cancel_account, today.strftime('%Y%m%d'))
    if orders is None or any(
        not isinstance(at, datetime) or at.utcoffset() is None or at.astimezone(KST).date() != today or at > now
        for at in (snapshot.get('time', stamp), stamp)
    ):
        st.caption('체결 대기 주문 확인 불가. 계좌 현황을 새로고침하세요.')
        return
    pending = []
    unknown = 0
    for row in orders:
        quantity = row.get('미체결수량')
        if (type(quantity) not in (int, float) or not math.isfinite(quantity)
                or quantity < 0 or int(quantity) != quantity):
            unknown += 1
        elif quantity > 0:
            pending.append(row)
    stale = (now - stamp).total_seconds() > SNAPSHOT_MAX_AGE
    heading = '체결 대기 확인' if unknown else '체결 대기 주문'
    st.markdown(f'{heading} {len(pending)}건' + (' · 마지막 확인 기준' if stale else ''))
    st.caption(f'증권사 주문 마지막 확인 {stamp.astimezone(KST):%m/%d %H:%M:%S} KST')
    if stale:
        st.warning('오래된 주문 조회 결과입니다. 현재 주문 상태를 다시 확인하세요.')
    if unknown:
        st.warning(f'미체결 수량 확인 불가 {unknown}건 · 확인된 잔량만 표시합니다.')
    if not pending:
        if not unknown:
            st.caption('마지막 조회에서 체결 대기 주문이 없었습니다.' if stale else '체결 대기 주문이 없습니다.')
        return
    rows = []
    def won(value):
        return f'{value:,.3f}'.rstrip('0').rstrip('.') + '원'
    for row in pending:
        code, name = row.get('종목코드'), row.get('종목')
        quantity, price = row['미체결수량'], row.get('주문가')
        valid_price = type(price) in (int, float) and math.isfinite(price) and price > 0
        amount = quantity * price if valid_price else None
        rows.append({'종목': f'{name} ({code})' if name and code else name or code or '확인 불가',
                     '구분': row.get('구분') or '확인 불가', '미체결 수량': f'{quantity:,.0f}주',
                     '주문가': won(price) if valid_price else '확인 불가',
                     '대기 금액': won(amount) if amount is not None and math.isfinite(amount) else '확인 불가'})
    st.dataframe(rows, hide_index=True, width='stretch', alt='증권사에서 확인한 체결 대기 주문')
    if not stale and cancel_account is not None:
        pending_cancel_panel(pending, today.strftime('%Y%m%d'), cancel_account, cancel_binding)


def show_revision_history(cancel_account, day):
    from manual_order_cancel import revision_history

    revisions = revision_history(*cancel_account, day)
    if revisions is None:
        st.warning('로컬 정정 기록을 확인하지 못했습니다.')
        return
    if not revisions:
        return
    with st.expander('오늘 정정 요청 기록 · 실행기 원장'):
        st.dataframe([
            {'종목코드': symbol, '원주문 번호': str(original), '정정 후 주문번호': str(child) if child else '',
             '요청 수량': f'{quantity:,}주', '요청 가격': f'{price:,}원',
             '상태': '새 주문 접수' if child else '원주문 대조 중' if state == 'pending' else
                     '새 주문 미제출' if state == 'no_order' else '새 주문번호 확인 불가'}
            for symbol, original, child, state, quantity, price in revisions
        ], hide_index=True, width='stretch', alt='원주문과 정정 후 주문번호')


def pending_cancel_panel(pending, day, cancel_account, cancel_binding):
    from manual_order_cancel import managed, queue, request_type

    root, kind, account = cancel_account
    owned = managed(root, kind, account, day)
    candidates = [row for row in pending if isinstance(row.get('종목코드'), str)
                  and type(row.get('주문번호')) is int and (row['종목코드'], row['주문번호']) in owned]
    if len(candidates) != 1:
        return
    row = candidates[0]
    symbol, number = row['종목코드'], row['주문번호']
    intent = owned[symbol, number]
    pending_action = request_type(root, intent, day, symbol, number)
    if pending_action:
        label = '정정' if pending_action == 'revision' else '취소'
        st.info(f'{label} 요청을 저장했습니다. 처리 결과는 주문 조회에서 확인하세요.')
        return
    original_price = row.get('주문가')
    can_revise = (type(original_price) in (int, float) and math.isfinite(original_price)
                  and 0 < original_price < 2**31 and int(original_price) == original_price)
    with st.popover('미체결 주문 관리' if can_revise else '미체결 취소'):
        st.write(f"{row.get('종목') or symbol} · {row.get('구분') or '구분 확인 불가'} · "
                 f"주문번호 {number} · 확인 잔량 {row['미체결수량']:,.0f}주")
        amend = can_revise and st.radio('요청 유형', ['잔량 취소', '가격·수량 정정'], horizontal=True,
                                       key=f'pending_action_{intent}') == '가격·수량 정정'
        terms = {}
        if amend:
            remainder = min(int(row['미체결수량']), 2**31 - 1)
            quantity = st.number_input('정정 잔량 (주)', min_value=1, max_value=remainder, value=remainder,
                                       key=f'revision_qty_{intent}')
            price = st.number_input('정정 지정가 (원)', min_value=1, max_value=2**31 - 1, value=int(original_price),
                                    key=f'revision_price_{intent}')
            terms = {'quantity': quantity, 'price': price}
            st.caption('원주문 잔량 취소가 확인되면 새 지정가 주문을 냅니다. 주문 순번은 새로 부여되며, '
                       '추가 체결이 생기면 새 주문 수량이 줄 수 있습니다. 한도 초과 등으로 새 주문이 거절될 수 있습니다.')
            button = st.button('정정 요청', key=f'revise_pending_{intent}',
                               disabled=quantity == row['미체결수량'] and price == original_price)
        else:
            st.caption('실행기가 요청을 처리할 때 남아 있는 수량 전부를 취소합니다.')
            st.caption('자동매매가 켜져 있으면 다음 회차에서 같은 종목의 주문을 다시 판단할 수 있습니다.')
            button = st.button('잔량 취소 요청', key=f'cancel_pending_{intent}')
        if not button:
            return
        label = '정정' if amend else '취소'
        try:
            if cancel_binding is None:
                queue(root, kind, account, day, symbol, number, intent, **terms)
            else:
                from manual_requests import live_locked
                key, identity = cancel_binding
                with live_locked(root, key, expected=identity):
                    queue(root, kind, account, day, symbol, number, intent, **terms)
        except (OSError, ValueError):
            st.warning(f'{label} 요청을 저장하지 못했습니다. 새로고침해 계좌와 주문 상태를 확인하세요.')
        else:
            st.success(f'{label} 요청을 저장했습니다. 실행기가 증권사 잔량을 다시 확인해 처리합니다.')
