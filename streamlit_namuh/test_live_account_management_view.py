from streamlit.testing.v1 import AppTest


def _panel(paper_number=None):
    from pathlib import Path
    from types import SimpleNamespace
    import os
    from live_account_management import render

    read = SimpleNamespace(server_config=SimpleNamespace(args=['--mode', 'readonly']), server_name='nhplug_readonly')
    import streamlit as st
    import dialogs
    dialogs.keep_open()
    st.session_state.setdefault('test-manage-initially-open', True)
    render(Path(os.environ['TEST_LIVE_ACCOUNT_ROOT']), read,
           lambda: [{'acct_no': f'{i:011d}', 'acct_type': '01'} for i in (1, 2)], prefix='test', paper_number=paper_number)


def test_account_registration_through_streamlit_form(tmp_path, monkeypatch):
    import accounts

    monkeypatch.setenv('TEST_LIVE_ACCOUNT_ROOT', str(tmp_path))
    ui = AppTest.from_function(_panel, default_timeout=15).run()
    assert not ui.exception
    ui.button(key='test-manage-discover').click().run()
    assert not ui.exception
    ui.text_input[0].set_value('실계좌 연동')
    next(button for button in ui.button if button.label == '추가·재연결').click().run()
    assert not ui.exception
    assert not ui.warning, [message.value for message in ui.warning]
    assert accounts.load(tmp_path / 'accounts.json')['live-1']['label'] == '실계좌 연동'


def test_concurrent_registration_keeps_first_sessions_selected_account(tmp_path, monkeypatch):
    import accounts

    monkeypatch.setenv('TEST_LIVE_ACCOUNT_ROOT', str(tmp_path))
    ui = AppTest.from_function(_panel, default_timeout=15).run()
    ui.button(key='test-manage-discover').click().run()
    ui.selectbox(key='test-manage-candidate').set_value(1)
    ui.text_input[0].set_value('나중에 등록')
    linked = [{'acct_no': '00000000001', 'acct_type': '01'}]
    path = tmp_path / 'accounts.json'
    accounts.register_live(linked, accounts.digest(linked[0]['acct_no']), '먼저 등록', path)
    next(button for button in ui.button if button.label == '추가·재연결').click().run()
    assert not ui.exception
    current = accounts.load(path)
    assert current['live-1']['label'] == '먼저 등록'
    assert current['live-2']['hash'] == accounts.digest('00000000002')
    assert current['live-2']['label'] == '나중에 등록'


def test_management_explains_read_only_registration_and_protected_removal(tmp_path, monkeypatch):
    monkeypatch.setenv('TEST_LIVE_ACCOUNT_ROOT', str(tmp_path))
    ui = AppTest.from_function(_panel, default_timeout=15).run()
    assert not ui.exception
    assert any('읽기 전용' in item.value for item in ui.info)
    ui.button(key='test-manage-discover').click().run()
    assert ui.selectbox(key='test-manage-candidate').proto.help
    assert ui.text_input[0].proto.help
    assert any('보유 종목' in item.value and '미체결' in item.value for item in ui.markdown)


def test_disconnect_confirmation_and_cancel_leave_registry_unchanged(tmp_path, monkeypatch):
    import accounts
    import live_account_management as view

    monkeypatch.setenv('TEST_LIVE_ACCOUNT_ROOT', str(tmp_path))
    linked = [{'acct_no': '00000000001', 'acct_type': '01'}]
    path = tmp_path / 'accounts.json'
    key = accounts.register_live(linked, accounts.digest(linked[0]['acct_no']), '모의 검수용', path)
    clicks = []
    monkeypatch.setattr(view, 'verify_linked_disconnect', lambda *args: clicks.append(True))
    ui = AppTest.from_function(_panel, default_timeout=15).run()
    ui.button(key=f'test-manage-disconnect-{key}').click().run()
    assert not ui.exception
    ui.run()
    assert any(button.label == '연결 해제 확인' for button in ui.button)
    confirm = next(button for button in ui.button if button.label == '연결 해제 확인')
    confirm.click().run()
    assert key in accounts.load(path) and not clicks
    ui.button(key='test-manage-cancel').click().run()
    assert key in accounts.load(path) and not clicks
    ui.button(key=f'test-manage-disconnect-{key}').click().run()
    ui.checkbox(key=f'test-manage-edit-{key}-confirmed-연결 해제').check()
    next(button for button in ui.button if button.label == '연결 해제 확인').click().run()
    assert not ui.exception
    assert key not in accounts.load(path) and clicks == [True]
    assert accounts.load(path, include_archived=True)[key]['archived_at']


def test_change_button_opens_name_editor_for_its_card(tmp_path, monkeypatch):
    import accounts

    monkeypatch.setenv('TEST_LIVE_ACCOUNT_ROOT', str(tmp_path))
    linked = [{'acct_no': f'{n:011d}', 'acct_type': '01'} for n in (1, 2)]
    path = tmp_path / 'accounts.json'
    for n, account in enumerate(linked, 1):
        accounts.register_live(linked, accounts.digest(account['acct_no']), f'계좌 {n}', path)
    ui = AppTest.from_function(_panel, default_timeout=15).run()
    ui.button(key='test-manage-change-live-2').click().run()
    field = ui.text_input(key='test-manage-edit-live-2-name-이름 변경')
    assert field.value == '계좌 2'
    field.set_value('장기투자용')
    next(button for button in ui.button if button.label == '이름 변경 확인').click().run()
    assert not ui.exception
    live = accounts.load(path)
    assert live['live-1']['label'] == '계좌 1'
    assert live['live-2']['label'] == '장기투자용'


def test_shared_paper_connection_shows_mask_and_matched_observation(tmp_path, monkeypatch):
    from datetime import datetime
    import json
    import sqlite3

    import accounts
    from nh_live_broker import KST

    monkeypatch.setenv('TEST_LIVE_ACCOUNT_ROOT', str(tmp_path))
    number = '12301000067'
    paper_root = tmp_path / 'shared-etf-paper'
    paper_root.mkdir()
    stamp = datetime.now(KST).replace(microsecond=0)
    (paper_root / 'account-state.json').write_text(json.dumps({'time': stamp.isoformat(), 'holdings': {}}))
    with sqlite3.connect(paper_root / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE meta(name TEXT PRIMARY KEY, value TEXT)')
        db.execute("INSERT INTO meta VALUES ('account_sha256', ?)", (accounts.digest(number),))

    ui = AppTest.from_function(_panel, args=(number,), default_timeout=15).run()
    assert not ui.exception
    assert any('공유 모의계좌' in item.value and accounts.mask(number) in item.value for item in ui.text)
    assert all(number not in item.value for item in ui.text)
    assert any(f'{stamp:%H:%M:%S} KST' in item.value for item in ui.caption)
    assert not any(button.label in ('변경', '연결 해제') for button in ui.button)
