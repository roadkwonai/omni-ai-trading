import json
import re
import unittest
import unittest.mock

import guides


class GuideTests(unittest.TestCase):
    def test_every_diagram_builds_with_the_rules_in_force(self):
        v = guides.values()
        for key, (title, build) in guides.DIAGRAMS.items():
            dot = build(v)
            self.assertTrue(dot.startswith('digraph') and dot.count('{') == dot.count('}'), key)
            self.assertNotIn('{v[', dot)  # every value was filled in
        self.assertIn(f"{v['entry_confidence']:.2f}", guides.entry_dot(v))

    def test_the_accounts_guide_explains_the_live_sizing_bases(self):
        rows = dict(dict(guides.GUIDES['accounts']['sections'])['실계좌 매수 크기 기준 · 1주 기준과 금액 기준'])
        for name in ('1주 기준', '금액 기준', '1주 미만 몫', '차이가 나는 곳', '바꾸면'):
            self.assertIn(name, rows)

    def test_every_screen_guide_is_complete_and_points_to_real_diagrams(self):
        for key, guide in guides.GUIDES.items():
            self.assertTrue(guide['purpose'] and guide['steps'], key)
            self.assertTrue(set(guide['diagrams']) <= set(guides.DIAGRAMS) | {'limits', 'engines'}, key)  # rule cards · comparison cards
        self.assertEqual(set(guides.TOPICS), set(guides.TOPIC_TEXT))

    def test_premarket_and_held_position_guides_reflect_current_flow(self):
        v = guides.values()
        data = guides.data_dot(v)
        self.assertIn('premarket -> jev', data)
        self.assertIn('premarket -> vibe', data)
        self.assertIn('보유 중이면 추가 매수', guides.strength_dot(v))
        self.assertNotIn('이미 보유한 종목은 건너', guides.topic('strength', v))
        rows = dict((k, (a, b)) for k, a, b in guides.engine_rows(v))
        self.assertIn(f"{v['order_start']}부터 주문 시간 조건 확인", rows['판단 주기'][0])
        self.assertIn('국면 판정', rows['판단'][1])

    def test_app_tabs_use_existing_guide_keys(self):
        source = open(guides.__file__.replace('guides.py', 'app.py'), encoding='utf-8').read()
        used = set(re.findall(r"help_row\('(\w+)'", source)) | {'etf', 'live_desk'}
        self.assertTrue(used <= set(guides.GUIDES), used - set(guides.GUIDES))

    def test_new_listing_guides_use_the_saved_holding_limits_and_time_stop(self):
        # 11-18 review: "신규주는 한 번에 한 종목" was hard-coded while ipo_max_positions is a 1~3 setting
        v = {**guides.values(), 'ipo_max_positions': 2, 'ipo_daily_max': 3, 'ipo_time_stop_min': 60}
        for text in (guides.ipo_dot(v), json.dumps(guides.ipo_flow(v), ensure_ascii=False), guides.topic('ipo', v)):
            self.assertNotIn('한 번에 한 종목', text)
            self.assertIn('동시 2종목', text)
            self.assertIn('60분', text)

if __name__ == '__main__':
    unittest.main()


def _topic_page(key):
    import guides
    guides.topic_view(key, guides.values())


def test_topics_render_as_summary_card_and_callouts_and_limits_as_rule_cards():
    """2026-11-19: topics were one wall of markdown; 제한 규칙 a long bullet list."""
    from streamlit.testing.v1 import AppTest
    from restrictions import RULES
    page = AppTest.from_function(_topic_page, args=('limits',), default_timeout=30).run()
    assert not page.exception
    html = ' '.join(m.value for m in page.markdown)
    assert html.count('class="gd-rule gd-') == len(RULES)
    assert 'gd-badge gd-on' in html and 'gd-badge gd-fix' in html and '\\~' not in html
    page = AppTest.from_function(_topic_page, args=('oversold',), default_timeout=30).run()
    html = ' '.join(m.value for m in page.markdown)
    assert 'class="gd-lead"' in html and '>근거</span>' in html and '>바꾸는 곳</span>' in html


def test_the_live_topic_describes_the_accounts_as_they_are():
    import guides
    with unittest.mock.patch('accounts.load', return_value={
            'live-1': {'kind': 'live', 'label': '실계좌 1', 'engine': 'jev', 'live_orders': True},
            'live-2': {'kind': 'live', 'label': '실계좌 2', 'engine': 'longterm'},
            'live-3': {'kind': 'live', 'label': '실계좌 3', 'engine': 'jev', 'live_orders': True, 'invalid': True}}):
        text = guides.live_text()
    assert '실계좌 1 Jev 트레이딩(실주문 스위치 켜짐)' in text
    assert '실계좌 2 장기투자(실주문 스위치 꺼짐)' in text
    assert '실계좌 3 Jev 트레이딩(설정 확인 필요)' in text
    assert '저장된 계좌 설정' in text and '--execute' in text and 'HALT' in text
    assert '관찰 모드' not in text and '인버스' not in text and '1,000,000,000' not in text


def test_opening_clock_and_research_boundaries_in_strategy_guides():
    import guides
    values = {**guides.values(), 'order_start': '10:00'}
    assert '10:00' in guides.entry_dot(values)
    assert '09:10' not in guides.entry_dot(values)
    assert '10:00부터 주문' in guides.topic('engines', values)
    assert '10:00부터 주문' in guides.engine_rows(values)[1][1]
    assert '확정 체결' in guides.live_dot(values)
    closing = guides.topic('closing', values)
    for term in ('Jev 보유 이월', 'NXT 가상', '수동 재현', '참고 가격'):
        assert term in closing
    assert '격리' in guides.topic('research', values)


def test_opening_carry_review_is_independent_of_candidate_rediscovery():
    from strategy_detail import flow

    edges = {(edge['from'], edge['to']) for edge in flow('opening')['edges']}
    assert ('open', 'carry') in edges
    assert ('candidate', 'carry') not in edges


def test_strategy_screen_guide_distinguishes_expected_path_and_recorded_evidence():
    guide = guides.GUIDES['strategy']
    steps = ' '.join(guide['steps'])
    assert '예상 경로' in steps and '오늘 마지막 판단 기록' in steps
    assert '지금 적용 중인 판단 단계' not in steps
    assert '완료 1분봉' in guides.topic('data', {})


def test_strategy_docs_search_explains_start_and_bar_timestamps():
    from liner_topics import find_guides

    result = next(hit for hit in find_guides('전략 구조에서 주문 시작 기준과 완료 1분봉 시각은?')
                  if hit['문서'] == 'docs/dashboard.md' and hit['항목'] == '전략 구조')
    assert '지연장' in result['본문']
    assert '가장 최근' in result['본문'] and '완료 1분봉' in result['본문']


def test_safety_guide_distinguishes_runner_stop_from_new_buy_pause():
    safety = guides.safety_dot(guides.values())
    assert 'STOP 파일' in safety and '보유 손절·익절 감시 중단' in safety
    assert '자동매매 OFF' in safety and '보유 감시 계속' in safety


def test_entry_flow_shows_that_the_order_guard_can_block_a_selected_candidate():
    diagram = guides.entry_flow(guides.values())
    assert any(edge['from'] == 'gate' and edge['to'] == 'wait' for edge in diagram['edges'])


def test_exit_diagrams_show_the_same_partial_sell_conditions():
    values = {**guides.values(), 'partial_sell_conf': 0.61, 'partial_sell_pct': 27, 'sell_confidence': 0.72}
    label = '0.61 이상 · 0.72 미만'
    graph = guides.exit_flow(values)
    partial = next(node for node in graph['nodes'] if node['id'] == 'partial')
    assert label in partial['sublabel'] and '27%' in partial['sublabel'] and 'Decision OFF' in partial['sublabel']
    fallback = guides.exit_dot(values)
    assert label in fallback and '27%' in fallback and 'Decision OFF' in fallback
    assert '설정상 일부 매도 신뢰도 범위 없음' in guides.exit_dot({**values, 'partial_sell_conf': 0.72})


def test_live_guide_distinguishes_the_two_account_order_screens_and_zero_fills():
    guide = guides.GUIDES['live']
    steps = ' '.join(guide['steps'])
    assert 'Jev 미러 계좌' in steps and '주문·정리 → 실체결 기록' in steps
    assert '장기투자 계좌' in steps and '주문·체결' in steps
    assert '체결 0건' in guides.GUIDES['summary']['terms']['실계좌']
    assert '실체결이 없는 날(관찰 모드)' not in guides.GUIDES['summary']['terms']['실계좌']


def test_live_diagrams_apply_the_same_order_permissions_to_both_account_types():
    flow = guides.live_flow()
    edges = {(edge['from'], edge['to']) for edge in flow['edges']}
    assert {('mirror', 'permission'), ('ltlive', 'permission'), ('permission', 'observe'),
            ('permission', 'guard'), ('guard', 'blocked'), ('guard', 'broker'), ('broker', 'fills')} <= edges
    for term in ('--execute', '자동매매 ON', '실주문 스위치 ON', 'HALT', '접수·체결·잔량'):
        assert term in guides.live_dot()


def test_schedule_guide_and_document_search_cover_model_and_history_controls():
    from liner_topics import find_guides

    screen = guides.GUIDES['schedule']
    steps = ' '.join(screen['steps'])
    for control in ('최근 실행순', '이름순', '작업 상세 · 실행 이력', '예약 작업 이전'):
        assert control in steps
    assert '관측' in screen['terms']
    assert '직접 호출 없음' in screen['terms']
    matches = find_guides('자동 작업의 최근 실행 모델과 작업 상세 · 실행 이력은 어디서 봐?')
    assert any(row['문서'] == 'docs/automation.md' and '작업 상세 · 실행 이력' in row['본문'] for row in matches)


def test_api_guide_distinguishes_selected_period_and_today_health():
    from liner_topics import find_guides

    guide = guides.GUIDES['api']
    steps = ' '.join(guide['steps'])
    assert '선택 기간' in steps and '현재 상태' in steps
    assert '정규장이 늦게 열리는 날' in guide['terms']['지연']
    matches = find_guides('API별 연동 상태에서 지연과 호출 없음은 어떻게 읽나요?')
    assert any(row['문서'] == 'docs/integrations.md' and '선택 기간' in row['본문'] for row in matches)


def test_public_dashboard_guide_covers_every_top_level_tab():
    from pathlib import Path
    from prefs import TABS

    doc = Path(guides.__file__).resolve().parents[1] / 'docs' / 'dashboard.md'
    headings = set(re.findall(r'^### (.+)$', doc.read_text(encoding='utf-8'), re.M))
    assert not set(TABS) - headings


def test_history_journal_and_report_guides_describe_their_distinct_navigation():
    from liner_topics import find_guides

    for key, controls in {
        'market': ('시장 요약', '기준 시각', '시장 자료 갱신', '오늘의 장전 상세 분석'),
        'etf': ('사이드바의 계좌', '증권사 잔고·주문 원본', '모의 매매내역 보기'),
        'live_desk': ('사이드바의 계좌', '당일 주문·체결', '이 계좌 매매내역 보기'),
        'trade_history': ('자산·성과', '보유주식', '체결·손익', '연결 해제된 계좌 포함', '실계좌 합산'),
        'journal': ('이날 일지 다시 만들기', '매매·차트', '매매관점 리포트', '모은 시각', '시작일과 종료일'),
        'report_library': ('상세 필터', '날짜 기준', '감사 회차', '문서 선택'),
    }.items():
        steps = ' '.join(guides.GUIDES[key]['steps'])
        assert all(control in steps for control in controls)
    assert any(row['항목'] == '매매내역' for row in find_guides('매매내역에서 연결 해제된 계좌 포함은 어디에 있나요?'))
    assert any(row['항목'] == '리포트' for row in find_guides('리포트 보관함에서 감사 회차를 어떻게 찾나요?'))


def test_operations_guides_cover_each_view_and_the_two_step_restore():
    from liner_topics import find_guides
    from prefs import OPS_VIEWS

    keys = ('ops', 'schedule', 'ai', 'api', 'skills', 'report_publish', 'backup')
    assert set(OPS_VIEWS) == {guides.GUIDES[key]['title'].removeprefix('운영 → ') for key in keys}

    steps = ' '.join(guides.GUIDES['backup']['steps'])
    assert '검증 통과' in steps and '서비스 상태를 확인할 수 없으면' in steps
    assert '백업 가져오기' in steps and '새 계정·새 기기 점검' in steps
    assert any(row['문서'] == 'docs/portability.md' for row in find_guides('백업 가져오기 전에 검증을 어떻게 확인하나요?'))


def test_sidebar_guide_selects_the_active_screen_and_account():
    from prefs import OPS_VIEWS, TABS

    for tab in TABS:
        key = guides.guide_key_for_screen(tab)
        if tab not in ('트레이딩 현황', '운영'):
            assert guides.GUIDES[key]['title'] == tab
    for view in OPS_VIEWS:
        key = guides.guide_key_for_screen('운영', ops_view=view)
        assert guides.GUIDES[key]['title'].removeprefix('운영 → ') == view
    assert guides.guide_key_for_screen('트레이딩 현황', account='paper-shared') == 'etf'
    assert guides.guide_key_for_screen('트레이딩 현황', account='live-2') == 'live_desk'


def test_both_trading_guides_explain_how_to_confirm_pending_order_results():
    for key in ('etf', 'live_desk'):
        sections = dict(guides.GUIDES[key]['sections'])
        details = dict(sections['미체결 주문 확인'])
        assert '마지막 확인' in details['체결 대기 주문']
        assert '한 건' in details['미체결 주문 관리']
        assert '요청을 저장' in details['취소·정정 결과']
        assert '오늘 정정 요청 기록' in details['취소·정정 결과']


def test_comparison_guide_explains_period_and_daily_return_bases():
    guide = guides.GUIDES['compare']
    steps = ' '.join(guide['steps'])
    assert all(word in steps for word in ('시작일과 종료일', '월요일부터 오늘', '표본 부족'))
    bases = guide['terms']['Jev 수익률']
    assert '기간 평균 투입금' in bases and '그날 최대 투입금' in bases
    assert '복리' in guide['terms']['장기투자 수익률']


def test_summary_and_longterm_guides_use_actual_refresh_and_plan_locations():
    summary = ' '.join(guides.GUIDES['summary']['steps'])
    assert '실계좌 잔고 지금 갱신' in summary and '원금 설정' in summary
    longterm = ' '.join(guides.GUIDES['longterm']['steps'])
    assert '계좌·실행 → 포트폴리오·주문' in longterm
    assert '리포트·감사 → 전략 리포트' in longterm
    assert '이전 판단' in longterm
    assert '같은 마감일' in longterm and '계획에 기록된 보유 비중' in longterm
