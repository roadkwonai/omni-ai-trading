from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from opening_replay import outcomes, replay_rows


def test_outcomes_excludes_partial_decision_candle_and_sorts_bars():
    at = datetime(2026, 11, 27, 9, 0, 40, tzinfo=ZoneInfo('Asia/Seoul'))
    start = at.replace(second=0)
    rows = [[(start + timedelta(minutes=i)).strftime('%H:%M'), 100, 100, 100, 100, 1] for i in range(31)]
    rows[0][3] = 10  # The low may have happened before the decision.
    assert outcomes(list(reversed(rows)), at, 100)['max_drawdown_30m_pct'] == 0


def test_partial_journal_chart_uses_more_complete_ledger_bars():
    journal = {'interval': '1m', 'bars': [['09:01', 1, 1, 1, 1, 1]]}
    ledger = {'09:00': ['09:00', 2, 2, 2, 2, 1], '09:01': ['09:01', 1, 1, 1, 1, 1]}
    rows, source = replay_rows(journal, ledger)
    assert [r[0] for r in rows] == ['09:00', '09:01']


def test_outcomes_missing_bars_and_invalid_base_are_not_treated_as_returns():
    at = datetime(2026, 11, 27, 9, 0, tzinfo=ZoneInfo('Asia/Seoul'))
    rows = [['09:04', 100, 101, 99, 101, 1]]
    assert outcomes(rows, at, 0) == {'r5_pct': None, 'r15_pct': None, 'r30_pct': None,
                                     'max_drawdown_30m_pct': None}
