import json
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import patch

import nh_paper_isolated as runner
import strategy_map as m

KST = ZoneInfo('Asia/Seoul')
SETTINGS = {'entry_confidence': 0.6, 'sell_confidence': 0.7, 'take_profit_half_pct': 1.0, 'take_profit_all_pct': 2.0,
            'stop_loss_pct': 2.0, 'add_step_pct': 0.7, 'trend_half_pct': 2.0, 'trend_trail_pct': 1.5, 'overnight_max_manwon': 300}


def AT(h, mi, day=12):
    return datetime(2026, 11, day, h, mi, tzinfo=KST)


def state(**extra):
    base = {'time': AT(10, 0).isoformat(), 'phase': m.phase(AT(10, 0)), 'engine': 'jev', 'auto': True, 'budget': {},
            'settings': SETTINGS, 'settings_status': 'default', 'modes': {'jev': True, 'decision': True}, 'market_fresh': True,
            'indices': {'코스피': {'regime': '하락장', 'tone': '약세', 'change_pct': -1.2}},
            'holdings': {}, 'exit_plans': [], 'stop_file': False, 'services': {},
            'sources': [{'name': n, 'time': None, 'age_min': None, 'limit_min': 1, 'used_for': '', 'fresh': False}
                        for n in ('NH 시세·1분봉', '시장 상황(국면·수급·테마·해외)', '순위·관심종목')]}
    return {**base, **extra}


class StrategyMapTests(unittest.TestCase):
    def test_phase_boundaries_match_the_runner(self):
        self.assertEqual((m.ENTRY_CUTOFF, m.FLATTEN_AT), (runner.ENTRY_CUTOFF, runner.FLATTEN_AT))
        self.assertEqual([m.phase(AT(h, mi))[0] for h, mi in ((8, 59), (9, 0), (14, 29), (14, 30), (14, 40), (15, 0))],
                         ['pre_open', 'entry', 'entry', 'no_new_buys', 'flatten', 'closed'])  # orders from 09:00 (2026-11-19)
        self.assertEqual(m.phase(AT(10, 0, day=14))[0], 'closed_day')

    def test_route_follows_engine_switch_phase_and_holdings(self):
        self.assertEqual(m.active_route(state())[0][:2], ['nh', 'jev'])
        self.assertEqual(m.active_route(state(auto=False))[0], ['halt', 'entry'])
        self.assertEqual(m.active_route(state(phase=m.phase(AT(14, 45)), holdings={'069500': 3}))[0][0], 'quote')
        self.assertEqual(m.active_route(state(phase=m.phase(AT(20, 0))))[0], ['ledger'])

    def test_main_path_moves_forward_over_real_edges(self):
        for st in (state(), state(auto=False), state(phase=m.phase(AT(14, 45)), holdings={'1': 1})):
            diagram = m.spec(st)
            cols = {n['id']: n['col'] for n in diagram['nodes']}
            edges = {(e['from'], e['to']) for e in diagram['edges']}
            route = diagram['mainPath']
            for a, b in zip(route, route[1:]):
                self.assertIn((a, b), edges)
                self.assertLessEqual(cols[a], cols[b])

    def test_sideways_and_down_use_tighter_stop_without_widening_user_setting(self):
        for configured in (2.0, 0.5):
            st = state()
            st['settings']['stop_loss_pct'] = configured
            for row in m.regime_rows(st):
                expected = min(configured, 1.0) if row['국면'] in ('횡보장', '하락장') else configured
                self.assertIn(f"−{expected:g}%", row['청산'])

    def test_regime_rows_mark_the_current_row_and_mirror_the_runner_rule(self):
        rows = m.regime_rows(state())
        current = [r for r in rows if r['현재']]
        self.assertEqual(len(current), 1)
        self.assertEqual((current[0]['국면'], current[0]['추가 매수(롱)']), ('하락장', '중단'))
        self.assertEqual(m.averaging_down(state()), 'blocked')
        self.assertTrue(runner.averaging_down_blocked({'코스피': {'regime': '하락장', 'today_tone': '약세'}}, '069500', False))
        self.assertEqual(m.averaging_down(state(market_fresh=False)), 'unknown')
        self.assertFalse(any(r['현재'] for r in m.regime_rows(state(market_fresh=False))))

    def test_dot_fallback_highlights_the_route(self):
        text = m.dot(m.spec(state()))
        self.assertIn('"nh" -> "jev"', text)
        self.assertIn('penwidth=2.5', text)

    def test_premarket_context_is_shown_to_jev(self):
        diagram = m.spec(state())
        self.assertIn('오늘 장전 수집 자료', [node['label'] for node in diagram['nodes']])
        edges = {(edge['from'], edge['to']) for edge in diagram['edges']}
        self.assertIn(('premarket', 'jev'), edges)

    def test_the_retired_intraday_vibe_engine_is_not_drawn(self):
        diagram = m.spec(state())  # vibe became the long-term engine on 2026-11-17 (its own tab)
        self.assertNotIn('vibe', {node['id'] for node in diagram['nodes']})
        self.assertFalse([e for e in diagram['edges'] if 'vibe' in (e['from'], e['to'])])

    def test_diagram_uses_saved_values_and_does_not_claim_execution(self):
        st = state(limits={'order_max_krw': 10_000_000, 'daily_buy_krw': 1_000_000_000,
                           'daily_new_symbols': 10, 'daily_loss_krw': 5_000_000},
                   live_switches=[True, False], premarket_available=True, premarket_time=AT(8, 40).isoformat())
        diagram = m.spec(st)
        nodes = {node['id']: node for node in diagram['nodes']}
        self.assertIn('1,000만', nodes['gate']['sublabel'])
        self.assertIn('100,000만', nodes['gate']['sublabel'])
        self.assertIn('ON 1 · OFF 1', nodes['live']['tag'])
        self.assertIn('08:40', nodes['premarket']['tag'])
        self.assertIn('입력 별도 확인', nodes['premarket']['tag'])
        self.assertIn('예상 경로', diagram['meta']['title'])
        self.assertIn('입력 미확인', {n['id']: n for n in m.spec(state())['nodes']}['premarket']['tag'])

    def test_opening_observation_never_shows_entry_route(self):
        with patch('session_times.SESSION_OPEN', '09:30'):  # observation remains only before a later 장 시작
            route, description = m.active_route(state(phase=m.phase(AT(9, 0))))
        self.assertNotIn('order', route)
        self.assertIn('새 주문 없음', description)

    def test_state_reads_account_limits_and_live_switches(self):
        records = {'paper-shared': {'engine': 'jev', 'auto': True, 'budget': {},
                                    'limits': {'order_max_krw': 10_000_000}},
                   'live-a': {'kind': 'live', 'live_orders': True},
                   'live-b': {'kind': 'live', 'invalid': True, 'live_orders': False}}
        with tempfile.TemporaryDirectory() as directory, patch('accounts.load', return_value=records):
            actual = m.state(directory, AT(10, 0))
        self.assertEqual(actual['limits']['order_max_krw'], 10_000_000)
        self.assertEqual(actual['live_switches'], [True, None])

    def test_intraday_sources_are_idle_outside_the_session_not_stale(self):
        records = {'paper-shared': {'engine': 'jev', 'auto': True, 'budget': {}}}
        with tempfile.TemporaryDirectory() as directory, patch('accounts.load', return_value=records):
            before, during = m.state(directory, AT(8, 56)), m.state(directory, AT(10, 0))
        self.assertNotIn('vibe-trading 분석', [src['name'] for src in during['sources']])
        self.assertTrue(all(src['idle'] for src in before['sources']))  # 08:56: nothing runs yet
        self.assertFalse(any(src['idle'] for src in during['sources']))  # in the session a stale source is a warning

    @unittest.skipUnless(shutil.which('node') and m.ARCHIFY.exists(), 'Archify not installed')
    def test_archify_accepts_every_route_and_caches_by_content(self):
        with tempfile.TemporaryDirectory() as d:
            for st in (state(), state(auto=False), state(phase=m.phase(AT(20, 0))),
                       state(phase=('calendar_unknown', '거래일 미확인'))):
                first = m.render(m.spec(st), d)
                self.assertEqual(m.render(m.spec(st), d), first)
                self.assertTrue(first.read_text().lstrip().lower().startswith('<!doctype html'))

    def test_diagram_content_does_not_change_with_the_clock(self):
        # D9: an 'N분 전' tag made every minute a new digest and a new ~770 KB HTML under the runtime folder
        def aged(minutes):
            return state(sources=[{'name': n, 'time': AT(9, 50).isoformat(), 'age_min': minutes, 'limit_min': 45,
                                   'used_for': '', 'fresh': True, 'idle': False}
                                  for n in ('NH 시세·1분봉', '시장 상황(국면·수급·테마·해외)', '순위·관심종목')])
        self.assertEqual(json.dumps(m.spec(aged(3)), sort_keys=True), json.dumps(m.spec(aged(4)), sort_keys=True))

    @unittest.skipUnless(shutil.which('node') and m.ARCHIFY.exists(), 'Archify not installed')
    def test_concurrent_renders_of_one_diagram_all_succeed_and_leave_no_temp_folders(self):
        # D9: two sessions drawing the same new state made Archify publish over the other's file; the losers failed and
        # an interrupted publish left .archify-remove-* folders behind
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as d:
            diagram = m.spec(state())
            with ThreadPoolExecutor(max_workers=4) as pool:
                paths = list(pool.map(lambda _: m.render(diagram, d), range(4)))
            self.assertEqual(len(set(paths)), 1)
            self.assertEqual(sorted(p.suffix for p in Path(d).iterdir()), ['.html', '.json'])

    @unittest.skipUnless(shutil.which('node') and m.ARCHIFY.exists(), 'Archify not installed')
    def test_a_rendered_page_is_as_tall_as_its_diagram(self):
        """2026-11-19: Archify's 100vh canvas made a content-height iframe grow without end (99,548px, blank canvas)."""
        with tempfile.TemporaryDirectory() as d:
            page = m.render(m.spec(state()), d).read_text()
        self.assertEqual(page.count('id="omni-frame"'), 1)
        self.assertLess(page.index('id="omni-frame"'), page.index('</head>'))
        for rule in ('min-height:0!important', '.reader-rail{display:none!important}', '>svg{width:100%!important;height:auto!important', '.container{max-width:none!important'):
            self.assertIn(rule, m.FRAME_CSS)

    def test_the_regime_table_says_what_the_runner_does_for_longs_and_inverses(self):
        # 11-18 review: the table hand-copied the rules: inverse stops long-only (−2% in 상승장, −1% in 하락장), inverse adds
        # 허용 where inverse_gate blocks them, "인버스는 추세형" where the runner uses inverse_quick off a crash day
        from etf_universe import SYMBOLS
        stop = SETTINGS['stop_loss_pct']
        for row in m.regime_rows(state()):
            for tone in row['오늘 흐름'].split('·'):
                view = {'코스피': {'regime': row['국면'], 'today_tone': tone}}
                blocked = runner.averaging_down_blocked(view, SYMBOLS['K200'], False, '코스피')
                self.assertEqual(row['추가 매수(롱)'], '중단' if blocked else '허용', (row['국면'], tone))
            inverse = min(stop, 1.0) if row['국면'] in runner.tightening_regimes(SYMBOLS['INV']) else stop
            self.assertIn(f'손절 −{inverse:g}%', row['인버스 청산'], row['국면'])
            self.assertIn(f"+{runner.INVERSE['quick_tp_pct']:g}% 전량", row['인버스 청산'])
            gate = runner.inverse_gate({'코스피': {'regime': row['국면']}}, '코스피')
            self.assertEqual(row['추가 매수(인버스)'] == '중단', gate == 'inverse_regime_not_falling', row['국면'])
            self.assertNotIn('인버스', row['청산'])  # the long exit alone; the inverse one has its own field

    def test_averaging_down_follows_the_runner_on_every_tone(self):
        for tone, expected in (('약세', 'blocked'), ('혼조', 'blocked'), ('판단 불가', 'blocked'), ('강세', 'allowed')):
            st = state(indices={'코스피': {'regime': '하락장', 'tone': tone, 'change_pct': -1.0}})
            self.assertEqual(m.averaging_down(st), expected, tone)
        self.assertEqual(m.averaging_down(state(indices={'코스피': {'regime': '상승장', 'tone': '약세', 'change_pct': -1.0}})), 'allowed')

if __name__ == '__main__':
    unittest.main()


def test_map_connects_confirmed_fills_to_live_mirror():
    diagram = m.spec(state())
    edges = {(edge['from'], edge['to']) for edge in diagram['edges']}
    assert ('jev', 'live') not in edges
    assert ('ledger', 'live') in edges


def test_strategy_map_uses_current_day_evidence_and_typed_quote(tmp_path):
    import sqlite3
    root = tmp_path / 'shared-etf-paper'
    root.mkdir()
    preflight = tmp_path / 'preflight'
    preflight.mkdir()
    snapshot = {'time': AT(8, 53).isoformat(), 'trading_day': False, 'note': 'krx_holiday'}
    report = preflight / '2026-11-12.jsonl'
    report.write_text(json.dumps(snapshot) + '\n')
    with sqlite3.connect(root / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(event,time,data)')
        for event, at, payload in [
            ('holding_quote', AT(9, 55), {'quote_time': '09:55:00'}),
            ('strategy_settings', AT(10, 0), {'settings': {'early_pullback_on': 0}}),
        ]:
            db.execute('INSERT INTO events_v2 VALUES (?,?,?)', (event, at.isoformat(), json.dumps(payload)))
    observed = m.state(root, AT(10, 1))
    assert observed['phase'][0] == 'closed_day'
    by_name = {item['name']: item for item in observed['sources']}
    assert by_name['NH 호가']['time'] == AT(9, 55).isoformat()
    assert not by_name['NH 호가']['fresh']
    assert by_name['완료 1분봉']['time'] is None
    assert observed['applied_settings']['settings']['early_pullback_on'] == 0
    snapshot.update(note='holiday_table_unavailable:TimeoutError', trading_day=True)
    report.write_text(json.dumps(snapshot) + '\n')
    assert m.state(root, AT(10, 1))['phase'][0] == 'calendar_unknown'


def test_strategy_map_uses_completed_bars_behind_newer_generic_events(tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(event,time,data)')
        for at, payload in [
            (AT(9, 55), {'market_bars': {'K200': [{'bsop_time': '095400'}]}}),
            (AT(10, 0), {'blob': 'x' * 20000}),
        ]:
            db.execute("INSERT INTO events_v2 VALUES ('market_context',?,?)", (at.isoformat(), json.dumps(payload)))
    observed = m.state(tmp_path, AT(10, 1))
    by_name = {item['name']: item for item in observed['sources']}
    assert by_name['완료 1분봉']['time'] == AT(9, 54).isoformat()
    assert by_name['NH 호가']['time'] is None


def test_latest_completed_bar_survives_partial_and_invalid_newer_records(tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(event,time,data)')
        db.executemany('INSERT INTO events_v2 VALUES (?,?,?)', [
            ('market_context', AT(9, 55).isoformat(), '{"market_bars":{"K200":[{"bsop_time":"095400"}]}}'),
            ('market_context', AT(9, 58).isoformat(), '{"market_bars":{"K200":[{"bsop_time":"095700"}]}}'),
            ('market_context', AT(9, 59).isoformat(), '{"market_bars":{"LEV":[{"bsop_time":"095600"}]}}'),
            ('market_context', AT(10, 0).isoformat(), '{"market_bars":{"K200":[{"bsop_time":"100100"},null]}}'),
        ])
    observed = m.state(tmp_path, AT(10, 0))
    source = next(item for item in observed['sources'] if item['name'] == '완료 1분봉')
    assert source['time'] == AT(9, 57).isoformat()
    assert source['fresh']


def test_completed_bars_and_decision_clock_include_openai_holding_review(tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(event,time,data)')
        db.executemany('INSERT INTO events_v2 VALUES (?,?,?)', [
            ('jev_shadow', AT(9, 57).isoformat(), '{"jev_choice":"WAIT"}'),
            ('v2_holding_decision', AT(9, 59).isoformat(), '{"choice":"HOLD","market_bars":{"K200":[{"bsop_time":"095800"}]}}'),
        ])
    observed = m.state(tmp_path, AT(10, 0))
    assert observed['decision_at'] == AT(9, 59).isoformat()
    assert next(item for item in observed['sources'] if item['name'] == '완료 1분봉')['time'] == AT(9, 58).isoformat()


def test_future_records_do_not_count_as_fresh():
    assert m._age(AT(10, 1).isoformat(), AT(10, 0)) is None


def test_shifted_exchange_and_late_v2_do_not_highlight_general_entry():
    from strategy_settings import DEFAULTS
    from session_times import times

    now = AT(15, 33, day=19)
    with patch('session_times.shift_min', return_value=60):
        limits = times(DEFAULTS, now.date())
        assert m.phase(AT(9, 45, day=19), limits)[0] == 'pre_open'
        route, text = m.active_route(state(phase=m.phase(now, limits), v2_window=True))
    assert 'entry' not in route
    assert '선별 v2 별도 창' in text


def test_model_input_and_news_use_their_own_evidence_clocks(tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE model_inputs(time,engine,question,inputs)')
        db.execute('INSERT INTO model_inputs VALUES (?,?,?,?)', (
            AT(10, 0).isoformat(), 'jev', 'candidate',
            json.dumps({'state': {'news_checked_at': AT(9, 58).isoformat()}}),
        ))
    observed = m.state(tmp_path, AT(10, 1))
    by_name = {item['name']: item for item in observed['sources']}
    assert by_name['Jev 후보 입력 기록']['time'] == AT(10, 0).isoformat()
    assert by_name['Jev 뉴스 조회 확인']['time'] == AT(9, 58).isoformat()
    assert by_name['NH 호가']['time'] is None


def test_unreadable_fills_are_unknown_not_zero():
    route, message = m.active_route(state(phase=('no_new_buys', '신규 매수 마감'), holdings=None))
    assert '보유 미확인' in message
    assert 'order' not in route


def test_bad_evidence_rows_do_not_hide_unrelated_records(tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(event,time,data)')
        db.executemany('INSERT INTO events_v2 VALUES (?,?,?)', [
            ('holding_quote', AT(9, 59).isoformat(), '{'),
            ('market_context', AT(9, 58).isoformat(), '{"market_bars":{"K200":[null]}}'),
            ('strategy_settings', AT(9, 57).isoformat(), '{"settings":{"swing_max_days":4}}'),
        ])
    observed = m.state(tmp_path, AT(10, 0))
    assert observed['applied_settings']['settings']['swing_max_days'] == 4
    assert next(item for item in observed['sources'] if item['name'] == '완료 1분봉')['time'] is None


def test_incomplete_market_snapshot_does_not_break_strategy_map(tmp_path):
    (tmp_path / 'market-context.json').write_text(json.dumps({
        'time': AT(10, 0).isoformat(), 'indices': {'KOSPI': {'name': '코스피'}},
    }))
    assert m.state(tmp_path, AT(10, 1))['market_fresh'] is False


def test_quote_just_outside_freshness_limit(tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(event,time,data)')
        db.execute('INSERT INTO events_v2 VALUES (?,?,?)',
                   ('holding_quote', AT(9, 57).isoformat(), '{"quote_time":"09:57:00"}'))
    observed = m.state(tmp_path, AT(10, 0).replace(second=1))
    assert not next(item for item in observed['sources'] if item['name'] == 'NH 호가')['fresh']


def test_graphviz_fallback_quotes_literal_labels():
    diagram = m.spec(state())
    node = next(n for n in diagram['nodes'] if n['id'] == 'nh')
    node.update(label='자료 "확인"', sublabel='시각\\경로')
    expected = json.dumps('자료 "확인"\n시각\\경로\n[기록 없음]', ensure_ascii=False)
    assert f'label={expected}' in m.dot(diagram)


def test_failed_calendar_refresh_keeps_last_confirmed_same_day(tmp_path):
    root = tmp_path / 'shared-etf-paper'
    preflight = tmp_path / 'preflight'
    preflight.mkdir()
    path = preflight / '2026-11-12.jsonl'
    rows = [
        {'time': AT(8, 20).isoformat(), 'trading_day': True, 'note': 'trading_day'},
        {'time': AT(8, 53).isoformat(), 'trading_day': True, 'note': 'holiday_table_unavailable:TimeoutError'},
    ]
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    assert m.state(root, AT(10, 0))['phase'][0] == 'entry'
    rows.append({'time': AT(9, 10).isoformat(), 'trading_day': False, 'note': 'krx_holiday'})
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    assert m.state(root, AT(10, 0))['phase'][0] == 'closed_day'


def test_incomplete_newer_rows_preserve_last_confirmed_quote_and_applied_settings(tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(event,time,data)')
        db.executemany('INSERT INTO events_v2 VALUES (?,?,?)', [
            ('holding_quote', AT(9, 58).isoformat(), '{"quote_time":"09:58:00"}'),
            ('holding_quote', AT(9, 59).isoformat(), '{}'),
            ('strategy_settings', AT(9, 57).isoformat(), '{"settings":{"swing_max_days":4}}'),
            ('strategy_settings', AT(9, 59).isoformat(), '{"settings":[]}'),
        ])
    observed = m.state(tmp_path, AT(10, 0))
    assert observed['applied_settings']['settings']['swing_max_days'] == 4
    assert next(src for src in observed['sources'] if src['name'] == 'NH 호가')['time'] == AT(9, 58).isoformat()


def test_reused_prior_index_is_not_current_and_partial_market_is_retained(tmp_path):
    market = {'name': '코스피', 'regime': {'label': '하락장'}, 'flow': '약세',
              'change_pct': -2, 'traded_at': AT(15, 30, day=11).isoformat()}
    path = tmp_path / 'market-context.json'
    path.write_text(json.dumps({'time': AT(10, 0).isoformat(),
                                'indices': {'KOSPI': market, 'KOSDAQ': {'name': '코스닥'}}}))
    observed = m.state(tmp_path, AT(10, 1))
    assert observed['indices']['코스피']['current'] is False
    assert '코스닥' not in observed['indices']
    assert m.averaging_down(observed) == 'unknown'
    assert not any(row['현재'] for row in m.regime_rows(observed))
    market['traded_at'] = AT(10, 0).isoformat()
    path.write_text(json.dumps({'time': AT(10, 0).isoformat(),
                                'indices': {'KOSPI': market, 'KOSDAQ': {'name': '코스닥'}}}))
    observed = m.state(tmp_path, AT(10, 1))
    assert observed['indices']['코스피']['current'] is True
    assert m.averaging_down(observed) == 'blocked'


def test_source_timestamp_is_rendered_in_korea_time():
    src = m._source('Jev 뉴스 조회 확인', '2026-11-12T00:59:00+00:00', 3, '', AT(10, 0), False)
    assert src['time'] == AT(9, 59).isoformat()
    assert src['fresh']


def test_recent_preopen_quote_remains_reference_only_after_open():
    market = {'regime': {'label': '하락장'}, 'flow': '약세', 'change_pct': -2,
              'traded_at': AT(8, 57).isoformat()}
    context = {'time': AT(9, 1).isoformat(), 'indices': {'KOSPI': market}}
    cards = m._index_cards(context, AT(9, 3), True)
    assert cards['코스피']['traded_at'] == AT(8, 57).isoformat()
    assert cards['코스피']['current'] is False


def test_inactive_pullback_protection_is_shown_as_disabled():
    observed = state(settings={**SETTINGS, 'averaging_down_guard': 0})
    assert m.averaging_down(observed) == 'disabled'
    assert {row['추가 매수(롱)'] for row in m.regime_rows(observed)} == {'제한 꺼짐'}
    assert next(node for node in m.spec(observed)['nodes'] if node['id'] == 'add')['tag'] == '낙폭 추가 제한 꺼짐'


def test_fallback_index_needs_confirmed_trading_day():
    now = AT(10, 0)
    context = {'time': now.isoformat(), 'indices': {'KOSPI': {
        'regime': {'label': '하락장'}, 'flow': '약세', 'status': 'FALLBACK', 'traded_at': now.isoformat(),
    }}}
    assert not m._index_cards(context, now, None)['코스피']['current']
    assert m._index_cards(context, now, True)['코스피']['current']


def test_premarket_metadata_without_usable_inputs_does_not_count_as_available(tmp_path):
    from premarket import FILE

    now = AT(10, 0)
    (tmp_path / FILE).write_text(json.dumps({'trading_day': str(now.date()), 'time': now.isoformat(), 'sections': {}}))
    observed = m.state(tmp_path, now)
    assert observed['premarket_time'] == now.isoformat()
    assert not observed['premarket_available']


def test_calendar_reader_keeps_confirmed_record_through_bad_utf8(tmp_path):
    preflight = tmp_path / 'preflight'
    preflight.mkdir()
    good = {'time': AT(8, 20).isoformat(), 'trading_day': True, 'note': 'trading_day'}
    bad = b'{"time":"2026-11-12T08:53:00+09:00","note":"\xff"}\n'
    (preflight / '2026-11-12.jsonl').write_bytes((json.dumps(good) + '\n').encode() + bad)
    assert m.state(tmp_path / 'shared-etf-paper', AT(10, 0))['phase'][0] == 'entry'


def test_bad_clock_and_missing_model_input_do_not_mask_valid_evidence(tmp_path):
    import sqlite3

    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2(event,time,data)')
        db.executemany("INSERT INTO events_v2 VALUES ('holding_quote',?,?)", [
            (AT(9, 57).isoformat(), '{"quote_time":"09:57:00"}'),
            (AT(9, 58).isoformat(), '{"quote_time":"09:99:00"}'),
            (AT(9, 59).isoformat(), '{"quote_time":"10:00:00"}'),
        ])
    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE model_inputs(time,engine,question,inputs)')
        db.executemany("INSERT INTO model_inputs VALUES (?,'jev','candidate',?)", [
            (AT(9, 57).isoformat(), '{"state":{}}'),
            (AT(9, 59).isoformat(), '[]'),
        ])
    observed = m.state(tmp_path, AT(10, 0))
    sources = {src['name']: src for src in observed['sources']}
    assert sources['NH 호가']['time'] == AT(9, 57).isoformat()
    assert sources['Jev 후보 입력 기록']['time'] == AT(9, 57).isoformat()


def test_model_route_reflects_applied_switches():
    assert m.active_route(state(modes=None))[0] == ['ledger']
    assert m.active_route(state(modes={'jev': False, 'decision': False}))[0] == ['ledger']
    assert m.active_route(state(modes={'jev': False, 'decision': True}))[1].startswith('Decision 후보 판단')
