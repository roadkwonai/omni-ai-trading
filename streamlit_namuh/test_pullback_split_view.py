import json
import os

from streamlit.testing.v1 import AppTest


def page():
    import os
    from pathlib import Path
    from pullback_split_view import render
    render(Path(os.environ['PULLBACK_TEST_ROOT']))


def test_absent_and_invalid_report_are_visible(tmp_path, monkeypatch):
    monkeypatch.setenv('PULLBACK_TEST_ROOT', os.fspath(tmp_path))
    app = AppTest.from_function(page).run()
    assert not app.exception
    assert '없습니다' in app.info[0].value
    (tmp_path / 'pullback-split-report.json').write_text('{', encoding='utf-8')
    app.run()
    assert not app.exception
    assert app.warning


def test_report_displays_unknown_values_and_stages(tmp_path, monkeypatch):
    monkeypatch.setenv('PULLBACK_TEST_ROOT', os.fspath(tmp_path))
    report = {'day': '2026-12-01',
              'variants': {'current': {'net_krw': None, 'max_drawdown_krw': None, 'entries': 1, 'adds': 0, 'unverified': 1}},
              'positions': [{'symbol': '417200', 'variant': 'current', 'stages_filled': 1,
                             'stages_planned': 3, 'remaining_krw': 50000, 'status': 'unverified'}]}
    (tmp_path / 'pullback-split-report.json').write_text(json.dumps(report), encoding='utf-8')
    app = AppTest.from_function(page).run()
    assert not app.exception
    assert '2026-12-01' in app.caption[0].value
    assert '417200' in str(app.dataframe[1].value)
    assert '미확인' in str(app.dataframe[1].value)


def test_candidate_observations_show_unavailable_quote_without_fills(tmp_path, monkeypatch):
    monkeypatch.setenv('PULLBACK_TEST_ROOT', os.fspath(tmp_path))
    report = {'day': '2026-12-01', 'variants': {}, 'positions': [],
              'entry_candidates': [{'symbol': '417200', 'time': '2026-12-01T09:03:40+09:00',
                                    'opening': 'above_previous_close', 'pullback': 'unknown',
                                    'quote_state': 'unavailable', 'ask': None,
                                    'observation_reason': 'bar_time_semantics_unverified',
                                    'strict': 'unverified', 'level': 'observed'}]}
    (tmp_path / 'pullback-split-report.json').write_text(json.dumps(report), encoding='utf-8')
    app = AppTest.from_function(page).run()
    assert not app.exception
    assert '417200' in str(app.dataframe[0].value)
    assert '미확인' in str(app.dataframe[0].value)
    assert app.dataframe[0].value['자료 상태'].tolist() == ['분봉 종료 시각 미검증']
    assert any('관찰' in c.value for c in app.caption)


def test_invalid_candidates_show_warning(tmp_path, monkeypatch):
    monkeypatch.setenv('PULLBACK_TEST_ROOT', os.fspath(tmp_path))
    (tmp_path / 'pullback-split-report.json').write_text(
        json.dumps({'day': '2026-12-01', 'variants': {}, 'positions': [],
                    'entry_candidates': [{'symbol': ['417200']}]}), encoding='utf-8')
    app = AppTest.from_function(page).run()
    assert not app.exception
    assert app.warning


def test_report_is_parsed_once_then_invalidated_on_atomic_replacement(tmp_path, monkeypatch):
    monkeypatch.setenv('PULLBACK_TEST_ROOT', os.fspath(tmp_path))
    path = tmp_path / 'pullback-split-report.json'
    report = {'day': '2026-12-01', 'variants': {}, 'positions': []}
    path.write_text(json.dumps(report), encoding='utf-8')
    reads = []
    original = json.load

    def count(file, *args, **kwargs):
        if getattr(file, 'name', '') == str(path):
            reads.append(file.name)
        return original(file, *args, **kwargs)

    monkeypatch.setattr(json, 'load', count)
    app = AppTest.from_function(page).run()
    app.run()
    assert len(reads) == 1
    replacement = tmp_path / 'next.json'
    replacement.write_text(json.dumps({**report, 'day': '2026-12-02'}), encoding='utf-8')
    old = path.stat()
    os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
    replacement.replace(path)
    app.run()
    assert len(reads) == 2
    assert '2026-12-02' in app.caption[0].value


def test_partial_candidate_report_shows_discarded_records(tmp_path, monkeypatch):
    monkeypatch.setenv('PULLBACK_TEST_ROOT', os.fspath(tmp_path))
    report = {'day': '2026-12-01', 'variants': {}, 'positions': [],
              'entry_status': 'partial', 'entry_discarded_candidates': 2, 'entry_candidates': []}
    (tmp_path / 'pullback-split-report.json').write_text(json.dumps(report), encoding='utf-8')
    app = AppTest.from_function(page).run()
    assert not app.exception
    assert '2건' in app.warning[0].value
    assert all('저장된 후보 관찰이 없습니다' not in info.value for info in app.info)
