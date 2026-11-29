from datetime import date
from types import SimpleNamespace

from streamlit.testing.v1 import AppTest

import report_pages as rp


def _app():
    from pathlib import Path
    import report_pages_view
    report_pages_view.render(Path('/nonexistent-runtime'))


def seed(tmp_path, monkeypatch):
    import report_pages as rp
    monkeypatch.setattr(rp, 'DB', tmp_path / 'rp.sqlite3')
    monkeypatch.setattr(rp, 'SITE', tmp_path / 'site')
    monkeypatch.setattr(rp, 'settings', lambda env=None: {'repo': '', 'url': '', 'branch': 'gh-pages', 'push': False, 'token': 'x',
                                                          'missing': ['REPORT_PAGES_REPO'], 'ready': False})
    with rp.connect() as con:
        for rid, kind, key, gen, pub, send, err in (
                ('journal:2026-11-17', 'journal', '2026-11-17', 'ok', 'not_configured', 'pending', None),
                ('premarket:2026-11-16', 'premarket', '2026-11-16', 'ok', 'ok', 'failed', 'Discord 거절(4xx: 웹훅 주소 확인)'),
                ('journal-period:2026-10', 'journal-period', '2026-10', 'failed', None, 'pending', None)):
            con.execute('INSERT INTO reports (id, kind, key, title, summary, channel, gen_status, publish_status, send_status, send_error, text, html_path) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', (rid, kind, key, f'{kind} {key}', '요약', 'realtime', gen, pub, send, err, '인버스 본문', ''))
            rp.event(con, rid, 'send', send != 'failed', err or '')


def test_report_tab_loads_history_only_when_open_and_keeps_selection(tmp_path, monkeypatch):
    import report_pages_view as view

    seed(tmp_path, monkeypatch)
    view.load.clear()
    view.load_history.clear()
    history = rp.history
    calls = []

    def read_history(**kwargs):
        calls.append(kwargs)
        return history(**kwargs)

    monkeypatch.setattr(rp, 'history', read_history)
    dataframe = view.st.dataframe
    next_rows = []

    def select_row(data, **kwargs):
        result = dataframe(data, **kwargs)
        if kwargs.get('key') == 'rp_table' and next_rows:
            return SimpleNamespace(selection=SimpleNamespace(rows=[next_rows.pop()]))
        return result

    monkeypatch.setattr(view.st, 'dataframe', select_row)
    at = AppTest.from_function(_app, default_timeout=60).run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ['리포트 목록', '발송·작업 이력', '발행 대상·일정']
    listing = at.dataframe[0].value
    assert len(listing) == 3 and set(listing['Discord 발송']) == {'대기', '실패'}
    assert 'Discord 거절' in ' '.join(listing['사유'])
    assert any('REPORT_PAGES_REPO' in i.value for i in at.info)
    next_rows.append(0)
    at.text_input(key='rp_q').input('인버스').run()
    assert any(button.label == '다시 생성' for button in at.button)
    assert not calls
    at.session_state['rp_section'] = '발송·작업 이력'
    at.run()
    assert not at.exception and len(at.dataframe[0].value) == 3
    assert calls == [{'limit': 3000}]
    at.session_state['rp_section'] = '발행 대상·일정'
    at.run()
    plan = at.dataframe[0].value
    assert len(plan) == len(rp.REPORTS) and {'매매일지', '장기투자 복기·감사'} <= set(plan['리포트'])
    at.session_state['rp_section'] = '리포트 목록'
    at.run()
    assert at.text_input(key='rp_q').value == '인버스'
    assert any(button.label == '다시 생성' for button in at.button)


def test_filters_by_text_kind_and_date():
    import report_pages_view as v
    rows = [{'id': 'journal:2026-11-17', 'kind': 'journal', 'key': '2026-11-17', 'title': '매매일지', 'summary': '인버스 손절', 'text': '',
             'gen_status': 'ok', 'publish_status': 'ok', 'send_status': 'sent', 'channel': 'realtime', 'url': 'https://x', 'gen_error': None,
             'publish_error': None, 'send_error': None},
            {'id': 'journal-period:2026-10', 'kind': 'journal-period', 'key': '2026-10', 'title': '10월', 'summary': '', 'text': '반도체',
             'gen_status': 'ok', 'publish_status': 'ok', 'send_status': 'sent', 'channel': 'realtime', 'url': None, 'gen_error': None,
             'publish_error': None, 'send_error': None}]
    frame = v.table(rows)
    assert list(v.filtered(frame, '인버스', [], '전체', '전체', None)['id']) == ['journal:2026-11-17']
    assert list(v.filtered(frame, '', ['기간 매매일지'], '전체', '전체', None)['id']) == ['journal-period:2026-10']
    assert list(v.filtered(frame, '', [], '2026', '10', None)['id']) == ['journal-period:2026-10']
    assert list(v.filtered(frame, '', [], '전체', '전체', date(2026, 11, 17))['id']) == ['journal:2026-11-17']


def test_preview_inlines_assets_without_relative_requests(tmp_path, monkeypatch):
    import report_pages_view as view

    monkeypatch.setattr(rp, 'SITE', tmp_path)
    assets = tmp_path / 'assets'
    assets.mkdir()
    (assets / 'report.css').write_text('main {}')
    (assets / 'theme.js').write_text('const theme = "light";')
    (assets / 'logo.png').write_bytes(b'logo')
    (assets / 'favicon.png').write_bytes(b'favicon')
    (tmp_path / 'journal.html').write_text(
        '<link rel="stylesheet" href="../../assets/report.css?v=1">'
        '<link rel="icon" href="../../assets/favicon.png">'
        '<link rel="preconnect" href="https://cdn.jsdelivr.net" crossorigin>'
        '<link rel="stylesheet" href="https://cdn.jsdelivr.net/font.css">'
        '<script src="../../assets/theme.js?v=1"></script><img src="../../assets/logo.png">')
    html = view.preview({'html_path': 'journal.html'})
    assert 'assets/' not in html and 'cdn.jsdelivr.net' not in html
    assert '<style>main {}</style>' in html and '<script>const theme = "light";</script>' in html
    assert 'src="data:image/png;base64,bG9nbw=="' in html
