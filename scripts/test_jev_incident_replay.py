"""Synthetic replay of the November 30 Jev request-size failures.

The original failed request bodies and charts were not stored. These fixtures
represent the recorded error counts and large duplicated context, not the
original requests or provider token counts.
"""
from copy import deepcopy
from io import BytesIO

import pytest
from PIL import Image

from jev_context import compact_current_context
from jev_request import JevRequestRejected, prepare_request


@pytest.fixture
def image():
    output = BytesIO()
    Image.new('RGB', (280, 280)).save(output, 'PNG')
    return output.getvalue()


def incident_request(extra_news):
    news = [
        {'title': f'시장 기사 {i} ' + '가' * 500, 'published': '2026-11-30T08:00:00+09:00',
         'publisher': '언론사'}
        for i in range(extra_news)
    ]
    state = {
        'chart': 'chart',
        'chart_as_of': {'005930': '090000'},
        'premarket_context': {
            'as_of': '2026-11-30T08:50:00+09:00',
            'global_daily': {'NASDAQ': {'change_pct': -1}},
            'nxt_premarket': {'as_of': '2026-11-30T08:45:00+09:00', 'rows': [{'code': '005930'}]},
            'news': news,
            'disclosures': [{'title': '공시', 'code': '005930'}],
        },
        'market_regime_themes_global': {'as_of': '2026-11-30T09:00:00+09:00', 'regime': 'down'},
        'recent_news_headlines': [{'title': '현재 시장 기사', 'published': '2026-11-30T09:00:00+09:00'}],
        'investor_daily_net_qty': {'005930': {'foreign': 7}},
        'watchlist_details': {'005930': {'name': '삼성전자'}},
        'trading_journal': {'sessions': [{'recap': '나' * 5500}]},
        'own_track_record': {'summary': '다' * 900},
    }
    return {
        'model': 'jev-1.14.0',
        'state': state,
        'assets': {'chart': {}},
        'questions': {'candidate': {'type': 'choice', 'instructions': '당일 근거를 판단한다.',
                                    'criteria': {'005930': '후보', 'WAIT': '대기'}}},
    }


@pytest.mark.parametrize('news_items', [18, 15], ids=['http-400-shape', 'preflight-rejection-shape'])
def test_large_incident_shaped_requests_preserve_current_evidence_and_fit_local_budget(image, news_items):
    payload = incident_request(news_items)
    original = deepcopy(payload)
    with pytest.raises(JevRequestRejected, match='context_budget_question'):
        prepare_request(payload, image, 'chart')

    prepared = prepare_request(
        payload, image, 'chart',
        optional_state=('trading_journal', 'past_falls_reference', 'own_track_record'),
        compact_state=compact_current_context,
    )
    sent = prepared.payload['state']
    for field in ('chart', 'chart_as_of', 'market_regime_themes_global', 'recent_news_headlines',
                  'investor_daily_net_qty', 'watchlist_details'):
        assert sent[field] == original['state'][field]
    for field in ('as_of', 'global_daily', 'nxt_premarket'):
        assert sent['premarket_context'][field] == original['state']['premarket_context'][field]
    assert prepared.context['question_bytes_max'] <= 24 * 1024
    assert prepared.context['request_context_bytes'] <= 32 * 1024
    assert prepared.payload['questions'] == original['questions']
    assert payload == original
