import json
import sqlite3
from datetime import datetime

import market_context
import nh_paper_isolated as runner
from market_tone import FIELD, KST, snapshot


def test_snapshot_keeps_missing_or_future_data_out_of_returns():
    at = datetime(2026, 11, 27, 9, 30, tzinfo=KST)
    view = {'as_of': '2026-11-27T09:29', '코스피': {'today_change_pct': 1.0, 'today_tone': '강세'},
            '코스닥': {'today_change_pct': -2.0, 'today_tone': '약세', 'stale_reused_from': '09:10'},
            'index_intraday': {'코스피': {'as_of': '09:31', 'change_30m_pct': 8.0}}}
    tone = snapshot(view, at, {'005930': {'index': 'KOSPI200', 'change_pct': 3, 'figures_as_of': '09:29'},
                               '466100': {'index': 'KOSDAQ150', 'change_pct': 5}})
    assert tone['candidates']['005930']['relative_change_pp'] == 2
    assert tone['candidates']['466100']['relative_change_pp'] is None
    assert tone['markets']['코스닥']['status'] == 'stale_reused'
    assert tone['markets']['코스피']['change_30m_pct'] is None
    assert snapshot(view, at.replace(hour=10))['as_of'] is None


def test_market_check_is_imported_together_with_next_order_gate(tmp_path):
    tone = snapshot(None, datetime.now(KST))
    runner.journal_event(tmp_path, 'entry_market_check', market_index='코스닥',
                         market_check='direction', market_status='unavailable',
                         reason='market_unconfirmed', **{FIELD: tone})
    assert not (tmp_path / 'trading-ledger.sqlite3').exists()
    runner.journal_event(tmp_path, 'v2_entry_gate', permitted=False, reason='market_unconfirmed')
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        rows = [json.loads(row[0]) for row in db.execute('SELECT data FROM events_v2 ORDER BY offset')]
    assert [row['event'] for row in rows] == ['entry_market_check', 'v2_entry_gate']
    assert rows[0]['market_status'] == 'unavailable'
    assert rows[0][FIELD]['markets']['코스닥']['status'] == 'unavailable'


def test_local_market_cache_reads_replaced_snapshot(tmp_path):
    path = tmp_path / 'market-context.json'
    path.write_text('{"time": 1}')
    first = market_context.load_cached(path)
    assert first['time'] == 1 and market_context.load_cached(path) is first
    newer = tmp_path / 'new.json'
    newer.write_text('{"time": 2}')
    newer.replace(path)
    assert market_context.load_cached(path)['time'] == 2


def test_future_candidate_quote_does_not_enter_market_comparison():
    at = datetime(2026, 11, 27, 9, 30, tzinfo=KST)
    view = {'as_of': at.isoformat(), '코스피': {'today_change_pct': 1, 'today_tone': '강세'}}
    result = snapshot(view, at, {'005930': {'index': 'KOSPI200', 'change_pct': 6, 'figures_as_of': '09:31'}})
    assert result['candidates']['005930'] == {'market': '코스피', 'change_pct': None,
                                               'relative_change_pp': None, 'figures_as_of': None}
