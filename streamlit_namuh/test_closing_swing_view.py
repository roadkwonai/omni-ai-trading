import os

from streamlit.testing.v1 import AppTest


def page():
    import os
    from pathlib import Path
    from closing_swing_view import render
    render(Path(os.environ['CLOSING_TEST_ROOT']))


def test_empty_and_loaded_read_only(tmp_path, monkeypatch):
    import closing_swing as C
    monkeypatch.setenv('CLOSING_TEST_ROOT', os.fspath(tmp_path))
    app = AppTest.from_function(page).run()
    assert not app.exception
    assert app.info
    C.save(tmp_path / 'market-research.sqlite3', '2026-11-30', 'replay',
           [{'slot': '15:10', 'route': 'krx_entry', 'symbol': '005930', 'status': 'unknown',
             'observed_at': '2026-11-30T15:10:00+09:00', 'reasons': ['price'], 'evidence': {}}])
    app = app.run()
    assert not app.exception
    assert '005930' in str(app.dataframe[0].value)
    assert '자료 부족' in str(app.dataframe[0].value)


def test_version_filter_keeps_previous_replay_separate(tmp_path, monkeypatch):
    import closing_swing as C
    monkeypatch.setenv('CLOSING_TEST_ROOT', os.fspath(tmp_path))
    db = tmp_path / 'market-research.sqlite3'
    row = {'slot': '15:10', 'route': 'krx_entry', 'symbol': '005930', 'status': 'unknown',
           'observed_at': '2026-11-30T15:10:00+09:00', 'reasons': ['price'], 'evidence': {}}
    C.save(db, '2026-11-30', 'replay', [row], version='v1')
    C.save(db, '2026-11-30', 'replay', [{**row, 'symbol': '069500'}], version='v1.1')
    app = AppTest.from_function(page).run()
    selector = next(widget for widget in app.selectbox if widget.label == '검증 버전')
    assert selector.value == 'v1.1'
    assert set(app.dataframe[0].value['종목']) == {'069500'}
    selector.select('v1').run()
    assert not app.exception
    assert set(app.dataframe[0].value['종목']) == {'005930'}
