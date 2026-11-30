"""Shared Markdown reader for dashboard reports and trading journals."""
from __future__ import annotations

import json
from functools import lru_cache
from math import isfinite
import re

import streamlit as st

from report_figures import chart_block, color_report_moves, for_streamlit, format_report_markdown, inline_text, table_rows
from theme import market_table_tones
from journal_template import DAY

_REMOTE_IMAGE = re.compile(r'!\[([^\]\n]*)\]\((https?://[^\s)]+)(?:\s+"[^"\n]*")?\)', re.I)
_TABLE_ROWS = r'(?:^[ \t]*\|[^\n]*(?:\n|$))+'
_BODY_BLOCK = re.compile(
    r'^```chart[ \t]*\n(?P<chart>[\s\S]*?)^```[ \t]*$'
    r'|(?P<materials>^[ \t]*\|[ \t]*구분[ \t]*\|[ \t]*종목[ \t]*\|[ \t]*재료[ \t]*\|[ \t]*제목[ \t]*\|[ \t]*\n'
    + _TABLE_ROWS + ')'
    r'|(?P<overnight>^[ \t]*\|[ \t]*지표[ \t]*\|[ \t]*기준일[ \t]*\|[ \t]*종가[ \t]*\|[ \t]*등락[ \t]*\|[ \t]*\n'
    + _TABLE_ROWS + ')',
    re.M,
)

_READING = '''<style>
:is(.st-key-library_prose, .st-key-journal_prose) [data-testid="stMarkdownContainer"] :is(p, ul, ol, blockquote) { line-height: 1.72; }
:is(.st-key-library_prose, .st-key-journal_prose) [data-testid="stMarkdownContainer"] h2 {
  font-size: 1.42rem; margin-block: 1.25rem .7rem;
}
:is(.st-key-library_prose, .st-key-journal_prose) [data-testid="stMarkdownContainer"] hr { margin-block: 1.8rem 1rem; opacity: .55; }
:is(.st-key-library_prose, .st-key-journal_prose) [data-testid="stMarkdownContainer"] hr + h2 { margin-block-start: .5rem; }
:is(.st-key-library_prose, .st-key-journal_prose) [data-testid="stMarkdownContainer"] h3 { font-size: 1.15rem; margin-block-start: 1.35rem; }
:is(.st-key-library_prose, .st-key-journal_prose) [data-testid="stMarkdownContainer"] li + li { margin-block-start: .3em; }
:is(.st-key-library_prose, .st-key-journal_prose) tbody tr:nth-child(even) { background: color-mix(in srgb, currentColor 4%, transparent); }
:is(.st-key-library_prose, .st-key-journal_prose) [class*="st-key-library_materials_"] :is(th, td):first-child {
  min-inline-size: 3.5rem; white-space: nowrap;
}
</style>'''
_TRADE_SECTION = re.compile(rf'^(## {re.escape(dict(DAY)["charts"])}[ \t]*)\n([\s\S]*?)(?=^## |\Z)', re.M)


@lru_cache(maxsize=32)
def report_markup(text):
    # Media is fetched only after the reader follows a source link.
    text = _REMOTE_IMAGE.sub(lambda m: f'[{m[1] or "이미지 열기"}]({m[2]})', text)
    return for_streamlit(color_report_moves(text))


def _overnight_chart(table):
    import altair as alt

    _, rows = next(table_rows(table), ([], []))
    points = []
    for metric, day, close, change in rows:
        if not (metric and change.endswith('%')):
            continue
        try:
            value = float(change[:-1].replace('−', '-').replace(',', ''))
        except ValueError:
            continue
        if isfinite(value):
            direction = '상승' if value > 0 else '하락' if value < 0 else '보합'
            points.append({'지표': metric, '기준일': day, '종가': close, '등락률': value, '표시': f'{value:+.2f}%', '방향': direction})
    if len(points) < 2:
        return
    red, blue = (style.removeprefix('color:') for style in market_table_tones())
    low = min(0.0, *(point['등락률'] for point in points))
    high = max(0.0, *(point['등락률'] for point in points))
    padding = max(.35, (high - low) * .14)
    axis = alt.X('등락률:Q', title='전일 대비 (%)', scale=alt.Scale(domain=[low - padding, high + padding]),
                 axis=alt.Axis(tickCount=5))
    base = alt.Chart(alt.Data(values=points)).encode(
        x=axis, y=alt.Y('지표:N', title=None, sort=None, axis=alt.Axis(labelLimit=140)),
        tooltip=['지표:N', '기준일:N', '종가:N', alt.Tooltip('표시:N', title='등락률')],
    )
    bars = base.mark_bar(size=13, cornerRadius=2).encode(color=alt.Color(
        '방향:N', scale=alt.Scale(domain=['상승', '하락', '보합'], range=[red, blue, '#64748b']), legend=None))
    labels = base.encode(text='표시:N')
    zero = alt.Chart(alt.Data(values=[{'zero': 0}])).mark_rule(color='#94a3b8').encode(x='zero:Q')
    chart = (zero + bars + labels.transform_filter(alt.datum['등락률'] >= 0).mark_text(align='left', dx=5)
             + labels.transform_filter(alt.datum['등락률'] < 0).mark_text(align='right', dx=-5)).properties(height=alt.Step(25))
    st.altair_chart(chart, width='stretch', key='library_overnight_chart', alt='밤사이 시장 주요 지표의 등락률 비교')


def _embedded_chart(source):
    import altair as alt

    try:
        spec = json.loads(source)
        title = str(spec.get('title', ''))
        unit = str(spec.get('unit', ''))
        if spec.get('type') != 'line':
            if markup := chart_block(source):
                st.html(markup)
            return
        points = [{'계좌': str(series['name']), '구간': str(label), '값': float(value)}
                  for series in spec['series'] for label, value in series['points'] if isfinite(float(value))]
    except (KeyError, TypeError, AttributeError, ValueError):
        st.caption('리포트 차트 데이터를 읽을 수 없습니다.')
        return
    if not points:
        return
    labels = list(dict.fromkeys(point['구간'] for point in points))
    shown = labels[::max(1, (len(labels) + 6) // 7)]
    axes = alt.Chart(alt.Data(values=points)).encode(
        x=alt.X('구간:O', sort=labels, title=None, axis=alt.Axis(values=shown, labelAngle=0)),
        y=alt.Y('값:Q', title=unit or None), color=alt.Color('계좌:N', legend=alt.Legend(orient='top', title=None)),
        tooltip=['구간:O', '계좌:N', alt.Tooltip('값:Q', title=unit or '값', format='+,.0f')],
    )
    baseline = alt.Chart(alt.Data(values=[{'zero': 0}])).mark_rule(color='#94a3b8', strokeDash=[4, 4]).encode(y='zero:Q')
    chart = baseline + axes.mark_line(point=len(labels) <= 20)
    st.altair_chart(chart.properties(title=title, height=205), width='stretch', alt=title or '리포트 추이 차트')


def _chart_sources(text):
    return [match['chart'] for match in _BODY_BLOCK.finditer(text) if match['chart'] is not None]


def _render_body(body, summary, *, premarket, show_title):
    if not show_title:
        body = re.sub(r'\A[ \t\n]*# [^\n]+\n+', '', body, count=1)
    intro, _, rest = body.partition('\n\n')
    if summary and intro.startswith('>'):
        quote = re.sub(r'^>[ \t]*', '', intro, flags=re.M)
        if inline_text(quote).split() == inline_text(summary).split():
            body = rest
    cursor = 0
    chart_shown = False
    for index, match in enumerate(_BODY_BLOCK.finditer(body)):
        if text := body[cursor:match.start()].strip():
            st.markdown(report_markup(text))
        if match['materials']:
            with st.container(key=f'library_materials_{index}'):
                st.markdown(report_markup(match['materials']))
        elif match['overnight']:
            if premarket and not chart_shown:
                _overnight_chart(match['overnight'])
                chart_shown = True
            st.markdown(report_markup(match['overnight']))
        else:
            _embedded_chart(match['chart'])
        cursor = match.end()
    if text := body[cursor:].strip():
        st.markdown(report_markup(text))


def render_report_body(body, summary='', *, premarket=False, journal=False, show_title=False, trade_section=None,
                       chart_fallback=None):
    from journal_trade_results import without_markers, without_table

    st.html(_READING)
    body = without_markers(without_table(body) if trade_section else body)
    body = format_report_markdown(body)
    show_title = show_title or journal
    with st.container(key='journal_prose' if journal else 'library_prose'):
        if chart_fallback and not _chart_sources(body):
            sources = _chart_sources(chart_fallback() or '')
            if sources and journal and body.startswith('# '):
                title, _, body = body.partition('\n')
                st.markdown(report_markup(title))
            for source in sources:
                _embedded_chart(source)
        match = _TRADE_SECTION.search(body) if trade_section else None
        if not match:
            _render_body(body, summary, premarket=premarket, show_title=show_title)
            return
        _render_body(body[:match.start()], summary, premarket=False, show_title=show_title)
        content = re.sub(r'\n+[ \t]*---[ \t]*\s*\Z', '', match[2]).strip()
        detail = re.search(r'^### ', content, re.M)
        overview = content[:detail.start()].strip() if detail else content
        st.markdown(report_markup(f'{match[1]}\n\n{overview}'))
        trade_section()
        if detail:
            original = st.expander('종목·계좌별 원문 분석', icon=':material/description:', on_change='rerun', key='journal_original_trade')
            if original.open:
                original.markdown(report_markup(content[detail.start():]))
        if rest := body[match.end():]:
            _render_body('---\n\n' + rest, '', premarket=False, show_title=False)
