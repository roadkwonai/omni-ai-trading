"""The floating AI chat (bottom right): the same talk as the 'AI 검색' dialog, over any screen."""
import pytest
from streamlit.testing.v1 import AppTest

import api_status_view
from ai_search_fixture import mock_search_runtime

PREFIX = 'quick_liner'


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    import liner_search
    mock_search_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr('liner_history.path', lambda: tmp_path / 'ai-search-history.sqlite3')
    monkeypatch.setattr(api_status_view, 'liner_issues', lambda: ('2026-11-20', [{'title': '나스닥 급락', 'stars': 5, 'link': 'https://a.kr'}]))
    monkeypatch.setattr(liner_search, 'search', lambda q: [{'제목': f'{q} 기사', '원문 링크': 'https://example.org'}])


@pytest.fixture
def asked(monkeypatch):
    import liner_search
    sent = []
    monkeypatch.setattr(liner_search, 'analyze', lambda messages: sent.append(messages) or ('답변입니다', []))
    return sent


def panel():
    def app():
        import ai_float
        ai_float.render()
    return AppTest.from_function(app).run(timeout=30)


def finish(at):
    if f'{PREFIX}_pending' in at.session_state:
        try:
            at.session_state[f'{PREFIX}_pending']['future'].result(timeout=5)
        except ValueError:
            pass
        at.run()


def keys(at):
    return {b.key for b in at.button}


def finish_connection(at):
    import ai_search

    if pending := ai_search._auto_pending.get(ai_search.selection().provider):
        pending.result(timeout=5)
        at.run()


def opened(at):
    at.button(key='ai_float_launch').click().run()
    assert not at.exception
    return at


def test_only_the_launcher_shows_until_it_is_pressed():
    at = panel()
    assert keys(at) == {'ai_float_launch'} and not at.chat_input
    opened(at)
    assert 'ai_float_launch' not in keys(at) and at.chat_input(key=f'{PREFIX}_follow_up')


def test_a_question_is_answered_in_the_panel_and_kept_for_the_dialog(asked):
    at = opened(panel())
    at.chat_input(key=f'{PREFIX}_follow_up').set_value('ETF가 뭐예요?').run()
    finish(at)
    assert any(m.value == '답변입니다' for m in at.markdown) and len(asked) == 1
    at.button(key='ai_float_close').click().run()
    assert keys(at) == {'ai_float_launch'}
    assert at.session_state[f'{PREFIX}_chat']['turns'][0]['question'] == 'ETF가 뭐예요?'
    opened(at)
    assert any(m.value == '답변입니다' for m in at.markdown)


def test_the_panel_moves_to_the_dialog_and_back(asked):
    at = opened(panel())
    at.button(key='ai_float_expand').click().run()
    assert at.session_state[f'{PREFIX}_open'] is True and 'ai_float_open' not in at.session_state
    assert not at.button and not at.chat_input  # the dialog draws the same widgets

    def dialog():
        import api_status_view
        api_status_view.liner_search(prefix='quick_liner')
    big = AppTest.from_function(dialog).run(timeout=30)
    big.button(key=f'{PREFIX}_to_float').click().run()
    assert big.session_state['ai_float_open'] is True and f'{PREFIX}_open' not in big.session_state


def test_a_suggestion_is_asked_once_and_shows_the_chat(asked):
    at = opened(panel())
    at.segmented_control(key='ai_float_page').set_value('추천').run()
    assert not at.chat_input
    at.button(key=f'{PREFIX}_suggestion_0').click().run()
    finish(at)
    at.run()
    assert len(asked) == 1 and at.segmented_control(key='ai_float_page').value == '채팅'
    assert any(m.value == '답변입니다' for m in at.markdown)


def test_search_news_and_history_show_results_on_the_search_page(asked):
    at = opened(panel())
    at.segmented_control(key='ai_float_page').set_value('검색').run()
    at.text_input(key=f'{PREFIX}_query').set_value('반도체')
    at.button(key=f'{PREFIX}_submit').click().run()
    finish(at)
    assert any('반도체 기사' in m.value for m in at.markdown)
    at.button(key=f'{PREFIX}_issue_0').click().run()
    finish(at)
    assert at.session_state[f'{PREFIX}_subject']['기사 링크'] == 'https://a.kr'
    at.segmented_control(key='ai_float_page').set_value('이력').run()
    at.session_state[f'{PREFIX}_card_history'] = True
    at.run()
    at.button(key=f'{PREFIX}_history_1').click().run()  # '검색 · 반도체'
    finish(at)
    assert at.segmented_control(key='ai_float_page').value == '검색'
    assert at.session_state[f'{PREFIX}_subject'] == {'주제': '반도체'} and not asked


def test_the_searched_topic_is_analysed_from_its_results_in_the_chat(asked):
    at = opened(panel())
    at.segmented_control(key='ai_float_page').set_value('검색').run()
    at.button(key=f'{PREFIX}_issue_0').click().run()
    finish(at)
    at.button(key=f'{PREFIX}_analyze').click().run()
    finish(at)
    assert '나스닥 급락' in asked[0][0]['content'] and at.segmented_control(key='ai_float_page').value == '채팅'


def test_a_failure_is_shown_and_retried_from_any_page(monkeypatch):
    import liner_search
    calls = []

    def analyze(messages):
        calls.append(1)
        if len(calls) == 1:
            raise ValueError('Liner 요청에 실패했습니다(HTTP 429).')
        return '답변입니다', []
    monkeypatch.setattr(liner_search, 'analyze', analyze)
    at = opened(panel())
    at.chat_input(key=f'{PREFIX}_follow_up').set_value('ETF가 뭐예요?').run()
    finish(at)
    at.segmented_control(key='ai_float_page').set_value('검색').run()
    assert at.error
    at.button(key=f'{PREFIX}_retry').click().run()
    finish(at)
    assert len(calls) == 2 and not at.error and at.segmented_control(key='ai_float_page').value == '채팅'


def test_internal_mode_is_kept_when_the_panel_closes(asked):
    at = opened(panel())
    at.segmented_control(key=f'{PREFIX}_chat_mode').set_value('내부 데이터').run()
    at.button(key='ai_float_close').click().run()
    opened(at)
    at.chat_input(key=f'{PREFIX}_follow_up').set_value('코스피 전망은?').run()
    finish(at)
    assert not asked


def test_a_closed_panel_says_when_the_answer_came(monkeypatch):
    import threading

    import liner_search
    gate = threading.Event()
    monkeypatch.setattr(liner_search, 'analyze', lambda messages: (gate.wait(5), ('늦은 답', []))[1])
    at = opened(panel())
    at.chat_input(key=f'{PREFIX}_follow_up').set_value('ETF가 뭐예요?').run()
    at.button(key='ai_float_close').click().run()
    assert at.button(key='ai_float_launch').label == '답변 작성 중'
    gate.set()
    finish(at)
    assert at.button(key='ai_float_launch').label == 'AI 답 확인'
    opened(at)
    assert any(m.value == '늦은 답' for m in at.markdown)
    at.button(key='ai_float_close').click().run()
    assert at.button(key='ai_float_launch').label == 'AI에게 묻기'


def test_a_term_asked_while_waiting_still_shows_what_the_service_says(monkeypatch):
    import threading

    import liner_search
    gate = threading.Event()
    monkeypatch.setattr(liner_search, 'analyze', lambda messages: (gate.wait(5), ('늦은 답', []))[1])
    at = opened(panel())
    at.chat_input(key=f'{PREFIX}_follow_up').set_value('ETF가 뭐예요?').run()
    at.session_state['ai_draft'] = ('보호 한도', '서비스 설명')  # what a term button sets
    at.run()
    assert any('서비스 설명' in i.value for i in at.info)
    gate.set()
    finish(at)
    assert any('서비스 설명' in i.value for i in at.info)  # until a question is sent
    at.chat_input(key=f'{PREFIX}_follow_up').set_value('보호 한도는?').run()
    finish(at)
    assert not any('서비스 설명' in i.value for i in at.info)


def test_an_answer_that_came_while_closed_is_where_the_panel_opens(monkeypatch):
    import threading

    import liner_search
    gate = threading.Event()
    monkeypatch.setattr(liner_search, 'analyze', lambda messages: (gate.wait(5), ('늦은 답', []))[1])
    at = opened(panel())
    at.chat_input(key=f'{PREFIX}_follow_up').set_value('ETF가 뭐예요?').run()
    at.segmented_control(key='ai_float_page').set_value('추천').run()
    at.button(key='ai_float_close').click().run()
    gate.set()
    finish(at)
    opened(at)
    assert at.segmented_control(key='ai_float_page').value == '채팅' and any(m.value == '늦은 답' for m in at.markdown)
    at.segmented_control(key='ai_float_page').set_value('추천').run()
    at.button(key='ai_float_close').click().run()
    opened(at)
    assert at.segmented_control(key='ai_float_page').value == '추천'  # else where it was left


def test_a_failure_while_closed_is_not_called_an_answer_and_the_wide_window_clears_it(monkeypatch):
    import threading

    import liner_search
    gate = threading.Event()

    def analyze(messages):
        gate.wait(5)
        raise ValueError('실패')
    monkeypatch.setattr(liner_search, 'analyze', analyze)
    at = opened(panel())
    at.chat_input(key=f'{PREFIX}_follow_up').set_value('ETF가 뭐예요?').run()
    at.button(key='ai_float_close').click().run()
    gate.set()
    finish(at)
    assert at.button(key='ai_float_launch').label == 'AI 요청 실패'
    at.session_state[f'{PREFIX}_open'] = True  # read in the wide window instead
    at.run()
    del at.session_state[f'{PREFIX}_open']
    at.run()
    assert at.button(key='ai_float_launch').label == 'AI에게 묻기'


@pytest.mark.parametrize('provider', ['claude', 'codex', 'antigravity'])
def test_both_windows_use_saved_provider_and_block_unverified_chat(provider, asked, monkeypatch):
    import ai_search_settings

    monkeypatch.setattr(ai_search_settings, 'local_oauth_access', lambda: True)
    at = opened(panel())
    at.selectbox(key='quick_liner_provider_choice').set_value(provider).run()
    finish_connection(at)
    assert not any(button.label == '설정 저장' for button in at.button)
    assert at.button(key='quick_liner_provider_oauth')
    assert at.chat_input(key='quick_liner_follow_up').disabled
    at.session_state['quick_liner_sent'] = '보내면 안 되는 질문'
    at.run()
    assert not asked

    def dialog():
        import api_status_view
        api_status_view.liner_search(prefix='quick_liner')

    big = AppTest.from_function(dialog).run()
    assert big.selectbox(key='quick_liner_provider_choice').value == provider
    assert big.chat_input(key='quick_liner_follow_up').disabled
    assert 'quick_liner_pending' not in big.session_state and not big.exception


def test_verified_subscription_sends_on_the_same_backend_and_keeps_its_sources(monkeypatch, asked):
    import ai_search
    import ai_search_providers
    import liner_history

    calls = []
    source = {'제목': 'Python 문서', '원문 링크': 'https://docs.python.org/3/'}
    monkeypatch.setattr(ai_search_providers, 'login', lambda provider: 'same-account')

    def query(provider, model, messages):
        calls.append((provider, model, messages))
        return '확인된 공개 자료입니다.', [source], 'gpt-test'

    monkeypatch.setattr(ai_search_providers, 'query', query)
    ai_search.save_selection(ai_search.Selection('codex', 'gpt-test'))
    at = opened(panel())
    finish_connection(at)
    assert 'quick_liner_provider_verify' not in keys(at)
    assert 'quick_liner_provider_oauth' not in keys(at)
    assert any('계정 연결됨' in item.value for item in at.markdown)
    assert not at.chat_input(key='quick_liner_follow_up').disabled
    at.chat_input(key='quick_liner_follow_up').set_value('공개 ETF 문서를 찾아줘').run()
    finish(at)
    assert not asked and len(calls) == 2 and {call[:2] for call in calls} == {('codex', 'gpt-test')}
    saved = liner_history.load(liner_history.threads()[0]['id'])['turns'][0]
    assert saved['backend'] == {'provider': 'codex', 'model': 'gpt-test'} and saved['sources'] == [source]


@pytest.mark.parametrize('local', [False, True])
def test_oauth_launch_is_local_and_unverified_search_stays_disabled(monkeypatch, local):
    import ai_search
    import ai_search_settings

    monkeypatch.setattr(ai_search_settings, 'local_oauth_access', lambda: local)
    ai_search.save_selection(ai_search.Selection('codex'))
    calls = []
    monkeypatch.setattr(ai_search, 'connect_oauth',
                        lambda selection: calls.append(selection) or ai_search.Status(False, '공식 로그인 완료 · 출처 미확인'))
    at = opened(panel())
    finish_connection(at)
    button = at.button(key='quick_liner_provider_oauth')
    assert button.disabled is not local
    if local:
        button.click().run()
        if 'ai_search_verify_pending' in at.session_state:
            at.session_state['ai_search_verify_pending']['future'].result(timeout=5)
            at.run()
        assert calls == [ai_search.Selection('codex')]
        assert any('출처 미확인' in caption.value for caption in at.caption)
    else:
        assert not calls
    assert at.chat_input(key='quick_liner_follow_up').disabled


def test_antigravity_oauth_does_not_enable_unimplemented_search(monkeypatch):
    import ai_search
    import ai_search_settings

    calls = []
    monkeypatch.setattr(ai_search_settings, 'local_oauth_access', lambda: True)
    configured = ai_search.Selection('antigravity')
    monkeypatch.setattr(ai_search, 'connect_oauth',
                        lambda selection: calls.append(selection) or ai_search.Status(False, '웹 출처 미확인'))
    ai_search.save_selection(configured)
    at = opened(panel())
    finish_connection(at)
    launcher = at.button(key='quick_liner_provider_oauth')
    assert launcher.label == 'Google OAuth 로그인'
    launcher.click().run()
    if 'ai_search_verify_pending' in at.session_state:
        at.session_state['ai_search_verify_pending']['future'].result(timeout=5)
        at.run()
    assert calls == [configured]
    assert 'quick_liner_provider_verify' not in keys(at)
    assert at.chat_input(key='quick_liner_follow_up').disabled


def test_native_subscription_is_blocked_outside_local_dashboard(monkeypatch):
    import ai_search
    import ai_search_settings

    monkeypatch.setattr(ai_search_settings, 'local_oauth_access', lambda: False)
    configured = ai_search.Selection('claude')
    ai_search.save_selection(configured)
    monkeypatch.setattr(ai_search, 'status', lambda _: ai_search.Status(True, '검증됨'))
    assert not api_status_view.search_settings()[1].ready
    at = opened(panel())
    assert at.chat_input(key='quick_liner_follow_up').disabled
    assert 'quick_liner_provider_oauth' not in keys(at)


def test_switching_provider_hides_previous_provider_error(monkeypatch):
    import ai_search_settings
    import liner_search

    monkeypatch.setattr(ai_search_settings, 'local_oauth_access', lambda: True)
    monkeypatch.setattr(liner_search, 'analyze', lambda _: (_ for _ in ()).throw(ValueError('Liner 오류')))
    at = opened(panel())
    at.chat_input(key='quick_liner_follow_up').set_value('시장 전망은?').run()
    finish(at)
    assert any('Liner 오류' in item.value for item in at.error)

    at.selectbox(key='quick_liner_provider_choice').set_value('codex').run()
    finish_connection(at)
    assert not any('Liner 오류' in item.value for item in at.error)
    assert at.chat_input(key='quick_liner_follow_up').disabled


def test_model_and_effort_choices_save_without_a_button_and_survive_provider_switch(monkeypatch):
    import ai_search
    import ai_search_settings

    monkeypatch.setattr(ai_search_settings, 'local_oauth_access', lambda: True)
    at = opened(panel())
    at.selectbox(key='quick_liner_provider_choice').set_value('codex').run()
    finish_connection(at)
    at.selectbox(key='quick_liner_provider_model_codex').set_value('gpt-6.2-sol').run()
    at.selectbox(key='quick_liner_provider_effort_codex').set_value('ultra').run()
    assert ai_search.selection() == ai_search.Selection('codex', 'gpt-6.2-sol', 'ultra')
    at.selectbox(key='quick_liner_provider_choice').set_value('claude').run()
    finish_connection(at)
    at.selectbox(key='quick_liner_provider_model_claude').set_value('sonnet').run()
    at.selectbox(key='quick_liner_provider_effort_claude').set_value('high').run()
    at.selectbox(key='quick_liner_provider_choice').set_value('codex').run()
    assert at.selectbox(key='quick_liner_provider_model_codex').value == 'gpt-6.2-sol'
    assert at.selectbox(key='quick_liner_provider_effort_codex').value == 'ultra'
    at.selectbox(key='quick_liner_provider_model_codex').set_value('gpt-6-luna').run()
    assert ai_search.selection() == ai_search.Selection('codex', 'gpt-6-luna')
    assert 'Ultra' not in at.selectbox(key='quick_liner_provider_effort_codex').options


def test_restored_search_cache_enables_compact_chat_in_the_same_render(monkeypatch):
    import ai_search

    restored = False

    def restore(_configured):
        nonlocal restored
        restored = True

    monkeypatch.setattr(ai_search, 'ensure_connection', restore)
    monkeypatch.setattr(ai_search, 'status', lambda _: ai_search.Status(restored, '확인 결과'))
    at = opened(panel())
    assert any('검색 사용 가능' in node.value for node in at.markdown)
    assert not at.chat_input(key='quick_liner_follow_up').disabled
