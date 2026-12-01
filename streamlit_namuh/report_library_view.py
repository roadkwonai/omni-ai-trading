"""Read-only report library for searching the dashboard's local reports."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from functools import partial
from hashlib import sha1
import json
from pathlib import Path
import re
from textwrap import fill
from urllib.parse import urlencode, urlsplit, urlunsplit

import streamlit as st

import report_library as library
from prefs import REPORT_LIBRARY
from report_pages import STATUS_KO
from report_figures import for_streamlit, format_report_markdown, scenario_steps
from report_reader import render_report_body, report_markup

PAGE_SIZE = 15
ALL = '전체 리포트'
PARAMS = ('library', 'group', 'kind', 'period', 'from', 'to', 'basis', 'after', 'before', 'order', 'doc', 'round')
PERIODS = ['최근 30일', '최근 7일', '이번 달', '전체 기간', '직접 지정']
DATE_BASES = {'reference': '기준일·대상 기간', 'published': 'Pages 게시 시각',
              'round': '감사 회차 시각', 'changed': '문서 변경일'}
_FILTER_LAYOUT = '''<style>
.st-key-library_filters { container: library-filters / inline-size; }
.st-key-library_filters [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .st-key-library_query) {
  display: grid;
  grid-template-columns: minmax(9rem, 2.3fr) repeat(3, minmax(0, 1fr)) max-content;
  align-items: end;
}
.st-key-library_filters [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .st-key-library_query) > [data-testid="stColumn"] {
  width: auto;
  min-width: 0;
}
@container library-filters (width <= 52rem) {
  .st-key-library_filters [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .st-key-library_query) {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr) minmax(7.25rem, .9fr);
  }
  .st-key-library_filters [data-testid="stColumn"]:has(.st-key-library_query) { grid-column: span 2; }
}
</style>'''
_RESPONSIVE = '''<style>
.st-key-library_panes { container: library-panes / inline-size; }
.st-key-library_panes [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] :is(.st-key-library_list, .st-key-library_selected_list)) {
  display: grid;
  grid-template-columns: clamp(15rem, 27cqi, 18rem) minmax(0, 1fr);
}
.st-key-library_panes [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] :is(.st-key-library_list, .st-key-library_selected_list)) > [data-testid="stColumn"] {
  width: auto;
  min-width: 0;
}
.st-key-library_tree { border: 1px solid color-mix(in srgb, currentColor 14%, transparent); border-radius: .5rem; padding: .4rem; }
.st-key-library_tree :is(summary, button) { min-height: 32px; }
.st-key-library_tree summary { border-radius: .25rem; }
.st-key-library_tree summary:hover { background: color-mix(in srgb, currentColor 6%, transparent); }
.st-key-library_tree summary p { font-weight: 650; }
.st-key-library_subtypes, .st-key-library_documents {
  margin-inline-start: .35rem; padding-inline-start: .65rem;
  border-inline-start: 1px solid color-mix(in srgb, currentColor 18%, transparent);
}
.st-key-library_documents button { justify-content: flex-start; padding-inline: .35rem; }
.st-key-library_documents button p { text-align: left; }
.st-key-library_active_report {
  background: color-mix(in srgb, var(--st-primary-color, currentColor) 12%, transparent);
  box-shadow: inset 2px 0 currentColor; border-radius: .25rem;
}
.st-key-library_mobile_back { display: none; }
.st-key-library_mobile_back button { min-height: 44px; }
@container library-panes (width > 46rem) {
  .st-key-library_tree { max-height: 70vh; overflow-y: auto; }
}
@container library-panes (width <= 46rem) {
  .st-key-library_panes [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] :is(.st-key-library_list, .st-key-library_selected_list)) {
    grid-template-columns: minmax(0, 1fr);
  }
  .st-key-library_list { max-width: 20rem; }
  .st-key-library_tree :is(summary, button) { min-height: 44px; }
  .st-key-library_mobile_back { display: flex; }
  .st-key-library_panes [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:has(:is(.st-key-library_selected_list, .st-key-library_reader_empty)) {
    display: none;
  }
}
</style>'''
def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _parse_time(value):
    try:
        return time.fromisoformat(value) if value and re.fullmatch(r'\d{2}:\d{2}', value) else None
    except (TypeError, ValueError):
        return None


def _signature():
    return tuple((key, st.query_params.get(key, '')) for key in PARAMS)


def _group_key(group):
    return 'library_tree_' + sha1(group.encode()).hexdigest()[:12]


def _item_key(report_id):
    return 'library_item_' + sha1(report_id.encode()).hexdigest()


def _kind_key(kind):
    return f'library_kind_{kind}'


def _open_group(group, groups):
    st.session_state['library_group'] = group
    st.session_state['library_filter_group'] = group
    for name in groups:
        st.session_state[_group_key(name)] = name == group


def _open_kind(kind, groups):
    st.session_state['library_kind'] = kind
    st.session_state['library_filter_kind'] = kind
    for types in groups.values():
        for name in types:
            st.session_state[_kind_key(name)] = name == kind


def _load_url(groups):
    """Restore valid URL state when opening a link or navigating browser history."""
    signature = _signature()
    if st.session_state.get('_library_url') == signature and st.session_state.get('_library_tree_ready'):
        return
    params = dict(signature)
    labels = {kind: label for kinds in groups.values() for kind, label in kinds.items()}
    group = params['group'] if params['group'] in groups else ALL
    linked_kind = params['kind'] or (params['doc'].split(':', 1)[0] if not params['group'] else '')
    kind = linked_kind if linked_kind in labels else ''
    if kind:
        group = next(name for name, kinds in groups.items() if kind in kinds)
    today = datetime.now(library.KST).date()
    start, end = _parse_date(params['from']), _parse_date(params['to'])
    _open_group(group, groups)
    _open_kind(kind, groups)
    fallback = '전체 기간' if params['doc'] or group == '문서·가이드' else '최근 30일'
    st.session_state['library_period'] = (params['period'] if params['period'] in PERIODS
                                          else '직접 지정' if start or end else fallback)
    st.session_state['library_dates'] = tuple(sorted((start or today - timedelta(days=29), end or today)))
    st.session_state['library_basis'] = params['basis'] if params['basis'] in DATE_BASES else 'reference'
    st.session_state['library_after'] = _parse_time(params['after'])
    st.session_state['library_before'] = _parse_time(params['before'])
    st.session_state['library_oldest'] = params['order'] == 'oldest'
    st.session_state['library_doc'] = params['doc']
    st.session_state['library_round'] = params['round'] if _parse_time(params['round']) else ''
    if params['doc']:
        picker = 'library_round_picker_' + sha1(params['doc'].encode()).hexdigest()[:12]
        st.session_state[picker] = st.session_state['library_round'] or '전체 회차'
        st.session_state['_library_locate_doc'] = params['doc']
    st.session_state['library_page'] = 0
    st.session_state['_library_url'] = signature
    st.session_state['_library_tree_ready'] = True


def _write_url(**values):
    values = {'library': '1', **values}
    merged = {key: st.query_params.get_all(key) for key in st.query_params if key not in PARAMS}
    merged.update({key: str(value) for key, value in values.items() if value is not None and value != ''})
    current = {key: st.query_params.get_all(key) for key in st.query_params}
    normalized = {key: value if isinstance(value, list) else [value] for key, value in merged.items()}
    if current != normalized:
        st.query_params.from_dict(merged)
    st.session_state['_library_url'] = _signature()


def clear_url():
    st.query_params.from_dict({key: st.query_params.get_all(key) for key in st.query_params if key not in PARAMS})
    st.session_state.pop('_library_url', None)


def _toggle_group(group, groups):
    active = group if st.session_state[_group_key(group)] else ALL
    _open_group(active, groups)
    _open_kind('', groups)
    _first_page()
    if active == '문서·가이드' and st.session_state['library_period'] == '최근 30일':
        st.session_state['library_period'] = '전체 기간'


def _toggle_kind(kind, groups):
    _open_kind(kind if st.session_state[_kind_key(kind)] else '', groups)
    _first_page()


def _filter_group_changed(groups):
    group = st.session_state['library_filter_group']
    _open_group(group, groups)
    _open_kind('', groups)
    _first_page()
    if group == '문서·가이드' and st.session_state['library_period'] == '최근 30일':
        st.session_state['library_period'] = '전체 기간'


def _filter_kind_changed(groups):
    kind = st.session_state['library_filter_kind']
    if kind:
        group = next(name for name, kinds in groups.items() if kind in kinds)
        _open_group(group, groups)
    _open_kind(kind, groups)
    _first_page()


def _first_page():
    st.session_state['library_page'] = 0


def _period_changed():
    _first_page()
    if st.session_state.get('library_period') == '직접 지정':
        st.session_state['library_detail_open'] = True


def _widen_period():
    st.session_state['library_period'] = '전체 기간'
    _first_page()


def _reset_filters():
    today = datetime.now(library.KST).date()
    groups = library.groups()
    _open_group(ALL, groups)
    _open_kind('', groups)
    st.session_state['library_query'] = ''
    st.session_state['library_period'] = '최근 30일'
    st.session_state['library_dates'] = (today - timedelta(days=29), today)
    st.session_state['library_basis'] = 'reference'
    st.session_state['library_after'] = None
    st.session_state['library_before'] = None
    st.session_state['library_oldest'] = False
    st.session_state['library_doc'] = ''
    st.session_state['library_round'] = ''
    st.session_state['library_page'] = 0


def _choose(report_id, round_at='', show_all=False):
    st.session_state['library_doc'] = report_id
    st.session_state['library_round'] = round_at
    st.session_state['library_round_picker_' + sha1(report_id.encode()).hexdigest()[:12]] = round_at or '전체 회차'
    if show_all:
        kind = report_id.split(':', 1)[0]
        groups = library.groups()
        _open_group(next((name for name, types in groups.items() if kind in types), ALL), groups)
        _open_kind(kind, groups)
        st.session_state['library_query'] = ''
        st.session_state['library_period'] = '전체 기간'
        st.session_state['library_basis'] = 'reference'
        st.session_state['library_after'] = None
        st.session_state['library_before'] = None
        st.session_state['library_page'] = 0


def _page(change):
    st.session_state['library_page'] = max(0, st.session_state.get('library_page', 0) + change)


def _set_wide(wide):
    st.session_state['library_wide'] = wide


def _back_to_list():
    st.session_state['library_wide'] = False
    st.session_state['_library_focus'] = _item_key(st.session_state['library_doc'])
    st.session_state['library_doc'] = ''
    st.session_state['library_round'] = ''


def _restore_list_focus():
    if key := st.session_state.pop('_library_focus', None):
        st.html(f'''<script>
          (() => {{
            let frames = 0;
            function restore() {{
              const row = [...document.querySelectorAll('.st-key-library_list .st-key-{key} button')]
                .find(element => element.getBoundingClientRect().width > 0);
              if (row) row.focus();
              else if (++frames < 12) requestAnimationFrame(restore);
            }}
            requestAnimationFrame(restore);
          }})();
        </script>''', unsafe_allow_javascript=True)


def _date_range(period, dates):
    today = datetime.now(library.KST).date()
    if period == '전체 기간':
        return None, None
    if period == '최근 7일':
        return today - timedelta(days=6), today
    if period == '이번 달':
        return today.replace(day=1), today
    if period == '직접 지정':
        if isinstance(dates, (list, tuple)) and len(dates) == 2:
            return dates[0], dates[1]
        return None, None
    return today - timedelta(days=29), today


def _date_label(report):
    if report.start and report.end and report.start != report.end:
        return f'{report.start:%Y-%m-%d} ~ {report.end:%Y-%m-%d}'
    return report.start.strftime('%Y-%m-%d') if report.start else '날짜 없음'


def _stamp(value):
    return value.astimezone(library.KST).strftime('%Y-%m-%d %H:%M KST') if value else '기록 없음'


def _library_link(params):
    current = urlsplit(st.context.url or '')
    return urlunsplit((current.scheme, current.netloc, current.path,
                       urlencode({k: v for k, v in params.items() if v}), ''))


def _scenario_diagram(body):
    steps = scenario_steps(body)
    if not steps:
        return
    panel = st.expander('시나리오 흐름도', icon=':material/account_tree:', on_change='rerun', key='library_scenario_flow')
    if not panel.open:
        return
    dot = ['digraph { rankdir=LR; node [shape=box, style=rounded]; root [label="시나리오"];']
    for i, (scenario, action) in enumerate(steps):
        scenario_label = json.dumps(fill(scenario, width=18), ensure_ascii=False)
        action_label = json.dumps(fill(action, width=29), ensure_ascii=False)
        dot.append(f's{i} [label={scenario_label}]; a{i} [label={action_label}]; root -> s{i} -> a{i};')
    panel.graphviz_chart('\n'.join([*dot, '}']), width='stretch')
    panel.caption('원문 표의 시나리오와 대응을 연결했습니다. 세부 확인 조건은 본문 표에 있습니다.')


def _reader(selected, reports, labels, url_values, round_only):
    report = selected.report
    heading = st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center', gap='small')
    heading.subheader(report.title, width='content')
    if not st.session_state.get('library_wide'):
        heading.button('본문 넓게 보기', type='tertiary', icon=':material/fullscreen:', on_click=_set_wide, args=(True,))
    st.caption(f'{_date_label(report)} · {labels.get(report.kind, report.kind)}')
    metadata = []
    if report.kind in library.groups()['운영 감사']:
        metadata.append('내부 기록')
    if report.generated_at:
        metadata.append('생성 ' + _stamp(report.generated_at))
    if report.published_at:
        metadata.append('게시 ' + _stamp(report.published_at))
    if report.sent_at:
        metadata.append('발송 ' + _stamp(report.sent_at))
    if report.changed_at:
        metadata.append(f'문서 변경일 {report.changed_at:%Y-%m-%d}')
    if metadata:
        st.caption(' · '.join(metadata))
    if report.publish_status or report.send_status:
        st.caption(f"Pages {STATUS_KO.get(report.publish_status, report.publish_status or '기록 없음')} · Discord {STATUS_KO.get(report.send_status, report.send_status or '기록 없음')}")
    if report.summary:
        with st.container(border=True):
            st.markdown('**핵심 요약**')
            st.markdown(report_markup(report.summary))

    variants = []
    if report.source:
        variants.append('분석 리포트' if report.has_data else '원본')
    elif report.public_text and report.publish_status == 'ok':
        variants.append('공개본 발행 기록')
    if report.has_data:
        variants.append('데이터 리포트')
    if not variants:
        st.warning('원본을 찾을 수 없습니다. 게시된 리포트가 있으면 공개본을 열어 주세요.')
        body = None
    else:
        variant = (st.radio('문서 선택', variants, horizontal=True, key=f"library_variant_{sha1(report.id.encode()).hexdigest()[:12]}")
                   if len(variants) > 1 else variants[0])
        if len(variants) == 1:
            st.caption(variant)
        chosen_round = st.session_state.get('library_round', '')
        if report.rounds and variant != '데이터 리포트':
            options = list(selected.rounds) if round_only else ['전체 회차', *report.rounds]
            picker = 'library_round_picker_' + sha1(report.id.encode()).hexdigest()[:12]
            if st.session_state.get(picker) not in options:
                st.session_state[picker] = chosen_round if chosen_round in options else options[0]
            round_value = st.selectbox('감사 회차', options, key=picker)
            chosen_round = '' if round_value == '전체 회차' else round_value
            st.session_state['library_round'] = chosen_round
        body = library.read_body(report, data=variant == '데이터 리포트', round_at=chosen_round or None)
        if body is None:
            st.warning('문서 원본을 읽을 수 없습니다. 파일이 이동됐거나 현재 접근할 수 없습니다.')
        elif report.source or report.has_data:
            body = format_report_markdown(body)

    actions = st.container(horizontal=True)
    if body is not None:
        name = report.source.name if report.source and not (report.has_data and variant == '데이터 리포트') else f'{report.kind}-{report.key}.md'
        actions.download_button('MD 내려받기', body, file_name=name, mime='text/markdown',
                                icon=':material/download:', on_click='ignore')
    if report.public_url:
        actions.link_button('공개본 열기', report.public_url, icon=':material/open_in_new:')
    if report.publish_status or report.send_status:
        actions.link_button('발행 관리', _library_link({'tab': '운영', 'view': '리포트 발행', 'report': report.id}),
                            icon=':material/settings:')
    if report.kind == 'journal' and report.has_data:
        actions.link_button('매매일지 차트', _library_link({'tab': '매매일지', 'day': report.key}), icon=':material/show_chart:')
    if report.kind in {'longterm-strategy', 'longterm-audit'}:
        view = '전략 리포트' if report.kind == 'longterm-strategy' else '감사·개선안'
        actions.link_button('장기투자 상세', _library_link({'tab': '장기투자', 'view': view, 'report': report.key}),
                            icon=':material/insights:')
    if body is not None:
        headings = re.findall(r'^#{2,3}\s+(.+)$', body, re.MULTILINE)
        if headings:
            with st.expander('목차', icon=':material/list:', type='compact'):
                st.markdown(for_streamlit('\n'.join(f'- {heading}' for heading in headings[:60])))
        _scenario_diagram(body)
        trades = None
        fallback = None
        if report.kind == 'journal' and report.has_data:
            from journal_view import account_summary, trade_summary

            record = library.read_journal_record(report)
            if record and record.get('books'):
                account_summary(record, db=report.journal_db)
                trades = partial(trade_summary, record)
        if report.kind in {'journal', 'journal-period'} and report.has_data and variant == '분석 리포트':
            fallback = partial(library.read_body, report, data=True)
        render_report_body(body, report.summary, premarket=report.kind == 'premarket', trade_section=trades, chart_fallback=fallback)
    with st.expander('이 문서 링크 복사', icon=':material/link:'):
        st.code(_library_link({**url_values, 'library': '1', 'round': st.session_state.get('library_round', '')}), language=None)
    if report.start:
        same_day = [item for item in reports if item.id != report.id and item.start == item.end == report.start]
        priority = ('premarket', 'improvement', 'journal')
        related = sorted(same_day, key=lambda item: (priority.index(item.kind) if item.kind in priority else len(priority), item.title))[:5]
        if related:
            st.markdown('#### 같은 날짜의 문서')
            links = st.container(horizontal=True, gap='xsmall', key='library_related_docs')
            for item in related:
                links.button(_list_title(item), key='library_related_' + sha1(item.id.encode()).hexdigest(),
                             on_click=_choose, args=(item.id, '', True), type='tertiary', width='content',
                             icon=':material/description:', help=item.title)


def _filters(groups, labels):
    st.html(_FILTER_LAYOUT)
    with st.container(key='library_filters'):
        search_col, period_col, category_col, kind_col, options_col = st.columns(
            [3, 1, 1, 1, 1], gap='xsmall', vertical_alignment='bottom')
    query = search_col.text_input('검색어', key='library_query', placeholder='제목, 종목명, 종목 코드 또는 본문 검색',
                                 icon=':material/search:', max_chars=200, on_change=_first_page) or ''
    period = period_col.selectbox('기간', PERIODS, key='library_period', on_change=_period_changed)
    category = category_col.selectbox('카테고리', [ALL, *groups], key='library_filter_group',
                                      format_func=lambda value: '전체 카테고리' if value == ALL else value,
                                      on_change=_filter_group_changed, args=(groups,))
    available_kinds = groups.get(category, labels) if category != ALL else labels
    kind_col.selectbox('리포트 종류', ['', *available_kinds], key='library_filter_kind',
                       format_func=lambda value: available_kinds.get(value, '전체 리포트'),
                       on_change=_filter_kind_changed, args=(groups,))
    dates = st.session_state.get('library_dates')
    with options_col.popover('상세 필터', icon=':material/tune:', key='library_detail_open', wrap=False, on_change='rerun'):
        if period == '직접 지정':
            dates = st.date_input('날짜 범위', key='library_dates', on_change=_first_page,
                                  help='하루를 조회하려면 시작일과 종료일에 같은 날짜를 선택하세요.')
        basis = st.selectbox('날짜 기준', list(DATE_BASES), key='library_basis', format_func=DATE_BASES.get, on_change=_first_page)
        after = before = None
        if basis in {'published', 'round'}:
            start_col, end_col = st.columns(2)
            after = start_col.time_input('시작 시각', key='library_after', value=None, step=60, on_change=_first_page)
            before = end_col.time_input('종료 시각', key='library_before', value=None, step=60, on_change=_first_page)
            st.caption('한국시간 기준이며 시작 분과 종료 분을 모두 포함합니다.')
        oldest = st.toggle('오래된 순', key='library_oldest', on_change=_first_page)
        st.button('필터 초기화', icon=':material/filter_alt_off:', on_click=_reset_filters)
    if period == '직접 지정' and (not isinstance(dates, (list, tuple)) or len(dates) != 2):
        st.info('상세 필터에서 시작일과 종료일을 선택해 주세요.')
        return None
    if after and before and after > before:
        st.warning('시작 시각은 종료 시각보다 늦을 수 없습니다.')
        return None
    start, end = _date_range(period, dates)
    return query, period, start, end, basis, after, before, oldest


def render(runtime: Path, repo: Path):
    runtime, repo = Path(runtime), Path(repo)
    groups = library.groups()
    labels = {kind: label for kinds in groups.values() for kind, label in kinds.items()}
    _load_url(groups)
    st.header(REPORT_LIBRARY)
    reports, warnings = library.catalog(runtime, repo)
    for warning in warnings:
        st.warning(warning)
    filters = _filters(groups, labels)
    if filters is None:
        return
    query, period, start, end, basis, after, before, oldest = filters
    if basis != 'reference':
        timing = f" · {after.strftime('%H:%M') if after else '00:00'}~{before.strftime('%H:%M') if before else '23:59'} KST" if after or before else ''
        st.caption(f'날짜 기준 · {DATE_BASES[basis]}{timing}')
    group, kind = st.session_state['library_group'], st.session_state.get('library_kind', '')
    kinds = (kind,) if kind else tuple(groups[group]) if group != ALL else ()
    matches = library.search(reports, kinds=kinds, query=query, start=start, end=end, basis=basis,
                             after=after, before=before, oldest=oldest)
    by_kind = defaultdict(list)
    for match in matches:
        by_kind[match.report.kind].append(match)
    active = by_kind.get(kind, ())
    selected = next((item for item in matches if item.report.id == st.session_state.get('library_doc')), None)
    selected_id = selected.report.id if selected else ''
    if not selected:
        st.session_state['library_doc'] = ''
        st.session_state['library_round'] = ''
    page_count = max(1, (len(active) + PAGE_SIZE - 1) // PAGE_SIZE)
    if target := st.session_state.pop('_library_locate_doc', None):
        st.session_state['library_page'] = next((i // PAGE_SIZE for i, item in enumerate(active) if item.report.id == target), 0)
    page = min(st.session_state.get('library_page', 0), page_count - 1)
    st.session_state['library_page'] = page
    url_values = {'group': group, 'kind': kind, 'period': period,
                  'from': start.isoformat() if start else '', 'to': end.isoformat() if end else '',
                  'basis': basis, 'after': after.isoformat(timespec='minutes') if after else '',
                  'before': before.isoformat(timespec='minutes') if before else '', 'order': 'oldest' if oldest else '', 'doc': selected_id,
                  'round': st.session_state.get('library_round', '')}
    wide = selected and st.session_state.get('library_wide')
    if not matches:
        st.subheader('탐색기')
        if reports:
            _empty_results()
        else:
            st.info('아직 보관된 리포트나 가이드 문서가 없습니다.')
    elif wide and selected:
        st.button('목록으로', icon=':material/arrow_back:', on_click=_set_wide, args=(False,))
        _reader(selected, reports, labels, url_values, basis == 'round')
    else:
        st.html(_RESPONSIVE)
        with st.container(key='library_panes'):
            listing, reading = st.columns(2)
            with listing, st.container(key='library_selected_list' if selected else 'library_list'):
                _tree(groups, group, kind, by_kind, selected_id, basis, page, page_count,
                      search_active=bool(query.strip()) or period != '최근 30일' or basis != 'reference')
            with reading:
                if selected:
                    with st.container(key='library_mobile_back'):
                        st.button('목록으로', icon=':material/arrow_back:', on_click=_back_to_list)
                    _reader(selected, reports, labels, url_values, basis == 'round')
                else:
                    with st.container(key='library_reader_empty'):
                        st.caption('카테고리를 펼쳐 리포트 종류와 읽을 문서를 선택하세요.')
        _restore_list_focus()

    url_values['round'] = st.session_state.get('library_round', '')
    _write_url(**url_values)


def _tree(groups, active_group, active_kind, by_kind, selected_id, basis, page, page_count, *, search_active):
    st.subheader('탐색기')
    with st.container(key='library_tree', gap='xxsmall'):
        for group, types in groups.items():
            if active_group != ALL and group != active_group:
                continue
            if active_kind:
                types = {active_kind: types[active_kind]} if active_kind in types else {}
            count = sum(len(by_kind.get(kind, ())) for kind in types)
            label = f'{group} · {count}건' if search_active else group
            folder = st.expander(label, expanded=group == active_group, key=_group_key(group), icon=':material/folder:',
                                 type='compact', on_change=_toggle_group, args=(group, groups))
            if not folder.open:
                continue
            with folder, st.container(key='library_subtypes', gap='xxsmall'):
                for kind, name in types.items():
                    matches = by_kind.get(kind, ())
                    branch = st.expander(f'{name} · {len(matches)}', expanded=kind == active_kind, key=_kind_key(kind), icon=':material/topic:',
                                         type='compact', on_change=_toggle_kind, args=(kind, groups))
                    if branch.open:
                        with branch:
                            _result_list(matches, selected_id, basis, page, page_count)
                if group == '운영 감사':
                    st.link_button('대화 보고 · 자동 작업', _library_link({'tab': '운영', 'view': '자동 작업'}),
                                   type='tertiary', icon=':material/open_in_new:')


def _list_title(report):
    if not report.start or report.start != report.end:
        return report.title
    day = re.escape(report.start.isoformat())
    shortened = re.sub(rf'^{day}[\s·—-]+|[\s·—-]+{day}(?:\s*\([^)]*\))?$', '', report.title).strip()
    return shortened or report.title


def _empty_results():
    st.info('조건에 맞는 문서가 없습니다. 검색어, 카테고리, 리포트 종류 또는 상세 필터의 날짜 기준을 확인하세요.')
    actions = st.container(horizontal=True)
    if st.session_state.get('library_period') != '전체 기간':
        actions.button('기간 넓히기', on_click=_widen_period)
    actions.button('필터 초기화', key='library_empty_reset', on_click=_reset_filters)


def _result_list(matches, selected_id, basis, page, page_count):
    if not matches:
        _empty_results()
        return
    with st.container(key='library_documents', gap='xxsmall'):
        for item in matches[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
            report = item.report
            day = report.published_at.date() if basis == 'published' else report.changed_at if basis == 'changed' else report.start
            active = report.id == selected_id
            label = _date_label(report) if basis == 'reference' and day != report.end else (f'{day:%Y.%m.%d}' if day else '')
            detail = [label] if label else []
            if not (label and item.rounds and report.kind in {'intraday-audit', 'data-audit'}):
                detail.append(_list_title(report))
            if report.published_at:
                detail.append('게시 ' + report.published_at.strftime('%H:%M'))
            if item.rounds:
                detail.append(f'{len(item.rounds)}회차')
            title = ' · '.join(detail)
            first_round = item.rounds[0] if basis == 'round' and item.rounds else ''
            row = st.container(key='library_active_report') if active else st
            row.button(title, key=_item_key(report.id), type='tertiary', icon=':material/check:' if active else ':material/description:',
                       on_click=_choose, args=(report.id, first_round), width='content', wrap=False, help=report.title)
            if item.excerpt:
                st.caption(item.excerpt)
    if page_count > 1:
        previous, position, next_page = st.columns([1, 2, 1], vertical_alignment='center')
        previous.button('이전', disabled=page == 0, on_click=_page, args=(-1,), key='library_prev')
        position.caption(f'{page + 1} / {page_count}')
        next_page.button('다음', disabled=page + 1 >= page_count, on_click=_page, args=(1,), key='library_next')
