"""Read-only view of the closing observation research records."""
import sqlite3

import streamlit as st

from closing_swing import ETFS, KEY, VERSION, query, read_report
from closing_swing_replay import LABELS
from sqlite_ro import database_revision

STATUS = {'unknown': '자료 부족', 'blocked': '보류', 'ready': '조건 충족',
          'reference_only': '참고 가격', 'simulated': '가상 체결', 'partial': '부분 체결', 'unfilled': '미체결'}
ROUTES = {'krx_candidate': '정규장 후보', 'krx_entry': '정규장 신규 가정', 'carry': '기존 보유 이월', 'nxt_entry': 'NXT 참고 비교'}


@st.cache_data(max_entries=32)
def load(path, revision, day=None):
    if day is None:
        return query(path, 'SELECT DISTINCT day FROM closing_observations ORDER BY day DESC LIMIT 90', missing_table=True)
    return read_report(path, day)


def row_key(row):
    return tuple(row[key] for key in KEY)


def render(root):
    st.subheader('종가 검증')
    st.caption('주문 없는 연구 기록 · 시각은 한국시간')
    path = root / 'market-research.sqlite3'
    try:
        revision = database_revision(path)
        days = [row['day'] for row in load(path, revision)]
        if not days:
            st.info('저장된 종가 관찰이 없습니다.')
            return
        day = st.selectbox('관찰 거래일', days, key='closing_day')
        rows, outcomes = load(path, revision, day)
    except (OSError, ValueError, sqlite3.Error):
        st.error('연구 원장을 읽을 수 없습니다. 다음 갱신 때 다시 확인합니다.')
        return
    if not rows:
        st.info('이 거래일의 관찰 기록이 없습니다.')
        return
    versions = sorted({row['version'] for row in rows}, key=lambda version: (version != VERSION, version))
    version = st.selectbox('검증 버전', versions, key='closing_version')
    scope = st.segmented_control('종목 유형', ['전체', 'ETF', '개별주'], default='전체', key='closing_scope')
    rows = [row for row in rows if row['version'] == version]
    if scope in ('ETF', '개별주'):
        rows = [row for row in rows if (row['symbol'] in ETFS) == (scope == 'ETF')]
    st.caption(f"최근 평가 {max((row['observed_at'] for row in rows), default='—')} · {len(rows)}건")
    if not rows:
        st.info('이 유형의 관찰 기록이 없습니다.')
        return
    st.dataframe([{'종목': row['symbol'], '회차': row['slot'], '경로': ROUTES[row['route']],
                   '기록': '과거 재현' if row['mode'] == 'replay' else '당일 관찰',
                   '상태': STATUS[row['status']], '선정': '선정' if row['selected'] else '—',
                   '첫 사유': LABELS.get(row['reasons'][0], row['reasons'][0]) if row['reasons'] else '—'} for row in rows],
                 width='stretch', hide_index=True)
    by_key = {row_key(row): row for row in rows}
    key = st.selectbox('판단 근거 상세', list(by_key), key='closing_detail',
                       format_func=lambda key: ' · '.join((by_key[key]['symbol'], by_key[key]['slot'],
                                                           ROUTES[by_key[key]['route']], by_key[key]['mode'])))
    selected = by_key[key]
    st.write(' · '.join(LABELS.get(reason, reason) for reason in selected['reasons']))
    detail = st.expander('자료와 실제 청산 기록', on_change='rerun')
    if detail.open:
        with detail:
            st.json(selected['evidence'])
    comparisons = [item for item in outcomes if row_key(item) == key]
    if comparisons:
        st.dataframe([{'청산 비교 시각': item['exit_slot'], '상태': STATUS[item['status']], '비용 후 손익 (원)': item['net_krw'],
                       '참고 가격 변화 (%)': item['evidence'].get('change_pct')} for item in comparisons],
                     width='stretch', hide_index=True)
    else:
        st.caption('이 판단의 청산 비교 자료가 아직 없습니다.')
