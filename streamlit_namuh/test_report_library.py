from dataclasses import replace
from datetime import date, datetime, time
import sqlite3
from types import SimpleNamespace

from streamlit.testing.v1 import AppTest

import report_library as library
import report_pages


def _put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def test_catalog_joins_sources_and_searches_real_periods_and_rounds(tmp_path):
    runtime, repo = tmp_path / 'runtime', tmp_path / 'repo'
    shared = runtime / report_pages.REVIEWS
    _put(shared / 'journal-2026-11-27.md', '# 거래 복기\n\n삼성전자 매매 근거 (005930)')
    _put(shared / 'journal-2026-11-27.prev.md', '# 이전 초안')
    _put(shared / 'operations-audit-2026-11-27.md', '# 장중 매매 감사\n\n## 09:20 첫 감사\n해외 지표\n\n## 15:20 마지막 감사\n오후 체결 확인')
    _put(shared / 'operations-audit-2026-11-16.md', '# 이전 감사\n제목 형식이 다른 감사')
    _put(repo / 'guides' / 'setup.md', '# 설치 안내\n\n도움말 내용')
    path = runtime / 'nhplug' / 'report-pages.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript(report_pages.SCHEMA)
        db.executemany('INSERT INTO reports (id, kind, key, title, url, publish_status, published_at, text) VALUES (?,?,?,?,?,?,?,?)', [
            ('journal:2026-11-27', 'journal', '2026-11-27', '게시 제목', 'https://example.org/journal', 'ok',
             '2026-11-27T07:51:00+00:00', '공개 본문'),
            ('longterm-strategy:2026-W48', 'longterm-strategy', '2026-W48', '주간 전략', 'javascript:alert(1)', 'ok',
             '2026-11-27T16:59:00+09:00', '주간 공개 본문'),
        ])
    with sqlite3.connect(shared.parent / 'trading-journal.sqlite3') as db:
        db.execute('CREATE TABLE days (day TEXT PRIMARY KEY, data TEXT, updated TEXT)')
        db.execute('INSERT INTO days VALUES (?, ?, ?)', ('2026-11-27', '{"day":"2026-11-27"}', '1'))
    reports, warnings = library.catalog(runtime, repo)
    assert not warnings
    journal = next(item for item in reports if item.kind == 'journal')
    assert journal.title == '거래 복기' and journal.has_data
    assert journal.published_at == datetime(2026, 11, 27, 16, 51, tzinfo=library.KST)
    assert '매매 근거' in library.read_body(journal)
    assert '2026' in library.read_body(journal, data=True)
    assert [m.report.id for m in library.search(reports, query='삼성전자 ００５９３０')] == [journal.id]
    day = date(2026, 11, 27)
    assert [m.report.id for m in library.search(reports, basis='published', start=day, after=time(16, 50), before=time(16, 55))] == [journal.id]
    between = date(2026, 11, 25)
    weekly, = library.search(reports, start=between, end=between)
    assert weekly.report.key == '2026-W48' and weekly.report.public_url is None
    assert library.read_body(weekly.report) == '주간 공개 본문'
    audit, = library.search(reports, basis='round', start=day, after=time(12), query='오후 체결')
    assert audit.rounds == ('15:20',)
    assert '해외 지표' not in library.read_body(audit.report, round_at='15:20')
    earlier, = library.search(reports, kinds=('intraday-audit',), end=date(2026, 11, 16))
    assert '제목 형식' in library.read_body(earlier.report)
    guide, = library.search(reports, kinds=('guide-start',), query='도움말')
    assert guide.report.start is None
    assert len(reports) == 5


def test_period_boundaries():
    assert library.period('2026-02') == (date(2026, 2, 1), date(2026, 2, 28))
    assert library.period('2026-Q4') == (date(2026, 10, 1), date(2026, 12, 31))
    assert library.period('2026-H2') == (date(2026, 7, 1), date(2026, 12, 31))
    assert library.period('2026-W01') == (date(2025, 12, 29), date(2026, 1, 4))
    assert library.period('2026-13') == (None, None)


def test_published_filter_includes_the_entire_selected_end_minute():
    day = date(2026, 11, 27)
    reports = [library.Report('journal', str(i), f'보고서 {i}', published_at=datetime.combine(day, clock, library.KST))
               for i, clock in enumerate((time(16, 54, 59), time(16, 55, 42), time(16, 56)))]

    matches = library.search(reports, basis='published', start=day, end=day, after=time(16, 55), before=time(16, 55))
    assert [match.report.key for match in matches] == ['1']


def test_journal_body_and_account_summary_share_the_saved_revision(tmp_path, monkeypatch):
    import trading_journal as journal

    initial = {'day': '2026-11-27', 'books': {'paper': {}}}
    revised = {**initial, 'books': {'paper': {}, 'live-1': {}}}
    reads = iter((initial, revised))
    monkeypatch.setattr(journal, 'load', lambda key, db: next(reads))
    monkeypatch.setattr(journal, 'report_md', lambda record: str(len(record['books'])))
    report = library.Report('journal', initial['day'], '일지', has_data=True,
                            data_version='1', journal_db=tmp_path / 'journal.sqlite3')

    assert library.read_body(report, data=True) == '1'
    assert library.read_journal_record(report) == initial
    updated = replace(report, data_version='2')
    assert library.read_journal_record(updated) == revised
    assert library.read_body(updated, data=True) == '2'


def test_reader_uses_saved_chart_before_loading_fallback():
    def render(body):
        from report_reader import render_report_body

        def fetch_fallback():
            assert '"saved"' not in body
            return '```chart\n{"type":"line","title":"fallback","series":[{"name":"a","points":[["1",1]]}]}\n```'

        render_report_body(body, chart_fallback=fetch_fallback)

    body = '```chart\n{"type":"line","title":"saved","series":[{"name":"a","points":[["1",1]]}]}\n```'
    for text, title in [(body, 'saved'), ('# 리포트\n\n거래 요약', 'fallback')]:
        at = AppTest.from_function(render, args=(text,)).run()
        assert not at.exception
        chart, = at.get('vega_lite_chart')
        assert f'"title": "{title}"' in chart.proto.spec


def _app():
    import app

    app.main()


def test_saved_journal_and_publish_view_skip_automatic_sidebar_quotes(monkeypatch):
    import app
    import backup_view
    import journal_view
    import report_pages_view
    import skills_view

    requested = []
    monkeypatch.setattr(app, 'load_agent_config', lambda: SimpleNamespace(mcp_servers={'nhplug_readonly': {}, 'nhplug_paper': {}}))
    monkeypatch.setattr(app, 'MCPServerAdapter', lambda *args: None)
    monkeypatch.setattr(app, 'configured_account', lambda *args: 'paper')
    monkeypatch.setattr(app, 'sidebar_watchlist', lambda *args: {'KODEX 200': '069500'})
    monkeypatch.setattr(app, 'display_prices', lambda *args: requested.append(args) or {})
    monkeypatch.setattr(journal_view, 'render', lambda: None)
    monkeypatch.setattr(report_pages_view, 'render', lambda runtime: None)
    monkeypatch.setattr(skills_view, 'render', lambda runtime: None)
    monkeypatch.setattr(backup_view, 'render', lambda runtime: None)
    for tab, view, guide in [('매매일지', None, 'journal'), ('운영', '리포트 발행', 'report_publish'),
                             ('운영', '스킬', 'skills'), ('운영', '백업·이식', 'backup')]:
        at = AppTest.from_function(_app, default_timeout=20)
        at.query_params['tab'] = tab
        if view:
            at.query_params['view'] = view
        at.run()
        assert not at.exception
        assert at.button(key=f'guide_open_{guide}')
        if view:
            assert not any('ops_view' in warning.value for warning in at.warning)
        if guide == 'backup':
            at.sidebar.button(key='sidebar_guide_center').click().run()
            assert not at.exception
            assert at.selectbox(key='guide_screen').value == 'backup'
        if guide not in ('journal', 'report_publish'):
            continue
        assert any('시세는 요청할 때만' in caption.value for caption in at.caption)
        assert not requested
        next(button for button in at.button if button.label == '시세 새로고침').click().run()
        assert len(requested) == 1
        requested.clear()


def test_top_filters_combine_with_search_and_follow_document_links(tmp_path, monkeypatch):
    import app

    today = datetime.now(library.KST).date().isoformat()
    reviews = tmp_path / report_pages.REVIEWS
    _put(reviews / f'premarket-{today}.md', '# 장전 분석\n\n## 시장\n반도체 005930')
    _put(reviews / f'improvement-{today}.md', '# 장 마감 개선안\n\n## 분석\n반도체 005930')
    _put(reviews / f'operations-audit-{today}.md', '# 장중 감사\n\n## 09:20 감사\n다른 내용')
    monkeypatch.setattr(app, 'get_runtime_root', lambda: tmp_path)
    at = AppTest.from_function(_app, default_timeout=20)
    at.query_params['library'] = '1'
    at.run()

    at.text_input(key='library_query').input('반도체 005930').run()
    at.selectbox(key='library_filter_group').select('장전·매매').run()
    assert not at.exception
    assert at.selectbox(key='library_filter_kind').value == ''
    assert any(folder.label.startswith('장전·매매') for folder in at.expander)
    assert not any(folder.label.startswith('전략 개선') for folder in at.expander)
    at.selectbox(key='library_filter_kind').select('premarket').run()
    assert not at.exception
    assert at.query_params['kind'] == 'premarket'
    assert at.query_params['group'] == '장전·매매'
    branch = next(folder for folder in at.expander if folder.key == 'library_kind_premarket')
    assert len([button for button in branch.button if (button.key or '').startswith('library_item_')]) == 1
    assert not any(folder.key == 'library_kind_journal' for folder in at.expander)
    document = next(button for button in branch.button if (button.key or '').startswith('library_item_'))
    document.click().run()
    assert any('반도체 005930' in node.value for node in at.markdown)

    at.selectbox(key='library_filter_group').select('전략 개선').run()
    assert at.selectbox(key='library_filter_kind').value == ''
    assert at.text_input(key='library_query').value == '반도체 005930'
    assert not at.query_params.get('doc')
    at.selectbox(key='library_filter_kind').select('improvement').run()
    assert at.query_params['kind'] == 'improvement'
    assert any(folder.key == 'library_kind_improvement' for folder in at.expander)
    next(button for button in at.button if button.label == '필터 초기화').click().run()
    assert at.selectbox(key='library_filter_group').value == '전체 리포트'
    assert at.selectbox(key='library_filter_kind').value == ''
    assert at.text_input(key='library_query').value == ''

    at.text_input(key='library_query').input('결과가없는검색문구').run()
    assert not at.exception
    assert any('검색어' in node.value and '필터' in node.value for node in at.info)
    assert any(button.label == '기간 넓히기' for button in at.button)
    assert not any('카테고리를 펼쳐' in node.value for node in at.caption)


def test_dashboard_library_opens_and_reads_without_nh(tmp_path, monkeypatch):
    import app
    import ask_ai
    import guides

    def fail_nh():
        raise AssertionError('the report route must never load NH configuration')

    today = datetime.now(library.KST).date().isoformat()
    _put(tmp_path / report_pages.REVIEWS / f'premarket-{today}.md',
         '# 통합 장전 분석\n\n## 시나리오\n검색할 종목 내용\n\n## 밤사이 시장\n\n'
         '| 지표 | 기준일 | 종가 | 등락 |\n|---|---|---|---|\n'
         '| 나스닥100 | 2026-11-25 | 26,046.90 | -0.64% |\n'
         '| VIX | 2026-11-25 | 28.29 | +7.32% |\n')
    _put(tmp_path / report_pages.REVIEWS / f'operations-audit-{today}.md',
         '# 장중 매매·차단 감사\n' + ''.join(f'\n## {hour:02d}:20 점검\n' for hour in range(9, 15)))
    monkeypatch.setattr(app, 'get_runtime_root', lambda: tmp_path)
    monkeypatch.setattr(app, 'load_agent_config', fail_nh)
    at = AppTest.from_function(_app, default_timeout=20)
    at.query_params['library'] = '1'
    at.run()
    assert not at.exception
    assert not at.error
    tab = next(tab for tab in at.tabs if tab.label == '리포트')
    assert any(node.value == '리포트' for node in tab.header)
    assert any(node.value == 'Omni AI Trading' for node in at.title)
    assert at.sidebar.button(key='sidebar_guide_center')
    with monkeypatch.context() as isolated:
        isolated.setattr(guides, 'values', fail_nh)
        isolated.setattr(ask_ai, 'guide_questions', lambda _key: fail_nh())
        at.button(key='guide_open_report_library').click().run()
        assert not at.exception
        assert at.selectbox(key='guide_screen').value == 'report_library'
        at.run()
    assert not at.exception
    assert at.selectbox(key='guide_screen').value == 'report_library'
    assert any('날짜 기준' in node.value and '감사 회차' in node.value for node in at.markdown)
    del at.session_state['dialog_open']
    at.run()
    assert any(folder.label == '장전·매매' for folder in at.expander)
    assert not any((button.key or '').startswith(('library_item_', 'library_kind_')) for button in at.button)
    at.query_params['group'] = '장전·매매'
    at.run()
    assert not at.exception
    assert any(folder.key == 'library_kind_premarket' for folder in at.expander)
    assert not any((button.key or '').startswith('library_item_') for button in at.button)
    at.query_params['kind'] = 'premarket'
    at.run()
    assert not at.exception
    branch = next(folder for folder in at.expander if folder.key == 'library_kind_premarket')
    document = next(button for button in branch.button if (button.key or '').startswith('library_item_'))
    document.click().run()
    assert not at.exception
    assert any('검색할 종목 내용' in node.value for node in at.markdown)
    assert any(':blue[-0.64%]' in node.value and ':red[+7.32%]' in node.value for node in at.markdown)
    assert len(at.get('vega_lite_chart')) == 1
    assert all(button.label != '대시보드로 돌아가기' for button in at.button)
    at.query_params['kind'] = 'intraday-audit'
    at.run()
    audit = next(folder for folder in at.expander if folder.key == 'library_kind_intraday-audit')
    audit_row = next(button for button in audit.button if (button.key or '').startswith('library_item_'))
    assert audit_row.label == f"{today.replace('-', '.')} · 6회차"
    assert audit_row.proto.wrap is False and audit_row.proto.help == '장중 매매·차단 감사'
    at.query_params['tab'] = '종합 현황'
    at.run()
    assert at.session_state['main_tab'] == '종합 현황'
    assert 'library' not in at.query_params
