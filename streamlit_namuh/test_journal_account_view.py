from streamlit.testing.v1 import AppTest


def _app(runtime, db):
    import journal_account_view
    journal_account_view.render({'day': '2026-11-27', 'system': {'trading_day': True}, 'books': {
        'paper': {'label': '모의 (Jev)', 'fills': [{'side': 'BUY', 'amount': 1000}, {'side': 'SELL', 'pnl': 50}]},
        'live-1': {'label': '실계좌 1', 'fills': [{'side': 'BUY', 'amount': 1000}, {'side': 'SELL', 'pnl': -25}]},
    }}, runtime=runtime, db=db)


def test_account_view_describes_missing_values_and_realized_basis(tmp_path):
    at = AppTest.from_function(_app, args=(tmp_path, tmp_path / 'missing.sqlite3')).run()
    assert not at.exception
    assert {metric.label for metric in at.metric} == {'총 계좌 잔고'}
    assert all(metric.value == '기록 없음' for metric in at.metric)
    assert any('매수 대비 :red[+5.00%]' in item.value for item in at.markdown)
    assert any('매수 대비 :blue[-2.50%]' in item.value for item in at.markdown)
    assert any('기록된 계좌 0 / 1' in item.value for item in at.caption)
