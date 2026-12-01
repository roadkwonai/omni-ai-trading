"""Read-only display of isolated pullback split-buy comparisons."""
import json
import os
from datetime import date

import streamlit as st

LABELS = {'current': '현재 방식', 'small_first': '첫 매수 축소', 'three': '3분할', 'six': '6분할'}
STATUS = {'unverified': '미확인', 'open': '진행 중', 'closed': '종료', 'waiting': '대기',
          'simulated': '모의 체결', 'blocked': '보류', 'size_blocked': '1주 미만 또는 한도 초과'}
OBSERVATION_STATUS = {'pass': '통과', 'wait': '보류', 'observed': '확인', 'empty': '매도 잔량 0'}
OBSERVATION_REASON = {
    'bars_unavailable': '분봉 없음',
    'bar_time_semantics_unverified': '분봉 종료 시각 미검증',
    'conflicting_bar': '같은 시각의 분봉 값 불일치',
    'completed_bar_unavailable': '확인된 완료봉 없음',
    'data_ready': '분봉 확인',
}


def file_revision(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@st.cache_data(max_entries=16, show_spinner=False)
def load_report(path, revision):
    with path.open(encoding='utf-8') as source:
        if file_revision(os.fstat(source.fileno())) != revision:
            raise OSError('report replaced while opening')
        report = json.load(source)
        if file_revision(os.fstat(source.fileno())) != revision:
            raise OSError('report changed while reading')
    return report


def render_candidates(report):
    if 'entry_candidates' not in report:
        return
    rows = report['entry_candidates']
    fields = {'opening': '개장 보호', 'pullback': '눌림 회복', 'flat': '횡보 회복', 'breakout': '상승 지속',
              'next_volume': '다음 봉 거래량', 'strict': '종가 약화 보류', 'level': '회복 기준 이탈 보류',
              'tight_premium': '호가 괴리 0.3% 조건',
              'quote_state': '호가 자료'}
    if (not isinstance(rows, list)
            or any(not isinstance(row, dict) or not isinstance(row.get('symbol'), str)
                   or not isinstance(row.get('time'), str)
                   or any(key in row and not isinstance(row[key], str) for key in fields)
                   or (row.get('observation_reason') is not None and not isinstance(row['observation_reason'], str))
                   or (row.get('ask') is not None and type(row['ask']) is not int)
                   for row in rows)):
        st.warning('매수 전 후보 관찰 결과의 형식을 확인할 수 없습니다.')
        return
    st.caption('매수 전 후보 관찰 · 조건 통과 여부')
    entry_status = report.get('entry_status')
    if entry_status == 'partial':
        discarded = report.get('entry_discarded_candidates')
        detail = f' {discarded:,}건' if type(discarded) is int and discarded > 0 else ''
        st.warning(f'형식을 확인할 수 없는 후보 기록{detail}을 제외했습니다.')
    if not rows:
        if entry_status == 'unavailable':
            st.info('후보 관찰 원장을 읽을 수 없습니다.')
        elif entry_status != 'partial':
            st.info('저장된 후보 관찰이 없습니다.')
        return
    st.dataframe([
        {'종목': row['symbol'], '판단 시각': row['time'][11:19], '매도 1호가 (원)': row.get('ask'),
         '자료 상태': OBSERVATION_REASON.get(row.get('observation_reason'), '미확인'),
         **{label: OBSERVATION_STATUS.get(row.get(key), '미확인') for key, label in fields.items()}}
        for row in rows
    ], hide_index=True, width='stretch')


def render(root):
    path = root / 'pullback-split-report.json'
    try:
        report = load_report(path, file_revision(path.stat()))
    except FileNotFoundError:
        st.info('저장된 분할매수 모의 검증 결과가 없습니다.')
        return
    except (OSError, ValueError, UnicodeError):
        st.warning('분할매수 모의 검증 결과를 읽을 수 없습니다.')
        return
    if (not isinstance(report, dict) or not isinstance(report.get('day'), str)
            or not isinstance(report.get('variants'), dict) or not isinstance(report.get('positions'), list)):
        st.warning('분할매수 모의 검증 결과의 형식을 확인할 수 없습니다.')
        return
    try:
        day = date.fromisoformat(report['day'])
    except ValueError:
        st.warning('분할매수 모의 검증 날짜를 확인할 수 없습니다.')
        return
    variants, positions = report['variants'], report['positions']
    if (any(not isinstance(value, dict) for value in variants.values())
            or any(not isinstance(row, dict) or not isinstance(row.get('symbol'), str)
                   or not isinstance(row.get('variant'), str) or not isinstance(row.get('status'), str)
                   for row in positions)):
        st.warning('분할매수 모의 검증 결과의 형식을 확인할 수 없습니다.')
        return
    paired = report.get('paired_positions')
    coverage = f' · 비교 가능 포지션 {paired}건' if type(paired) is int and paired >= 0 else ''
    st.caption(f'{day.isoformat()} 기준 · 포지션별 재현{coverage}')
    if paired == 0:
        st.info('비교에 필요한 호가나 청산 기록이 부족합니다.')
    if variants:
        st.dataframe([{'비교 방식': LABELS.get(key, key), '비용 후 손익 (원)': item.get('net_krw'),
                       '개별 최대 낙폭 (원)': item.get('max_drawdown_krw'), '진입': item.get('entries'),
                       '추가 매수': item.get('adds'), '미확인': item.get('unverified')}
                      for key, item in variants.items()], hide_index=True, width='stretch')
    else:
        st.info('비교 결과가 없습니다.')
    if positions:
        st.dataframe([{'종목': item.get('symbol'), '비교 방식': LABELS.get(item.get('variant'), item.get('variant')),
                       '체결 단계': item.get('stages_filled'), '계획 단계': item.get('stages_planned'),
                       '예산상 가능 단계': item.get('budget_stage_preview'),
                       '남은 예산 (원)': item.get('remaining_krw'),
                       '상태': STATUS.get(item.get('status'), item.get('status'))}
                      for item in positions], hide_index=True, width='stretch')
    else:
        st.caption('표시할 종목별 검증 결과가 없습니다.')
    render_candidates(report)
