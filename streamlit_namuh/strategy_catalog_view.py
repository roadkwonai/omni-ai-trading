"""Read-only catalog pane. A selection is descriptive until evidence is explicitly opened."""
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode, urljoin

import streamlit as st

import strategy_evidence as evidence
from strategy_catalog import CATALOG, LIVE, OBSERVE, REPLAY, find, stage, url, watchlist_schedule


def render(root):
    root = Path(root)
    st.markdown('#### 전체 전략 목록')
    with st.expander('전략 목록 이용 안내', icon=':material/help:'):
        st.markdown('''
1. 전략 이름이나 사유 코드를 검색한 뒤 전략을 선택합니다.
2. **매매 흐름 도식**에서 전략의 진행 순서를 봅니다. 설정 표에는 현재 설정과 실행기가 마지막으로 읽은 값이 나옵니다.
3. **기록 보기**를 켜고 거래일을 고릅니다. 전략에 따라 관심종목 선정, 판단·주문, 실계좌 체결 같은 저장 기록이 표시됩니다.
''')
        st.caption('전략 공유 주소를 복사하면 같은 전략을 북마크하거나 다시 열 수 있습니다.')
    request = st.query_params.get('flow')
    if request and request not in CATALOG:
        st.info('전략 ID를 찾을 수 없습니다. 목록에서 다시 선택해 주세요.')
    if request != st.session_state.get('catalog_link_seen'):
        st.session_state['catalog_link_seen'] = request
        if request in CATALOG:
            st.session_state.update(catalog_flow=request, catalog_search='', catalog_stage='전체', catalog_scope='전체')
    scopes = tuple(dict.fromkeys(item.scope for item in CATALOG.values()))
    stages = tuple(dict.fromkeys(stage(item) for item in CATALOG.values()))
    search_col, stage_col, scope_col = st.columns([2, 1, 1])
    search = search_col.text_input('전략 이름 또는 키워드', key='catalog_search', max_chars=100,
                                   placeholder='예: 장전, 손절, 산일전기',
                                   help='전략 이름, 검색 별칭, 원장 사건 코드로 찾습니다.')
    phase = stage_col.selectbox('단계', ('전체', *stages), key='catalog_stage',
                                help='준비·데이터, 선정·진입, 보유·청산 등 전략의 진행 단계로 좁힙니다.')
    scope = scope_col.selectbox('실행 범위', ('전체', *scopes), key='catalog_scope',
                                help='공유 모의, 실계좌 미러, 관찰·재현 등 전략이 쓰이는 곳을 고릅니다.')
    items = find(search, None if scope == '전체' else scope, None if phase == '전체' else phase)
    ids = [item.id for item in items]
    if not ids:
        st.info('검색 조건에 일치하는 전략이 없습니다.')
        return
    st.caption(f'{len(ids)}개 흐름 · 전체 {len(CATALOG)}개')
    if 'catalog_flow' in st.session_state and st.session_state.catalog_flow not in ids:
        st.session_state.catalog_flow = None
    selected = st.selectbox('확인할 전략', ids, index=None, format_func=lambda key: CATALOG[key].title,
                            key='catalog_flow', placeholder='목록에서 전략 선택',
                            help='선택한 전략의 설명과 열 수 있는 기록이 아래에 표시됩니다.')
    if not selected:
        return
    with st.container(border=True):
        render_detail(root, CATALOG[selected])


def render_detail(root, item):
    if item.id != st.session_state.get('catalog_detail_id'):
        st.session_state['catalog_detail_id'] = item.id
        for key in ('catalog_diagram', 'catalog_evidence', 'catalog_case', 'catalog_replay'):
            st.session_state.pop(key, None)
    st.markdown(f'##### {item.title}')
    st.badge('퇴역' if item.retired else item.scope, color='blue' if item.scope in (OBSERVE, REPLAY) else 'gray')
    st.markdown(item.summary)
    if item.id == 'watchlist':
        st.caption(watchlist_schedule())
    if item.scope in (OBSERVE, REPLAY):
        st.caption('관찰·재현 결과의 체결 여부와 비용 기준은 해당 기록에서 확인합니다.')

    if item.id == 'regular-entry':
        from paper_ai_modes import read_modes
        try:
            modes = read_modes(root)
            st.caption('실행기 적용 모델 · ' + ' · '.join(
                f"{name} {'켜짐' if modes[key] else '꺼짐'}" for key, name in (('jev', 'Jev'), ('decision', 'Decision'))))
        except (OSError, ValueError):
            st.caption('실행기 적용 모델 미확인')

    settings_snapshot = None
    if item.settings:
        from strategy_settings import read_settings_snapshot

        settings_snapshot = read_settings_snapshot(root)
    if st.toggle('매매 흐름 도식 보기', key='catalog_diagram',
                 help='자료를 준비하는 단계부터 판단, 보류, 주문, 결과까지 진행 순서를 그림으로 봅니다.'):
        import guides

        values = guides.values(root, settings=settings_snapshot[0] if settings_snapshot else None)
        guides.topic_view(item.guide, values)
        guides.diagram(item.guide, values)

    has_records = bool(item.events or item.snapshot or item.scope == LIVE)
    opened = False
    if has_records or item.settings:
        label, explanation = record_labels(item)
        opened = st.toggle(label, key='catalog_evidence', help=explanation)
        if opened:
            st.caption(explanation)
    today = datetime.now(evidence.KST).date()
    day = (st.date_input('기록 거래일', value=today, max_value=today, key='catalog_day',
                         help='이 날짜에 실제로 저장된 기록을 한국시간 기준으로 찾습니다.')
           if opened and has_records else today)
    if settings_snapshot:
        settings_table(root, item.settings, today, opened, settings_snapshot)
    if opened and day and has_records:
        if item.scope == LIVE:
            render_live(root.parent, day)
        elif item.snapshot == 'watchlist':
            status, rows = evidence.watchlist_snapshots(root, day, preopen_only=item.id == 'premarket')
            st.caption(f'{day.isoformat()} · 관심종목 선정 원장 · {status}')
            if rows:
                render_watchlist(root, rows)
        else:
            render_paper(root, day, item)
    if item.id in ('closing-study', 'split-study') and st.toggle(
            '재현 결과 보기', key='catalog_replay',
            help='이전에 저장한 모의 비교 결과를 열어 비용 후 손익과 자료가 부족했던 사례를 봅니다.'):
        if item.id == 'closing-study':
            from closing_swing_view import render as render_replay
        else:
            from pullback_split_view import render as render_replay
        render_replay(root)
    elif not item.events and not item.snapshot and item.scope != LIVE:
        st.caption('이 항목의 별도 기록은 관련 FLOW 가이드의 조회 경로에서 확인할 수 있습니다.')
    with st.expander('전략 공유 주소', icon=':material/link:'):
        st.caption('주소를 선택해 복사하거나 오른쪽의 복사 아이콘을 누르세요. 브라우저에서 열면 같은 전략이 선택됩니다.')
        st.code(urljoin(st.context.url or '', url(item.id)), language=None, wrap_lines=True)
        st.caption(f'코드 위치 · scripts/{item.owner}.py · {item.entry}')


def record_labels(item):
    if item.snapshot == 'watchlist':
        return '관심종목 선정 기록 보기', '선택한 날 Jev의 관심종목 선정 결과와 시각을 봅니다. 매수·체결은 트레이딩 현황에서 확인합니다.'
    if item.scope == LIVE:
        return '실계좌 체결 기록 보기', '선택한 계좌와 거래일의 저장된 매수·매도 체결을 봅니다.'
    if item.scope in (OBSERVE, REPLAY):
        return '관찰·재현 기록 보기', '저장된 관찰과 모의 비교의 근거를 봅니다. 실제 체결은 공유 모의 주문·체결 항목에 표시합니다.'
    if item.events:
        return '판단·주문 기록 보기', '선택한 날의 판단, 보류 사유, 확인 가능한 호가와 체결을 봅니다. 표시 항목은 전략마다 다릅니다.'
    return '실행기 적용 기록 보기', '실행기가 마지막으로 읽은 설정값과 적용 시각을 현재 설정과 비교합니다.'


def render_watchlist(root, rows):
    from stock_names import load

    names = load(root.parent)
    display = []
    for row in rows:
        at = evidence.local_time(row['선정 시각'])
        codes = row['선정 종목'].split(', ') if row['선정 종목'] else []
        display.append({**row, '선정 시각 (KST)': at.strftime('%H:%M:%S') if at else '미확인',
                        '선정 종목': ', '.join(f'{names[code]} ({code})' if code in names else code for code in codes)})
    st.dataframe(display, column_order=('선정 시각 (KST)', '구간', '선정 종목'),
                 hide_index=True, width='stretch')
    if any(row['구간'] == '장전 추정 · 구버전' for row in rows):
        st.caption('장전 여부 표식이 없던 이전 자료는 선정 시각을 기준으로 장전을 추정했습니다.')


def settings_table(root, keys, today, opened, snapshot):
    from strategy_view import applied_rows

    settings, status, stored_keys, saved_at = snapshot
    event = None
    if opened:
        _, records = evidence.recent(root, today, ('strategy_settings',))
        event = next((row for row in records if isinstance(row.get('settings'), dict)), None)
    st.markdown('**공유 모의 설정**')
    st.dataframe(applied_rows(settings, status, event, stored_keys, keys=keys, saved_at=saved_at),
                 hide_index=True, width='stretch')
    st.caption('실행기 적용 기록은 오늘 기준입니다. 원장을 열면 확인할 수 있습니다.')
    st.link_button('계좌·자동매매에서 설정 위치 보기', '?' + urlencode({'tab': '계좌·자동매매'}))


def render_paper(root, day, flow):
    status, rows = evidence.recent(root, day, flow.events, flow.event_filter)
    st.caption(f'공유 모의 · {day.isoformat()} · {status} · 최신 {evidence.RECORD_LIMIT}건까지')
    if not rows:
        return
    st.caption('같은 사건 유형을 쓰는 경로가 있습니다. 종목과 회차를 골라 기록을 확인하세요.')

    from stock_names import load
    names = load(root.parent)
    choices = {(row['record_id'], row['time'], row['event'], row.get('symbol'), row.get('cycle_id')): row
               for row in rows}

    def label(identity):
        row = choices[identity]
        code = row.get('symbol')
        cycle = row.get('cycle_id') or ''
        return (f"{evidence.local_time(row['time']):%H:%M:%S} · {names.get(code) or code or '회차 공통'} · "
                f"{row['event']}" + (f" · {cycle[:8]}" if cycle else ''))

    labels_by_case = {identity: label(identity) for identity in choices}
    counts = Counter(labels_by_case.values())
    # Streamlit uses the displayed label to resolve the selected option on reruns.
    for identity, text in labels_by_case.items():
        if counts[text] > 1:
            labels_by_case[identity] = f'{text} · 기록 {identity[0]}'
    key = 'catalog_case'
    if st.session_state.get(key) not in choices:
        st.session_state[key] = None
    selected = st.selectbox('확인할 원장 사건', tuple(choices), index=None, key=key, format_func=labels_by_case.__getitem__)
    if selected is None:
        return
    row = choices[selected]
    if reason := row.get('reason') or row.get('why'):
        st.text(f'기록 사유 · {reason}')
    labels = {'ask': '매도 1호가', 'ask_price': '매도 1호가', 'ask_qty': '매도 잔량',
              'quote_time_kst': '호가 시각', 'quote_time': '호가 시각', 'quote_status': '호가 기록 상태',
              'bar_end': '완료봉 시각', 'horizon': '비교 구간(분)', 'return_pct': '비교 수익률(%)',
              'max_drawdown_pct': '최대 하락폭(%)', 'status': '기록 상태'}
    details = {label: row[field] for field, label in labels.items() if row.get(field) is not None}
    if details:
        st.dataframe([details], hide_index=True, width='stretch')
    if row.get('cycle_id'):
        st.text(f"판단 회차 · {row['cycle_id']}")
    linked = evidence.round_evidence(root, day, row)
    if linked['input']:
        st.caption(f"Jev 입력 · {linked['input']['question']} · {linked['input']['time']}")
    else:
        st.caption(f"Jev 입력 · {linked['input_status']}")
    st.caption(f"동일 종목·회차의 공유 모의 주문과 체결 · {linked['order_status']}")
    if linked['orders']:
        statuses = {'terminal': '처리 종료', 'acknowledged': '접수 확인', 'uncertain': '미확인'}
        st.dataframe([{'주문 ID': r['order_id'], '구분': r['side'], '주문 수량': r['qty'], '주문가': r['price'],
                       '주문 상태': statuses.get(r['status'], r['status']),
                       '취소 요청 기록': {True: '있음', False: '없음', None: '미확인'}[r['cancel_requested']],
                       '체결 수량': r['filled_qty'], '체결가': r['filled_price'],
                       '체결 확인 시각': r['filled_at']} for r in linked['orders']], hide_index=True, width='stretch')


def render_live(root, day):
    from accounts import load

    accounts = load(root / 'accounts.json')
    keys = [key for key, row in accounts.items()
            if row.get('kind') == 'live' and row.get('engine', 'jev') == 'jev' and not row.get('invalid')]
    if not keys:
        st.info('확인할 Jev 미러 계좌가 없습니다.')
        return
    account = st.selectbox('미러 계좌', keys,
                           format_func=lambda key: f"{accounts[key]['label']} ({key})" if accounts[key].get('label') else key,
                           key='catalog_live_account')
    status, rows = evidence.live_fills(root, account, day)
    st.caption(f'{day.isoformat()} · {status} · 최신 {evidence.RECORD_LIMIT}건까지')
    st.caption('실계좌 확정 체결입니다. 모의 체결과의 연결은 이 원장에서 확인할 수 없습니다.')
    if rows:
        from stock_names import load as load_names
        names = load_names(root)
        st.dataframe([{'주문 시각': r['time'], '종목': names.get(r['symbol'], r['symbol']), '구분': r['side'], '수량': r['quantity'],
                       '체결가': r['price']} for r in rows], hide_index=True, width='stretch')
