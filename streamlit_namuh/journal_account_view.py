"""Account balance and realized-result summaries beside a daily trading journal."""
from pathlib import Path

import streamlit as st

import journal_account_summary as summary
from report_figures import color_report_moves


def _amount(value, signed=False):
    return '기록 없음' if value is None else f"{value:{'+' if signed else ''},.0f}원"


def _percent(value):
    return '기록 없음' if value is None else f'{value:+.2f}%'


def _streak(value):
    if not value:
        return '연속 수익·손실 확인 없음'
    return f"{value['days']}거래일 연속 {value['direction']} · {_amount(value['profit'], signed=True)}"


def _results(info):
    st.markdown(color_report_moves(f"원금 기준 전체 손익 **{_amount(info['overall'], signed=True)}** · {_percent(info['overall_pct'])}"))
    st.markdown(color_report_moves(f"당일 실현손익 **{_amount(info['realized'], signed=True)}** · 매수 대비 {_percent(info['realized_pct'])}"))
    if info['valuation'] is not None:
        st.caption(color_report_moves(f"보유 평가손익 {_amount(info['valuation'], signed=True)} · 매입 대비 {_percent(info['valuation_pct'])}"))


def live_cards(items):
    for row, info in items:
        with st.container(border=True):
            st.markdown(f"**{row['label']} · 잔고**")
            st.markdown(f"### {_amount(info['assets'])}")
            if row['stamp']:
                st.caption(f"계좌 전체의 마지막 저장 기록 · {row['stamp']:%Y-%m-%d %H:%M} KST")
            else:
                st.caption('선택한 거래일의 잔고 기록이 없습니다.')
            _results(info)


def render(record, *, runtime: Path, db: Path):
    data = summary.collect(record, runtime=runtime, db=db)
    st.markdown('#### 계좌 잔고와 매매 손익')
    groups = [('실계좌 합계', 'real'), ('공유 모의계좌', 'paper'), ('장기투자 가상계좌', 'virtual')]
    available = [(label, data['scopes'][key]) for label, key in groups if data['scopes'][key]['expected']]
    if not available:
        st.caption('이 날짜의 계좌 기록이 없습니다.')
        return
    columns = st.columns(len(available))
    for column, (label, info) in zip(columns, available):
        with column, st.container(border=True):
            st.markdown(f'**{label}**')
            st.metric('총 계좌 잔고', _amount(info['assets']))
            if not info['complete']:
                st.caption(f"기록된 계좌 {info['found']} / {info['expected']}")
            _results(info)
            st.caption(color_report_moves(_streak(info['streak'])))
    st.caption('잔고는 선택 날짜의 마지막 저장 기록이며 계좌별 확인 시각이 다를 수 있습니다. 실현손익은 체결가 기준이며 수수료·세금은 미반영입니다. 매수 대비 수익률은 당일 실현손익 ÷ 당일 매수금액입니다.')
    st.caption('원금 기준 전체 손익은 총자산 − 해당 잔고 기록 시점에 저장된 원금입니다. 장기 가상계좌는 초기 1억 원과 적립 누계가 기준입니다.')
    with st.expander('계좌별 잔고 기록 시각', icon=':material/schedule:'):
        for row in data['rows']:
            stamp = row['stamp']
            when = stamp.strftime('%Y-%m-%d %H:%M KST') if hasattr(stamp, 'hour') else stamp.strftime('%Y-%m-%d 마감') if stamp else '해당 날짜 기록 없음'
            st.write(f"{row['label']} · {_amount(row['assets'])} · {when}")
    st.caption('연속 손익은 계좌 범위가 같은 일지의 일별 실현손익 기준이며 기록이 없거나 0원이면 멈춥니다.')
