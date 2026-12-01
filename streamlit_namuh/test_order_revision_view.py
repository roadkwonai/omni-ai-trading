from datetime import datetime
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


def test_revision_history_survives_missing_and_empty_broker_results():
    source = """
from datetime import datetime, timedelta
from pending_order_view import KST, pending_orders_view
now = datetime(2026, 12, 1, 11, tzinfo=KST)
pending_orders_view({'orders': None}, now, cancel_account=('unused', 'paper', '12345678901'))
pending_orders_view({'orders': [], 'time': now}, now, cancel_account=('unused', 'paper', '12345678901'))
pending_orders_view({'orders': [], 'time': now - timedelta(days=1)}, now, cancel_account=('unused', 'paper', '12345678901'))
"""
    record = ('005930', 1, None, 'no_order', 2, 122900)
    with patch('manual_order_cancel.revision_history', return_value=[record]) as read:
        page = AppTest.from_string(source).run()
    assert not page.exception
    assert read.call_count == 3
    assert len(page.dataframe) == 3
    assert all(frame.value.iloc[0]['상태'] == '새 주문 미제출' for frame in page.dataframe)


def test_revision_history_read_failure_is_visible():
    source = """
from datetime import datetime
from pending_order_view import KST, pending_orders_view
pending_orders_view({'orders': None}, datetime(2026, 12, 1, 11, tzinfo=KST),
                    cancel_account=('unused', 'paper', '12345678901'))
"""
    with patch('manual_order_cancel.revision_history', return_value=None):
        page = AppTest.from_string(source).run()
    assert not page.exception
    assert any('정정 기록을 확인하지 못했습니다' in warning.value for warning in page.warning)
