import json
from datetime import datetime, timedelta, timezone

from .test_more import data, run


def test_balance_filters_use_account_engine_and_observation_time(home):
    paper = home / 'shared-etf-paper/account-snapshots.jsonl'
    paper.write_text(json.dumps({'time': '2026-11-27T09:00:00+09:00', 'total_assets': 10_000}) + '\n')
    (home / 'live-balance-live-1.jsonl').write_text(
        json.dumps({'time': '2026-11-27T10:00:00+09:00', 'total_assets': 2_000}) + '\n')
    jev = data('status', 'balance', '--engine', 'jev')['balances']
    assert {row['account_key'] for row in jev} == {'paper-shared', 'live-1'}
    paper_row = next(row for row in jev if row['account_key'] == 'paper-shared')
    assert paper_row['observed_at'] == '2026-11-27T09:00:00+09:00'
    assert paper_row['account_type'] == 'paper' and paper_row['총자산'] == 10_000
    live = data('status', 'balance', '--account', 'live-1')['balances']
    assert len(live) == 1 and live[0]['account_type'] == 'live'
    assert live[0]['observed_at'] == '2026-11-27T10:00:00+09:00'
    assert data('status', 'balance', '--engine', 'longterm', '--account', 'live-1')['balances'] == []


def test_news_filters_use_stored_stock_data_and_preserve_diagnostics(home):
    (home / 'stock-news-cache.json').write_text(json.dumps({'005930': {
        'fetched': '2026-11-27T10:00:00+09:00', 'diagnostics': {'status': 'incomplete'}, 'rows': [
            {'title': 'a', 'publisher': '한국경제', 'published': '2026-11-27T00:30:00+00:00'},
            {'title': 'b', 'publisher': '이데일리', 'published': '2026-11-26T11:00:00+09:00'},
        ]}}, ensure_ascii=False))
    found = data('market', 'news', '--symbol', '005930', '--start', '2026-11-27', '--publisher', '한국', '--limit', '1')
    assert found['diagnostics']['status'] == 'incomplete'
    assert [row['title'] for row in found['rows']] == ['a']
    assert found['rows'][0]['published'].startswith('2026-11-27T09:30')
    assert run('market', 'news', '--symbol', '000660')[0] == 5
    assert run('market', 'news', '--start', '2026-11-28', '--end', '2026-11-27')[0] == 2


def test_reports_filter_kind_dates_and_limit(home, monkeypatch):
    from cli_anything.omni_trading.core import reads
    monkeypatch.setattr(reads, 'documents', lambda root: [
        {'kind': 'journal', 'key': '2026-11-27', 'file': 'a.md'},
        {'kind': 'journal', 'key': '2026-11-26', 'file': 'b.md'},
        {'kind': 'premarket', 'key': '2026-11-27', 'file': 'c.md'},
    ])
    found = data('report', 'list', '--kind', 'journal', '--start', '2026-11-26', '--limit', '1')['reports']
    assert [row['file'] for row in found] == ['a.md']
    assert run('report', 'list', '--start', '2026-11-28', '--end', '2026-11-27')[0] == 2


def test_trade_pages_filter_account_and_symbol_before_paging(home, monkeypatch):
    from cli_anything.omni_trading.core import reads

    def trade(symbol, price):
        return {'time': '2026-11-27T09:00:00+09:00', 'side': 'BUY', 'symbol': symbol, 'price': price}

    monkeypatch.setattr(reads, 'items', lambda root: (None, [
        {'key': 'jev', 'label': '모의', 'rows': [trade('005930', 10), trade('000660', 20), trade('005930', 30)]},
        {'key': 'live-1', 'label': '실계좌', 'rows': [trade('005930', 40)]},
    ]))
    args = ('status', 'trades', '--day', '2026-11-27', '--account', 'paper-shared', '--symbol', '005930', '--limit', '1')
    first = data(*args)
    second = data(*args, '--offset', str(first['next_offset']))
    assert first['trades'][0]['price'] == 10
    assert second['trades'][0]['price'] == 30 and second['next_offset'] is None


def test_news_uses_each_symbols_observation_time_and_omits_unknown_dates(home):
    old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    (home / 'stock-news-cache.json').write_text(json.dumps({'005930': {
        'fetched': old, 'rows': [{'title': '날짜 없음', 'published': None},
                                 {'title': '오늘 뉴스', 'published': '2026-11-27T00:30:00+00:00'}]},
        '000660': {'fetched': datetime.now(timezone.utc).isoformat(), 'rows': []}}, ensure_ascii=False))
    code, answer = run('market', 'news', '--symbol', '005930', '--end', '2026-11-27')
    assert code == 0
    assert [row['title'] for row in answer['data']['rows']] == ['오늘 뉴스']
    assert any('오래' in warning for warning in answer['warnings'])


def test_invalid_stock_news_rows_do_not_look_like_empty_news(home):
    (home / 'stock-news-cache.json').write_text(json.dumps({'005930': {'fetched': '2026-11-27T10:00:00+09:00', 'rows': {}}}))
    code, answer = run('market', 'news', '--symbol', '005930')
    assert code == 6
    assert not answer['ok']


def test_invalid_news_cache_object_is_reported_as_unavailable(home):
    (home / 'stock-news-cache.json').write_text('[]', encoding='utf-8')
    code, answer = run('market', 'news', '--symbol', '005930')
    assert code == 6
    assert not answer['ok']


def test_limited_reports_are_most_recent_first(home, monkeypatch):
    from cli_anything.omni_trading.core import reads
    monkeypatch.setattr(reads, 'documents', lambda root: [
        {'kind': 'journal', 'key': '2026-11-25', 'file': 'old.md'},
        {'kind': 'journal', 'key': '2026-11-27', 'file': 'new.md'},
        {'kind': 'journal', 'key': '2026-11-26', 'file': 'middle.md'},
    ])
    assert data('report', 'list', '--kind', 'journal', '--limit', '1')['reports'][0]['file'] == 'new.md'


def test_limited_reports_order_weekly_keys_by_calendar_date(home, monkeypatch):
    from cli_anything.omni_trading.core import reads
    monkeypatch.setattr(reads, 'documents', lambda root: [
        {'kind': 'longterm-audit', 'key': '2026-W01', 'file': 'old.md'},
        {'kind': 'journal', 'key': '2026-11-27', 'file': 'new.md'},
    ])
    assert data('report', 'list', '--limit', '1')['reports'][0]['file'] == 'new.md'
    assert [r['file'] for r in data('report', 'list', '--end', '2026-02-01')['reports']] == ['old.md']
