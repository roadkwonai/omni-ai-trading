from streamlit.testing.v1 import AppTest


def test_catalog_search_deep_link_and_lazy_evidence(tmp_path, monkeypatch):
    import strategy_evidence
    calls = []

    def recent(*args):
        calls.append(args)
        return '이 거래일에 해당 기록 없음', []

    monkeypatch.setattr(strategy_evidence, 'recent', recent)
    app = AppTest.from_string(
        f'from strategy_catalog_view import render\n'
        f'render({str(tmp_path)!r})'
    )
    app.query_params['flow'] = 'fade-study'
    app.run()
    assert not app.exception
    assert app.selectbox(key='catalog_flow').value == 'fade-study'
    assert not calls
    app.toggle(key='catalog_evidence').set_value(True).run()
    assert not app.exception
    assert len(calls) == 1
    app.text_input(key='catalog_search').set_value('없는 흐름').run()
    assert not app.exception
    assert len(calls) == 1
    assert any('일치하는 전략' in item.value for item in app.info)


def test_unknown_deep_link_keeps_catalog_usable(tmp_path):
    app = AppTest.from_string(f'from strategy_catalog_view import render\nrender({str(tmp_path)!r})')
    app.query_params['flow'] = '../../other-account'
    app.run()
    assert not app.exception
    assert app.selectbox(key='catalog_flow').value is None
    assert any('전략 ID' in item.value for item in app.info)


def test_dashboard_deep_link_loads_without_broker_configuration(tmp_path, monkeypatch):
    import app as dashboard
    import src.config.loader
    from unittest.mock import Mock

    broker_config = Mock(side_effect=AssertionError('broker configuration accessed'))
    monkeypatch.setattr(src.config.loader, 'load_agent_config', broker_config)
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path))
    app = AppTest.from_file(dashboard.__file__, default_timeout=20)
    app.query_params['tab'] = '전략 구조'
    app.query_params['flow'] = 'regular-entry'
    app.run()
    assert not app.exception
    assert app.selectbox(key='catalog_flow').value == 'regular-entry'
    assert not any('NH 연결 설정' in item.value for item in app.error)
    assert any('적용 모델 미확인' in item.value for item in app.caption)
    broker_config.assert_not_called()


def test_guide_and_phase_references_are_valid():
    import guides
    from strategy_catalog import FLOWS, stage

    for flow in FLOWS:
        assert flow.guide in guides.TOPICS
        assert flow.guide in guides.TOPIC_TEXT
        assert stage(flow)


def test_case_selection_stays_on_same_record_when_new_case_arrives(tmp_path):
    import json
    import sqlite3
    from datetime import datetime

    from strategy_evidence import KST

    day = datetime.now(KST).date()
    path = tmp_path / 'trading-ledger.sqlite3'
    with sqlite3.connect(path) as writer:
        writer.execute('CREATE TABLE events_v2(event,time,data)')
        writer.execute('INSERT INTO events_v2 VALUES (?,?,?)', (
            'blocked_entry_quote', f'{day}T09:02:00+09:00',
            json.dumps({'symbol': '005930', 'cycle_id': 'round-a', 'ask_price': 100})))
    ui = AppTest.from_string(f'from strategy_catalog_view import render\nrender({str(tmp_path)!r})')
    ui.query_params['flow'] = 'entry-protection'
    ui.run().toggle(key='catalog_evidence').set_value(True).run()
    assert not ui.exception
    identity = (1, f'{day}T09:02:00+09:00', 'blocked_entry_quote', '005930', 'round-a')
    ui.selectbox(key='catalog_case').select(identity).run()
    assert not ui.exception
    assert any('round-a' in item.value for item in ui.text)
    with sqlite3.connect(path) as writer:
        writer.execute('INSERT INTO events_v2 VALUES (?,?,?)', (
            'blocked_entry_quote', f'{day}T09:03:00+09:00',
            json.dumps({'symbol': '000660', 'cycle_id': 'round-b', 'ask_price': 200})))
        writer.execute('INSERT INTO events_v2 VALUES (?,?,?)', (
            'blocked_entry_quote', f'{day}T09:02:00+09:00',
            json.dumps({'symbol': '005930', 'cycle_id': 'round-a', 'reason': '같은 회차의 다른 기록'})))
    ui.run()
    assert not ui.exception
    assert ui.selectbox(key='catalog_case').value == identity
    assert not any('round-b' in item.value or '같은 회차의 다른 기록' in item.value for item in ui.text)


def test_new_strategy_link_is_selected_even_with_an_existing_search_filter(tmp_path):
    ui = AppTest.from_string(f'from strategy_catalog_view import render\nrender({str(tmp_path)!r})')
    ui.query_params['flow'] = 'fade-study'
    ui.run()
    ui.text_input(key='catalog_search').set_value('종가').run()
    ui.query_params['flow'] = 'regular-entry'
    ui.run()
    assert not ui.exception
    assert ui.text_input(key='catalog_search').value == ''
    assert ui.selectbox(key='catalog_flow').value == 'regular-entry'


def test_diagram_and_settings_share_one_snapshot_per_render(tmp_path, monkeypatch):
    from unittest.mock import Mock
    import guides
    import strategy_settings

    snapshot = Mock(wraps=strategy_settings.read_settings_snapshot)
    monkeypatch.setattr(strategy_settings, 'read_settings_snapshot', snapshot)
    monkeypatch.setattr(guides, 'topic_view', Mock())
    monkeypatch.setattr(guides, 'diagram', Mock())
    ui = AppTest.from_string(f'from strategy_catalog_view import render\nrender({str(tmp_path)!r})')
    ui.query_params['flow'] = 'calendar'
    ui.run()
    snapshot.reset_mock()
    ui.toggle(key='catalog_diagram').set_value(True).run()
    assert not ui.exception
    snapshot.assert_called_once()
    assert guides.diagram.call_count == 1


def test_watchlist_labels_explain_archive_and_sharing(tmp_path, monkeypatch):
    import strategy_evidence

    monkeypatch.setattr(strategy_evidence, 'watchlist_snapshots', lambda *args, **kwargs: ('기록 확인', [
        {'선정 시각': '2026-12-01T08:51:01.1+09:00', '구간': '장전 추정 · 구버전', '선정 종목': '005930'},
    ]))
    ui = AppTest.from_string(f'from strategy_catalog_view import render\nrender({str(tmp_path)!r})')
    ui.query_params['flow'] = 'premarket'
    ui.run()
    assert not ui.exception
    assert ui.toggle(key='catalog_evidence').label == '관심종목 선정 기록 보기'
    assert any(e.label == '전략 공유 주소' for e in ui.expander)
    assert not any('이 전략 링크 열기' in str(link.proto) for link in ui.get('link_button'))
    ui.toggle(key='catalog_evidence').set_value(True).run()
    assert not ui.exception
    assert any('선정 결과' in item.value for item in ui.caption)
    assert '08:51:01' in str(ui.dataframe[0].value)
    assert '삼성전자 (005930)' in str(ui.dataframe[0].value)


def test_same_second_events_allow_opening_each_record(tmp_path, monkeypatch):
    from datetime import datetime
    import strategy_evidence

    stamp = datetime.now(strategy_evidence.KST).replace(microsecond=0).isoformat()
    rows = [
        dict(record_id=i, time=stamp, event='blocked_entry_quote', symbol='005930', cycle_id='same-cycle', reason=reason)
        for i, reason in [(2, '두 번째 사유'), (1, '첫 번째 사유')]
    ]
    monkeypatch.setattr(strategy_evidence, 'recent', lambda *args: ('기록 확인', rows))
    ui = AppTest.from_string(f'from strategy_catalog_view import render\nrender({str(tmp_path)!r})')
    ui.query_params['flow'] = 'entry-protection'
    ui.run().toggle(key='catalog_evidence').set_value(True).run()
    picker = ui.selectbox(key='catalog_case')
    assert len(set(picker.options)) == 2
    picker.select((1, stamp, 'blocked_entry_quote', '005930', 'same-cycle')).run()
    assert any('첫 번째 사유' in item.value for item in ui.text)
    ui.selectbox(key='catalog_case').select((2, stamp, 'blocked_entry_quote', '005930', 'same-cycle')).run()
    assert any('두 번째 사유' in item.value for item in ui.text)


def test_same_name_live_accounts_allow_selecting_the_intended_ledger(tmp_path, monkeypatch):
    import accounts
    import strategy_evidence

    monkeypatch.setattr(accounts, 'load', lambda path: {
        key: {'kind': 'live', 'engine': 'jev', 'label': '단타 계좌'} for key in ('live-1', 'live-2')
    })
    read_accounts = []

    def fills(root, account, day):
        read_accounts.append(account)
        return '기록 없음', []

    monkeypatch.setattr(strategy_evidence, 'live_fills', fills)
    ui = AppTest.from_string(f'from strategy_catalog_view import render\nrender({str(tmp_path)!r})')
    ui.query_params['flow'] = 'mirror'
    ui.run().toggle(key='catalog_evidence').set_value(True).run()
    assert not ui.exception
    picker = ui.selectbox(key='catalog_live_account')
    assert len(set(picker.options)) == 2
    picker.select('live-2').run()
    assert read_accounts[-1] == 'live-2'
