"""매매일지 → 장기투자 (user 2026-11-17, docs/longterm-live-account-plan.md 3): the masters' macro view of the market,
the long-term trade journal (engine decisions, NAV of the virtual book and its shadows, the long-term accounts' fills)
and the day's strategy report. Read live from the engine's folder, so a revised report shows at once."""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import streamlit as st

from report_reader import report_markup

import vibe_longterm as L


def report_keys(day):
    """The report keys that cover a day: the day, its ISO week and its month."""
    d = date.fromisoformat(day)
    year, week, _ = d.isocalendar()
    return [day, f'{year}-W{week:02d}', day[:7]]


def read_report(key, folder):
    """(md text, json dict) of one strategy report, or None."""
    from longterm_report import paths
    md, js = paths(key, folder)
    if not md.exists():
        return None
    try:
        doc = json.loads(js.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        doc = {}
    return md.read_text(encoding='utf-8'), doc if isinstance(doc, dict) else {}


def _rows(root, sql, args):
    path = Path(root) / 'longterm.sqlite3'
    if not path.exists():
        return []
    from sqlite_ro import ro_connect
    with ro_connect(path) as db:
        return db.execute(sql, args).fetchall()


def day_data(day, root=L.ROOT):
    """{reports: {key: (md, json)}, decisions: [...], nav: {book: (value, previous)}, contributed, contributed_before, macro}
    of one day; contributed is the 적립식 money paid in by that day (and by the day before), not a book."""
    folder = Path(root) / 'reports'
    reports = {k: r for k in report_keys(day) if (r := read_report(k, folder))}
    cols = ('time', 'kind', 'regime', 'mode', 'modules', 'reason')
    decisions = [dict(zip(cols, r)) for r in _rows(root, f"SELECT {', '.join(cols)} FROM decisions WHERE day=? ORDER BY rowid", (day,))]
    nav = {}
    for book, value, previous in _rows(root, """SELECT book, value, (SELECT value FROM nav p WHERE p.book=n.book AND p.day<n.day
                                                 ORDER BY p.day DESC LIMIT 1) FROM nav n WHERE day=?""", (day,)):
        nav[book] = (value, previous)
    paid, paid_before = nav.pop(L.CONTRIBUTED, (0, 0))
    found = _rows(root, "SELECT indicators FROM decisions WHERE day=? AND kind='macro' ORDER BY rowid DESC LIMIT 1", (day,))
    return {'reports': reports, 'decisions': decisions, 'nav': nav, 'contributed': paid, 'contributed_before': paid_before or 0,
            'macro': json.loads(found[0][0]) if found and found[0][0] else None}


def day_change(data, book):
    """A book's NAV change from its previous record less the 적립식 money paid in between (None without a previous one)."""
    value, previous = data['nav'][book]
    return None if not previous else value - previous - (data['contributed'] - data['contributed_before'])


def period_data(start, end, root=L.ROOT):
    """{nav: [(day, book, value)], contributed: {day: paid in by then}, regimes: [(day, regime)] changes only,
    reports: [key]} between two days."""
    from vibe_longterm_view import nav_history
    nav, contributed = nav_history(root, start, end)
    regimes, last = [], None
    for day, regime in _rows(root, "SELECT day, regime FROM decisions WHERE day BETWEEN ? AND ? AND regime IS NOT NULL ORDER BY rowid", (start, end)):
        if regime != last:
            regimes.append((day, regime))
            last = regime
    folder = Path(root) / 'reports'
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    keys = {k for n in range((last - first).days + 1) for k in report_keys((first + timedelta(days=n)).isoformat())[1:]}
    return {'nav': nav, 'contributed': contributed, 'regimes': regimes,
            'reports': sorted(k for k in keys if (folder / f'strategy-{k}.md').exists())}


def _modules(text):
    try:
        keys = json.loads(text) if text else []
    except ValueError:
        return str(text)
    return ', '.join(L.MODULES[k][0] for k in keys if k in L.MODULES) if isinstance(keys, list) else ''


def masters_view(md, doc):
    """거장의 거시 시황: the report's macro section, its conclusion and one card per master."""
    import longterm_template as T
    if doc.get('summary'):
        st.markdown(report_markup(f"> **요약**  \n> {doc['summary']}"))
    macro = (doc.get('sections') or {}).get('거시 시황') or T.section_body(md, '거시 시황')
    if macro:
        st.markdown('##### 거시 시황')
        st.markdown(report_markup(macro))
    masters = doc.get('masters') or {}
    if masters:
        st.markdown('##### 거장별 시각')
        for key, text in masters.items():
            name, title = (L.MODULES.get(key) or (key, ''))[:2]
            with st.container(border=True):
                st.markdown(report_markup(f'**{name}** · {title}\n\n{text}'))


def account_summary(data):
    """The actual virtual book at this close, net of contributions where recorded."""
    nav = data['nav']
    if 'actual' not in nav:
        st.caption('이날 가상 계좌의 순자산 기록이 없습니다.')
        return
    assets, previous = nav['actual']
    contributed = data.get('contributed') or 0
    principal = L.CAPITAL + contributed
    gain = assets - principal
    change = day_change(data, 'actual')
    with st.container(border=True):
        st.markdown('**장기투자 가상 계좌 · 당일 마감**')
        st.markdown(f'### {assets:,.0f}원')
        st.markdown(report_markup(f'원금·적립 대비 **{gain:+,.0f}원** · {gain / principal * 100:+.2f}%'))
        if change is not None and previous:
            st.markdown(report_markup(f'직전 기록 대비 **{change:+,.0f}원** · {change / previous * 100:+.2f}%'))
        else:
            st.caption('직전 순자산 기록이 없어 일간 변동을 계산할 수 없습니다.')
        st.caption(f'기준 원금 {L.CAPITAL:,.0f}원 · 적립 누계 {contributed:,.0f}원 · 수수료 반영 · 세금 미반영')


def nav_chart(day, root):
    """Read only recorded values, ending on the selected trading day."""
    import altair as alt
    import pandas as pd
    from vibe_longterm_view import nav_history

    start = (date.fromisoformat(day) - timedelta(days=45)).isoformat()
    nav, _ = nav_history(root, start, day)
    labels = {'actual': '가상계좌', 'base': '기본 비교', 'auto': '자동 비교'}
    rows = [{'날짜': d, '표시일': d[5:].replace('-', '/'), '장부': labels[book], '순자산': value}
            for d, book, value in nav if book in {'actual', 'base', 'auto'}]
    if not rows:
        return
    frame = pd.DataFrame(rows)
    days = frame.sort_values('날짜')['표시일'].unique().tolist()
    ticks = days[::max(1, (len(days) + 7) // 8)]
    chart = alt.Chart(frame).mark_line(point=True).encode(
        x=alt.X('표시일:O', sort=days, title=None, axis=alt.Axis(values=ticks, labelAngle=0)),
        y=alt.Y('순자산:Q', title='순자산 (원)', scale=alt.Scale(zero=False), axis=alt.Axis(format=',.0f')),
        color=alt.Color('장부:N', title=None, legend=alt.Legend(orient='top')),
        tooltip=['날짜:T', '장부:N', alt.Tooltip('순자산:Q', format=',')],
    ).properties(height=220)
    st.altair_chart(chart, width='stretch', alt='장기투자 가상 계좌와 비교 장부의 기록 순자산 추이')
    st.caption('각 날짜에 기록된 순자산이며 적립금이 포함됩니다. 장부별 같은 날 기록만 표시합니다.')


def longterm_live_accounts(books):
    """Use the role recorded in that day's journal instead of today's assignment."""
    return tuple(key for key, book in books.items() if key.startswith('live-') and '장기투자' in (book.get('label') or ''))


def live_balance_chart(items, day, runtime):
    import altair as alt
    from journal_account_summary import live_asset_history

    end = date.fromisoformat(day)
    start = end - timedelta(days=45)
    values = [{'날짜': stamp.isoformat(), '계좌': row['label'], '총자산': assets}
              for row, _ in items for stamp, assets in live_asset_history(runtime, row['key'], start, end).items()]
    if not values:
        st.caption('이 구간에 저장된 실계좌 잔고가 없습니다.')
        return
    chart = alt.Chart(alt.Data(values=values)).mark_line(point=True).encode(
        x=alt.X('날짜:T', title=None, axis=alt.Axis(format='%m/%d', tickCount=6)),
        y=alt.Y('총자산:Q', title='총자산 (원)', scale=alt.Scale(zero=False), axis=alt.Axis(format=',.0f')),
        color=alt.Color('계좌:N', legend=alt.Legend(orient='top', title=None)),
        tooltip=[alt.Tooltip('날짜:T', format='%Y-%m-%d'), '계좌:N', alt.Tooltip('총자산:Q', format=',.0f')],
    ).properties(height=185)
    st.altair_chart(chart, width='stretch', alt='장기투자 실계좌의 날짜별 마지막 저장 총자산')
    st.caption('각 날짜의 마지막 저장 총자산입니다. 해당 계좌의 전체 자산을 보여 줍니다.')


def journal_view(data, books):
    """장기투자 매매일지: the engine's decisions, NAV of the books and the long-term accounts' fills of the day."""
    nav = data['nav']
    account_summary(data)
    comparisons = []
    for book, (value, _) in nav.items():
        if book == 'actual':
            continue
        change = day_change(data, book)
        comparisons.append({'비교 장부': L.BOOK_LABELS.get(book, book), '순자산': f'{value:,.0f}원',
                            '직전 대비': f'{change:+,.0f}원' if change is not None else '기록 없음'})
    if comparisons:
        import pandas as pd
        from dialogs import _tone

        st.markdown('**비교 장부**')
        st.dataframe(pd.DataFrame(comparisons).style.map(_tone, subset=['직전 대비']), hide_index=True,
                     width='stretch', alt='가상 계좌 비교 장부 순자산과 변동')
    if data['decisions']:
        with st.expander(f"당일 판단 기록 · {len(data['decisions'])}건", icon=':material/receipt_long:'):
            st.dataframe([{'시각': str(r['time'])[11:16], '종류': L.DECISION_KINDS.get(r['kind'], r['kind']),
                           '국면': L.REGIMES.get(r['regime'], (r['regime'] or '—',))[0], '모드': L.MODES.get(r['mode'], r['mode'] or '—'),
                           '모듈': _modules(r['modules']), '사유': r['reason']} for r in data['decisions']],
                         hide_index=True, width='stretch', alt='장기투자 판단 기록')
    else:
        st.caption('이날 장기 엔진 결정 기록이 없습니다.')
    traded = [b for k, b in books.items() if (k == 'longterm' or '장기투자' in b.get('label', '')) and b.get('fills')]
    names = {a[0]: a[1] for a in L.ASSETS.values()}
    for book in traded:
        st.markdown(f"**{book['label']}** · 체결 {len(book['fills'])}건")
        st.dataframe([{'시각': str(f['time'])[11:16], '종목': f"{names.get(f['symbol'], f['symbol'])} ({f['symbol']})", '매수/매도': '매수' if f['side'] == 'BUY' else '매도',
                       '수량': f['qty'], '가격': f"{f['price']:,.0f}"} for f in book['fills']], hide_index=True, width='stretch', alt='장기투자 체결 기록')


def render_day(record, root=L.ROOT):
    from journal_account_summary import live_summaries
    from journal_account_view import live_cards

    day = record['day']
    data = day_data(day, root)
    daily = data['reports'].get(day)
    st.markdown('#### 장기투자 매매일지')
    books = record.get('books') or {}
    live = longterm_live_accounts(books)
    runtime = Path(root).parent
    items = live_summaries(record, runtime=runtime, keys=live) if live else []
    live_cards(items)
    if items:
        history = st.expander('실계좌 총자산 추이', icon=':material/show_chart:', key='longterm_live_nav', on_change='rerun')
        if history.open:
            with history:
                live_balance_chart(items, day, runtime)
    journal_view(data, books)
    nav_chart(day, root)
    view = ((record.get('perspective') or {}).get('views') or {}).get('longterm')
    if view:
        st.markdown('##### 매매일지 작성자의 장기 관점')
        st.markdown(report_markup(view))
    macro_section = st.expander('거시 시황과 거장별 시각', icon=':material/public:', on_change='rerun')
    if macro_section.open:
        with macro_section:
            if data['macro']:
                import longterm_macro
                st.markdown(report_markup('**아침 거시 배경** · ' + longterm_macro.brief(data['macro']).replace('\n', ' · ')))
            if daily:
                masters_view(*daily)
            else:
                st.caption('이날 장기투자 전략 리포트가 없습니다.')
    flow = st.expander('하루 기록 흐름', icon=':material/account_tree:', on_change='rerun')
    if flow.open:
        from guides import BUY, GUARD, INFO, WAIT, _dot, _node

        decisions = len(data['decisions'])
        trades = sum(len(book.get('fills') or ()) for key, book in (record.get('books') or {}).items()
                     if key == 'longterm' or '장기투자' in book.get('label', ''))
        nodes = ' '.join((_node('background', '거시 배경\n' + ('기록 있음' if data['macro'] else '기록 없음'), INFO),
                          _node('decision', f'엔진 판단\n{decisions}건', GUARD),
                          _node('trade', f'매수·매도 체결\n{trades}건', BUY),
                          _node('nav', '가상 순자산\n' + ('기록 있음' if 'actual' in data['nav'] else '기록 없음'), WAIT),
                          'background -> decision -> trade -> nav;'))
        with flow:
            import theme
            theme.graphviz(_dot(nodes, 'LR'), width='stretch')
            st.caption('선택한 날짜의 기록 흐름입니다. 엔진 판단과 체결은 각각 기록된 건수입니다.')
    st.markdown('#### 이날 매수·매도 근거')
    import longterm_evidence_view
    longterm_evidence_view.render(root, key=f'ltj_ev_{day}', day=day)
    for key, (md, doc) in data['reports'].items():
        with st.expander(f"전략 리포트 · {key}", expanded=False, icon=':material/description:'):
            if doc.get('scenarios'):
                st.markdown('**시나리오 대응**')
                st.dataframe([{'시나리오': s.get('name'), '트리거': s.get('trigger'), '대응': s.get('action')} for s in doc['scenarios']],
                             hide_index=True, width='stretch')
            st.download_button('리포트 .md 내려받기', md.encode('utf-8'), f'strategy-{key}.md', 'text/markdown',
                               icon=':material/download:', key=f'ltj_dl_{day}_{key}')
            st.markdown(report_markup(md))


def render_period(start, end, root=L.ROOT):
    import altair as alt
    import pandas as pd
    data = period_data(start, end, root)
    if data['nav']:
        frame = pd.DataFrame([{'날짜': d, '장부': L.BOOK_LABELS.get(b, b), '순자산': v} for d, b, v in data['nav']])
        st.altair_chart(alt.Chart(frame).mark_line(point=True).encode(
            x=alt.X('날짜:O', title=None), y=alt.Y('순자산:Q', title='순자산 (원)', scale=alt.Scale(zero=False)),
            color=alt.Color('장부:N', title=None), tooltip=['날짜', '장부', alt.Tooltip('순자산:Q', format=',')]).properties(height=260),
            width='stretch')
        paid = data['contributed']
        st.caption('가상 계좌와 두 비교 장부의 순자산(수수료 반영, 세금 미반영).'
                   + (f" 적립 누계 {paid[max(paid)]:,.0f}원이 순자산에 들어 있습니다(세 장부 같은 금액)." if paid else ''))
    else:
        st.caption('이 기간에 기록된 장기투자 순자산이 없습니다.')
    if data['regimes']:
        st.markdown('**국면 변화** · ' + ' → '.join(f"{d[5:]} {L.REGIMES.get(r, (r,))[0]}" for d, r in data['regimes']))
    folder = Path(root) / 'reports'
    for key in data['reports']:
        found = read_report(key, folder)
        if found:
            with st.expander(f'기간 전략 리포트 · {key}', icon=':material/description:'):
                st.markdown(report_markup(found[0]))
    if not data['reports']:
        st.caption('이 기간의 주간·월간 장기투자 리포트가 없습니다(금 16:50 주간 · 매월 1일 월간 예약 작업이 씁니다).')
