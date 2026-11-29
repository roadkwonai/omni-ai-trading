import json
from datetime import datetime, timezone

import pytest

import stock_material as material


def test_corrupt_publisher_disk_rows_are_refetched(tmp_path, monkeypatch):
    path = tmp_path / 'publishers.json'
    feeds = (('언론사', 'https://example.org/rss'),)
    path.write_text(json.dumps({'slot': 123, 'feeds': dict(feeds), 'rows': {'언론사': 'broken'}}))
    calls = []
    monkeypatch.setattr(material, 'publisher_rows', lambda *args: calls.append(args) or [])
    material._publisher_batch.cache_clear()
    assert material._publisher_batch(path, 123, feeds) == {'언론사': []}
    assert len(calls) == 1


def test_invalid_publisher_timestamp_does_not_break_stock_collection(tmp_path, monkeypatch):
    path = tmp_path / 'publishers.json'
    feeds = (('언론사', 'https://example.org/rss'),)
    path.write_text(json.dumps({'slot': 123, 'feeds': dict(feeds), 'rows': {
        '언론사': [{'title': '종목 기사', 'published': 'not-a-date'}]}}))
    calls = []
    monkeypatch.setattr(material, 'publisher_rows', lambda *args: calls.append(args) or [])
    material._publisher_batch.cache_clear()
    assert material._publisher_batch(path, 123, feeds) == {'언론사': []}
    assert len(calls) == 1


def test_incomplete_publisher_cached_article_is_refetched(tmp_path, monkeypatch):
    path = tmp_path / 'publishers.json'
    feeds = (('언론사', 'https://example.org/rss'),)
    path.write_text(json.dumps({'slot': 123, 'feeds': dict(feeds), 'rows': {
        '언론사': [{'title': '종목 기사', 'published': '2026-11-27T00:00:00+00:00'}]}}))
    monkeypatch.setattr(material, 'publisher_rows', lambda *args: [])
    material._publisher_batch.cache_clear()
    assert material._publisher_batch(path, 123, feeds) == {'언론사': []}


def test_daum_cache_reused_after_process_cache_clear(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_NEWS_CACHE', str(tmp_path / 'news.json'))
    row = ('클로봇 뉴스', '매체', datetime(2026, 11, 27, tzinfo=timezone.utc), 'https://example.org')
    calls = []
    monkeypatch.setattr('etf_news._daum', lambda **kwargs: calls.append(1) or iter([row]))
    material._daum_batch.cache_clear()
    assert material.daum_batch(123) == [row]
    material._daum_batch.cache_clear()
    assert material.daum_batch(123) == [row]
    assert len(calls) == 1


def test_daum_failure_is_shared_and_retried_in_next_slot(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_TRADING_NEWS_CACHE', str(tmp_path / 'news.json'))
    calls = []
    def fail(**kwargs):
        calls.append(1)
        raise OSError('unavailable')
    monkeypatch.setattr('etf_news._daum', fail)
    for _ in range(2):
        material._daum_batch.cache_clear()
        with pytest.raises(OSError):
            material.daum_batch(123)
    assert len(calls) == 1
    with pytest.raises(OSError):
        material.daum_batch(124)
    assert len(calls) == 2
