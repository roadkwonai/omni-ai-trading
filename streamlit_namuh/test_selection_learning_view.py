from streamlit.testing.v1 import AppTest


def _audit_app(result, replay):
    import sys
    from types import SimpleNamespace
    from unittest.mock import patch
    import journal_view

    with patch.dict(sys.modules, {'selection_learning_audit': SimpleNamespace(audit_day=lambda day: result)}):
        journal_view.learning_audit_view({'day': '2026-11-30', 'system': {'selection_replay': replay}})


def _system_app(result):
    from unittest.mock import patch
    import journal_view
    import selection_learning_audit

    with patch.object(selection_learning_audit, 'audit_day', return_value=result):
        journal_view.system_detail({'day': '2026-11-30', 'system': {}})


def test_learning_requests_and_replay_status_are_visible():
    result = {'status': 'ready', 'requests': [
        {'question': 'candidate', 'total': 10, 'included': 4, 'dropped': 3, 'unavailable': 2, 'legacy': 1},
        {'question': 'watchlist', 'total': 0, 'included': 0, 'dropped': 0, 'unavailable': 0, 'legacy': 0},
    ]}
    at = AppTest.from_function(_audit_app, args=(result, {'status': 'shadow'})).run()
    assert not at.exception
    table = at.dataframe[0].value
    assert table.loc[0].tolist() == ['신규 진입', 10, 4, 3, 2, 1]
    assert table.loc[1].tolist() == ['관심종목 선정', 0, 0, 0, 0, 0]
    assert any('주문 없는 관찰' in caption.value for caption in at.caption)


def test_missing_audit_and_replay_are_not_shown_as_zero():
    at = AppTest.from_function(_audit_app, args=({'status': 'unavailable'}, None)).run()
    assert not at.exception
    assert not at.dataframe
    assert any('확인할 수 없습니다' in caption.value for caption in at.caption)
    assert any('재현 기록이 없습니다' in caption.value for caption in at.caption)


def test_historical_replay_displays_counts_without_implying_live_trades():
    replay = {'status': 'replayed', 'checked': 12, 'would_wait': 4, 'unverified': 3, 'would_pass': 5}
    at = AppTest.from_function(_audit_app, args=({'status': 'ready', 'requests': []}, replay)).run()
    assert not at.exception
    assert any('과거 재현 · 주문 없음' in text.value for text in at.caption)
    assert {metric.label: metric.value for metric in at.metric} == {
        '검토': '12건', '보류': '4건', '확인 불가': '3건', '통과': '5건'}


def test_unavailable_replay_never_displays_zero_counts():
    at = AppTest.from_function(_audit_app, args=({'status': 'ready', 'requests': []}, {'status': 'unavailable'})).run()
    assert not at.exception
    assert not at.metric
    assert any('재현 결과를 확인할 수 없습니다' in text.value for text in at.caption)


def test_system_detail_shows_learning_even_without_other_system_data():
    result = {'status': 'ready', 'requests': [
        {'question': 'reentry', 'total': 1, 'included': 1, 'dropped': 0, 'unavailable': 0, 'legacy': 0},
    ]}
    at = AppTest.from_function(_system_app, args=(result,)).run()
    assert not at.exception
    assert at.dataframe[0].value.loc[0, '질문'] == '재진입 심사'
