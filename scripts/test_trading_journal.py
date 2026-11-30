import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import trading_journal as tj


def test_journal_system_preserves_selection_replay_counts(tmp_path, monkeypatch):
    import daily_improvement

    summary = {'status': 'replayed', 'checked': 4, 'would_wait': 3,
               'would_pass': 0, 'unverified': 1}
    monkeypatch.setattr(tj, 'ROOT', tmp_path)
    monkeypatch.setattr(tj, 'REVIEWS', tmp_path)
    monkeypatch.setattr(daily_improvement, 'build', lambda day: {'selection_replay': summary})
    assert tj.system('2026-11-30')['selection_replay'] == summary

KST = ZoneInfo('Asia/Seoul')


def fill(time, side, qty, price, pnl=None, ret=None, symbol='005930'):
    return {'time': time, 'symbol': symbol, 'side': side, 'qty': qty, 'price': price, 'amount': qty * price, 'pnl': pnl,
            'return_pct': ret, 'path': 'Jev 후보'}


DAY = [fill('2026-11-16T09:30:00', 'BUY', 10, 1000), fill('2026-11-16T10:00:00', 'SELL', 5, 1100, 500, 10.0),
       fill('2026-11-16T11:00:00', 'SELL', 5, 900, -500, -10.0), fill('2026-11-16T13:00:00', 'BUY', 2, 500, symbol='000660'),
       fill('2026-11-16T14:00:00', 'SELL', 2, 600, 200, 20.0, symbol='000660')]


class JournalTests(unittest.TestCase):
    def test_report_chart_uses_only_paper_fills_and_keeps_markdown_structure(self):
        paper = [fill('2026-11-16T09:30:00', 'BUY', 1, 1000),
                 fill('2026-11-16T10:00:00', 'SELL', 1, 1100, 100, 10.0)]
        live = [fill('2026-11-16T11:00:00', 'SELL', 1, 2000, 999, 99.9)]
        record = {'day': '2026-11-16', 'books': {
            'paper': {'label': '모의', 'fills': paper, 'performance': tj.performance(paper)},
            'live-1': {'label': '실계좌', 'fills': live, 'performance': tj.performance(live)},
        }}
        markdown = tj.report_md(record)
        chart = json.loads(markdown.split('```chart\n', 1)[1].split('\n```', 1)[0])
        self.assertEqual(chart['series'], [{'name': '모의 (Jev)', 'points': [['10:00', 100]]}])
        self.assertIn('\n---\n', markdown)
        self.assertNotIn('```chart', tj.report_md({'day': '2026-11-16', 'books': {}}))

    def test_period_report_chart_uses_paper_cumulative_values(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'j.sqlite3'
            for day, pnl in (('2026-11-13', 300), ('2026-11-16', -100)):
                fills = [fill(f'{day}T10:00:00', 'SELL', 1, 1000, pnl, pnl / 10)]
                tj.store({'day': day, 'books': {'paper': {'label': '모의', 'fills': fills, 'performance': tj.performance(fills)}}}, db)
            markdown = tj.period_report_md(tj.build_period('month', '2026-11', db))
            chart = json.loads(markdown.split('```chart\n', 1)[1].split('\n```', 1)[0])
            self.assertEqual(chart['series'][0]['points'], [['2026-11-13', 300], ['2026-11-16', 200]])

    def test_staged_merge_rejects_incomplete_or_mismatched_before_writing(self):
        import journal_template as template
        import journal_trade_results as results
        import report_pages

        with tempfile.TemporaryDirectory() as d, patch.object(tj, 'REVIEWS', Path(d)), \
                patch.object(report_pages, 'LOCK', Path(d) / 'report.lock'):
            db = Path(d) / 'j.sqlite3'
            tj.store({'day': '2026-11-16', 'books': {}}, db)
            md, js = Path(d) / 'draft.md', Path(d) / 'draft.json'
            previous = Path(d) / 'journal-2026-11-16.md'
            previous.write_text('기존 일지', encoding='utf-8')
            md.write_text('# 잘못된 일지', encoding='utf-8')
            js.write_text(json.dumps({'day': '2026-11-16', 'summary': '요약'}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '검사 실패'):
                tj.merge_draft('2026-11-16', md, js, db)
            self.assertEqual(previous.read_text(encoding='utf-8'), '기존 일지')
            sections = '\n\n'.join(f'## {heading}\n\n내용 [출처](https://example.com)' for heading in template.headings('day'))
            md.write_text(f'{template.title("day", "2026-11-16")}\n\n> 요약\n\n{sections}', encoding='utf-8')
            js.write_text(json.dumps({'day': '2026-11-17', 'summary': '요약'}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '요청한 날짜'):
                tj.merge_draft('2026-11-16', md, js, db)
            js.write_text(json.dumps({'day': '2026-11-16', 'summary': '요약'}), encoding='utf-8')
            def refill(record):
                self.assertFalse(report_pages.LOCK.exists())
                record['issues'] = {'시황': [{'title': '수집 기사'}]}
                return True

            with patch.object(tj, 'refill_issues', side_effect=refill):
                self.assertEqual(tj.merge_draft('2026-11-16', md, js, db), '2026-11-16')
            merged = tj.load('2026-11-16', db)
            self.assertEqual(merged['perspective']['summary'], '요약')
            self.assertEqual(merged['issues']['시황'][0]['title'], '수집 기사')
            stored = previous.read_text(encoding='utf-8')
            self.assertIn('\n---\n', stored)
            self.assertEqual(results.check(stored, required=True), [])
            self.assertEqual(json.loads(previous.with_suffix('.json').read_text())[results.VERSION_FIELD], results.VERSION)
            html, _ = report_pages.render('journal', '2026-11-16', previous)
            self.assertIn('모의·가상 실현손익 합계', html)
            self.assertNotIn('journal-trades:', html)

    def test_multiple_charts_read_the_same_ledger_only_once(self):
        import sqlite3
        from contextlib import closing
        import sqlite_ro

        day = '2026-11-26'
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with closing(sqlite3.connect(root / 'trading-ledger.sqlite3')) as conn, conn:
                conn.execute('CREATE TABLE events_v2(time TEXT, data TEXT)')
                codes = ('005930', '000660', tj.MARKET_PROXY)
                bars = [{'bsop_time': f'{9 + n // 60:02}{n % 60:02}00', 'stck_oprc': 10, 'stck_hgpr': 11,
                         'stck_lwpr': 9, 'stck_prpr': 10, 'vol': 5} for n in range(351)]
                data = {code: [dict(bar, stck_prpr=10 + i) for bar in bars] for i, code in enumerate(codes)}
                conn.execute('INSERT INTO events_v2 VALUES (?, ?)', (f'{day}T14:50:00', json.dumps({'market_bars': data})))
                conn.execute('INSERT INTO events_v2 VALUES (?, ?)', ('2026-11-27T14:50:00', json.dumps({'market_bars': data})))
            with patch.object(tj, 'ROOT', root), patch.object(sqlite_ro, 'ro_connect', wraps=sqlite_ro.ro_connect) as reads, \
                 patch('oversold_research.fetch', return_value=[]):
                got = tj.charts(day, [*codes, codes[0]])
            self.assertEqual({code: (r['source'], len(r['bars']), r['bars'][-1][4]) for code, r in got.items()},
                             {code: ('NH (실행기 기록)', 351, 10 + i) for i, code in enumerate(codes)})
            self.assertEqual(reads.call_count, 1)

    def test_performance_of_a_day(self):
        p = tj.performance(DAY)
        self.assertEqual((p['buys'], p['sells'], p['bought_krw'], p['realized_krw']), (2, 3, 11000, 200))
        self.assertEqual((p['wins'], p['losses'], p['win_rate'], p['profit_factor']), (2, 1, 67, 1.4))
        self.assertEqual((p['avg_win_pct'], p['avg_loss_pct'], p['return_on_buys_pct']), (15.0, -10.0, 1.82))
        self.assertEqual(p['peak'], {'time': '2026-11-16T10:00:00', 'realized_krw': 500})  # the day's best minute
        self.assertEqual(p['by_symbol'], {'000660': 200, '005930': 0})
        self.assertEqual((p['best_trade']['pnl'], p['worst_trade']['pnl']), (500, -500))
        self.assertEqual(tj.performance([])['realized_krw'], 0)

    def test_store_days_period_and_brief(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'j.sqlite3'
            for day, pnl in (('2026-11-13', 300), ('2026-11-16', -100), ('2026-12-01', 50)):
                rows = [fill(f'{day}T09:30:00', 'BUY', 1, 1000), fill(f'{day}T10:00:00', 'SELL', 1, 1000 + pnl, pnl, pnl / 10)]
                tj.store({'day': day, 'books': {'paper': {'label': '모의 (Jev)', 'fills': rows, 'performance': tj.performance(rows)}},
                          'system': {'by_entry_route': {'Jev 후보': {'n': 1, 'wins': int(pnl > 0), 'realized_krw': pnl}}},
                          'perspective': {'summary': f'{day} 요약', 'engine_notes': ['전쟁 뉴스에 지수 ETF가 크게 흔들림']}}, db)
            self.assertEqual([r['day'] for r in tj.days('2026-11', '2026-11', db)], ['2026-11-13', '2026-11-16'])  # a month
            self.assertEqual(len(tj.days('2026', '2026', db)), 3)  # a year
            book = tj.period(tj.days('2026-11', '2026-11', db))['paper']
            self.assertEqual((book['performance']['realized_krw'], book['up_days'], book['max_drawdown_krw']), (200, 1, -100))
            self.assertEqual((book['best_day'][0], book['worst_day'][0]), ('2026-11-13', '2026-11-16'))
            b = tj.brief(datetime(2026, 11, 17, 9, 0, tzinfo=KST), db=db)
            self.assertEqual([s['day'] for s in b['sessions']], ['2026-11-16', '2026-11-13'])  # before today, newest first
            self.assertEqual(b['sessions'][0]['engine_notes'], ['전쟁 뉴스에 지수 ETF가 크게 흔들림'])
            self.assertEqual(tj.brief(db=Path(d) / 'missing.sqlite3'), {})

    def test_merge_attaches_the_written_perspective(self):
        with tempfile.TemporaryDirectory() as d, patch.object(tj, 'REVIEWS', Path(d)):
            db = Path(d) / 'j.sqlite3'
            tj.store({'day': '2026-11-16', 'books': {}, 'perspective': None}, db)
            (Path(d) / 'journal-2026-11-16.json').write_text(json.dumps({'summary': '하루 요약', 'retrospective': ['복기']}, ensure_ascii=False))
            tj.merge('2026-11-16', db)
            self.assertEqual(tj.load('2026-11-16', db)['perspective']['retrospective'], ['복기'])

    def test_merge_picks_up_the_improvement_report_written_after_collection(self):
        with tempfile.TemporaryDirectory() as d, patch.object(tj, 'REVIEWS', Path(d)):
            db = Path(d) / 'j.sqlite3'
            tj.store({'day': '2026-11-16', 'books': {}, 'system': {'health': 'ok', 'improvement_report': None}}, db)
            tj.merge('2026-11-16', db)  # no report yet: stays empty
            self.assertIsNone(tj.load('2026-11-16', db)['system']['improvement_report'])
            (Path(d) / 'improvement-2026-11-16.md').write_text('# 개선안', encoding='utf-8')
            tj.merge('2026-11-16', db)
            system = tj.load('2026-11-16', db)['system']
            self.assertEqual((system['improvement_report'], system['health']), ('# 개선안', 'ok'))


    def test_issue_ranking_stars_and_report_sections(self):
        record = {'day': '2026-11-16', 'books': {'paper': {'label': '모의 (Jev)', 'fills': [fill('2026-11-16T09:30:00', 'BUY', 1, 1000)],
                                                         'performance': tj.performance([]), 'round_trips': []}},
                  'market': {'나스닥': {'close': 1.0, 'change_pct': -4.5, 'on': '2026-11-14'}},
                  'issues': {'전쟁·분쟁': [{'title': '중동 전쟁 확전 우려에 공습', 'publisher': 'A', 'link': 'https://a/1'},
                                          {'title': '중동 전쟁 확전 공습 이어져', 'publisher': 'B', 'link': 'https://a/2'}],
                             '미국 증시': [{'title': '뉴욕증시 폭락 나스닥 4% 하락', 'publisher': 'C', 'link': 'https://a/3'}],
                             '코인': [{'title': '비트코인 보합', 'publisher': 'D', 'link': 'https://a/4'}]},
                  'flows': {'market': {'KOSPI': {'개인': 5000.0, '외국인': -4000.0, '기관': -900.0, 'program': {'차익': -10.0, '비차익': -20.0, '전체': -30.0},
                                                 'breadth': {'상승': 100.0, '하락': 800.0}}},
                            'stocks': {'005930': {'외국인': {'shares': 100.0, 'value_100m': 2.0}, '기관': {'shares': -50.0, 'value_100m': -1.0},
                                                  '개인': {'shares': -50.0, 'value_100m': -1.0}, 'provisional': True}}}}
        heads, issues = tj.rank_issues(record)
        self.assertEqual(issues[0]['category'], '미국 증시')  # weight 3 + 폭락 + Nasdaq -4.5% (+2)
        self.assertEqual((issues[0]['stars'], issues[-1]['category'], issues[-1]['stars']), (4, '코인', 1))  # 6 points
        self.assertIn('나스닥 -4.5%', issues[0]['top'][0]['why'])
        self.assertEqual(tj.star_text(3), '★★★☆☆')
        md = tj.report_md(record)
        self.assertIn('## 오늘의 핵심 이슈', md)
        self.assertIn('1. ★★★★☆ **미국 증시 — [뉴욕증시 폭락 나스닥 4% 하락](https://a/3)**', md)
        self.assertIn('| 코스피 | **+5,000** | **-4,000** | -900 | -10 | -20 | -30 | 100 / 800 |', md)
        self.assertIn('| [삼성전자](https://m.stock.naver.com/domestic/stock/005930/total) | +100주 (+2.0억) | -50주 (-1.0억) | -50주 (-1.0억) | 잠정 |', md)


    def test_each_account_reads_its_own_trades_against_the_chart(self):
        """Review 4 (2026-11-19): section 3 pooled the paper and live fills of a code (P&L, counts, averages)."""
        paper = [fill('2026-11-16T09:30:00', 'BUY', 10, 1000), fill('2026-11-16T10:00:00', 'SELL', 10, 1050, 500, 5.0)]
        live = [fill('2026-11-16T09:31:00', 'BUY', 1, 1010), fill('2026-11-16T10:01:00', 'SELL', 1, 1060, 50, 4.95)]
        bars = [['09:00', 1000, 1100, 900, 1000, 10], ['10:30', 1000, 1100, 950, 1050, 10]]
        md = tj.report_md({'day': '2026-11-16', 'charts': {'005930': {'bars': bars, 'prev_close': 990}},
                           'books': {'paper': {'label': '모의 (Jev)', 'fills': paper, 'performance': tj.performance(paper)},
                                     'live-1': {'label': '실계좌 1', 'fills': live, 'performance': tj.performance(live)}}})
        link = tj.stock_link('005930')
        self.assertIn(f'### [005930]({link}) · 모의 (Jev) · 매수 1 · 매도 1 · 실현 +500원', md)
        self.assertIn(f'### [005930]({link}) · 실계좌 1 · 매수 1 · 매도 1 · 실현 +50원', md)
        self.assertIn('- 매수 평균 1,000원', md)
        self.assertIn('- 매수 평균 1,010원', md)
        self.assertNotIn('+550원', md)

    def test_day_list_names_the_stored_days_without_reading_them(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'j.sqlite3'
            self.assertEqual(tj.day_list(db), [])
            for day in ('2026-11-16', '2026-11-13'):
                tj.store({'day': day, 'books': {}}, db)
            self.assertEqual(tj.day_list(db), ['2026-11-13', '2026-11-16'])


class ReviewFixTests(unittest.TestCase):
    """Fixes from the 2026-11-13 review."""

    def test_a_losing_day_has_no_peak_and_no_best_trade(self):
        p = tj.performance([fill('2026-11-11T09:00:00', 'BUY', 1, 100), fill('2026-11-11T10:00:00', 'SELL', 1, 75, -25, -25.0)])
        self.assertIsNone(p['peak'])
        self.assertIsNone(p['best_trade'])
        self.assertEqual(p['worst_trade']['pnl'], -25)

    def test_written_perspective_of_any_shape_is_made_readable(self):
        view = tj.clean_perspective({'summary': 5, 'views': 'abc', 'retrospective': '하나', 'watch_next': ['a', None, 3],
                                     'top_issues': ['x', {'title': 'y', 'stars': float('inf'), 'links': 'z'}], 'sources': {'a': 1}})
        self.assertEqual((view['summary'], view['views'], view['retrospective'], view['watch_next']), ('5', {}, ['하나'], ['a', '3']))
        self.assertEqual([i['title'] for i in view['top_issues']], ['y'])
        self.assertEqual((view['top_issues'][0]['links'], view['sources']), ([], []))
        self.assertEqual(tj.star_count(float('inf')), 3)
        md = tj.report_md({'day': '2026-11-16', 'books': {}, 'perspective': view,
                           'issues': {'시황': [{'title': '코스피 $100 돌파 $ 200'}]}, 'engine_news': [{'title': 't'}]})
        self.assertIn('\\$100', md)
        self.assertNotIn('javascript:', tj.report_md({'day': '2026-11-16', 'books': {}, 'perspective': tj.clean_perspective(
            {'top_issues': [{'title': 'x', 'links': [{'title': 'bad', 'url': 'javascript:alert(1)'}]}],
             'sources': [{'title': 's', 'url': 'javascript:x'}]})}))

    def test_stored_rows_are_cleaned_on_read_and_a_failed_read_is_not_cached(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'j.sqlite3'
            tj.store({'day': '2026-11-16', 'books': {}, 'perspective': {'views': 'abc', 'top_issues': 'x'}}, db)
            self.assertEqual(tj.load('2026-11-16', db)['perspective']['views'], {})
            with patch.object(tj, '_days', side_effect=tj.sqlite3.OperationalError('database is locked')):
                self.assertEqual(tj.days(db=db), [])
            self.assertEqual([r['day'] for r in tj.days(db=db)], ['2026-11-16'])  # the next run reads it

    def test_rebuild_keeps_what_only_that_day_captured(self):
        old = {'day': '2026-11-10', 'books': {}, 'market_context': {'time': 't'},
               'flows': {'market': {'KOSPI': {'개인': 1.0, 'program': {'전체': 5.0}, 'breadth': {'상승': 300}}}},
               'charts': {'X': {'bars': [['09:00', 1, 1, 1, 1, 1]], 'interval': '1m'}, 'Y': {'bars': [['09:00', 1, 1, 1, 1, 1]], 'interval': '60m'}}}
        new = {'day': '2026-11-10', 'books': {}, 'flows': {'market': {'KOSPI': {'개인': 2.0}}},
               'charts': {'X': {'bars': [['09:00', 2, 2, 2, 2, 2]], 'interval': '5m'}, 'Y': {'bars': [['09:00', 3, 3, 3, 3, 3]], 'interval': '5m'}}}
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'j.sqlite3'
            tj.store(old, db)
            with patch.object(tj, 'build', return_value=new):
                tj.rebuild('2026-11-10', db)
            got = tj.load('2026-11-10', db)
        kospi = got['flows']['market']['KOSPI']
        self.assertEqual((kospi['개인'], kospi['program'], kospi['breadth']), (2.0, {'전체': 5.0}, {'상승': 300}))
        self.assertEqual(got['market_context'], {'time': 't'})
        self.assertEqual((got['charts']['X']['interval'], got['charts']['Y']['interval']), ('1m', '5m'))

    def test_rebuild_keeps_fuller_charts_and_what_sources_no_longer_return(self):
        full = [[f'09:{m:02d}', 1, 1, 1, 1, 1] for m in range(30)]
        old = {'day': '2026-11-16', 'books': {}, 'charts': {'X': {'bars': full, 'interval': '1m', 'source': 'NH'}},
               'market': {'코스피': {'close': 5094.64, 'change_pct': -3.7, 'on': '2026-11-16'}, '나스닥': {'close': 1.0, 'on': '2026-11-13'}},
               'issues': {'시황': [{'title': 'a'}], '코인': [{'title': 'b'}]}, 'engine_news': [{'title': 'n'}], 'analysts': {'X': {}}}
        new = {'day': '2026-11-16', 'books': {}, 'charts': {'X': {'bars': full[:1], 'interval': '1m', 'source': 'Yahoo 1m'}},
               'market': {'나스닥': {'close': 2.0, 'on': '2026-11-13'}}, 'issues': {'시황': [], '코인': [{'title': 'c'}]},
               'engine_news': [], 'analysts': {}}
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'j.sqlite3'
            tj.store(old, db)
            with patch.object(tj, 'build', return_value=new):
                tj.rebuild('2026-11-16', db)
            got = tj.load('2026-11-16', db)
        self.assertEqual(len(got['charts']['X']['bars']), 30)  # same interval, more bars: the old chart stays
        self.assertEqual(got['market']['코스피']['change_pct'], -3.7)  # missing now: kept
        self.assertEqual(got['market']['나스닥']['close'], 2.0)  # built later: the fresh value
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'j.sqlite3'
            tj.store({**old, 'built': '2026-11-16T15:29:21+09:00'}, db)
            with patch.object(tj, 'build', return_value=json.loads(json.dumps(new))):
                tj.rebuild('2026-11-16', db)
            kept = tj.load('2026-11-16', db)
            self.assertEqual(kept['market']['나스닥']['close'], 1.0)  # built on the day: the close snapshot
            self.assertEqual(kept['issues'], old['issues'])  # and the headlines the written journal cites
        self.assertEqual(got['issues'], {'시황': [{'title': 'a'}], '코인': [{'title': 'c'}]})
        self.assertEqual((got['engine_news'], got['analysts']), ([{'title': 'n'}], {'X': {}}))

    def test_a_topic_the_news_search_refused_is_asked_again(self):
        # 11-24 15:31: five HTTP 429 left four topics stored as "no article", and nothing asked again
        asked = []
        def search(query, day, **kw):
            asked.append(query)
            return None if asked.count(query) == 1 else [{'title': query}]
        with patch.object(tj, 'ISSUES', {'시황': 'q1', '원자재': 'q2'}), patch.object(tj, 'headlines', side_effect=search), \
             patch.object(tj.time, 'sleep') as rest:
            self.assertEqual(tj.issues('2026-11-24'), {'시황': [{'title': 'q1'}], '원자재': [{'title': 'q2'}]})
        rest.assert_called_once()
        with patch.object(tj, 'ISSUES', {'시황': 'q1'}), patch.object(tj, 'headlines', return_value=[]) as once, \
             patch.object(tj.time, 'sleep', side_effect=AssertionError('nothing failed')):
            self.assertEqual(tj.issues('2026-11-24'), {'시황': []})  # an answer without articles is not a failure
        once.assert_called_once()

    def test_a_failed_search_is_told_from_an_empty_one(self):
        with patch.object(tj.urllib.request, 'urlopen', side_effect=OSError('429')):
            self.assertIsNone(tj.headlines('q', '2026-11-24'))

    def test_news_rate_limit_pauses_all_searches_until_retry_after(self):
        headers = Message()
        headers['Retry-After'] = '120'
        refused = urllib.error.HTTPError('https://example.com', 429, 'limited', headers, None)
        clock = [100.0]
        with patch.object(tj, '_news_retry_after', 0.0), patch.object(tj, '_news_next_request', 0.0), \
             patch.object(tj.time, 'monotonic', side_effect=lambda: clock[0]), patch.object(tj.time, 'sleep') as sleep, \
             patch.object(tj.urllib.request, 'urlopen', side_effect=[refused, OSError('offline')]) as fetch:
            self.assertIsNone(tj.headlines('first', '2026-11-24'))
            self.assertIsNone(tj.headlines('second', '2026-11-24'))
            self.assertEqual(fetch.call_count, 1)
            with patch.object(tj, 'ISSUES', {'시황': 'q1', '원자재': 'q2'}):
                self.assertEqual(tj.issues('2026-11-24'), {'시황': [], '원자재': []})
            sleep.assert_called_once_with(0.0)
            clock[0] += 120
            self.assertIsNone(tj.headlines('second', '2026-11-24'))
            self.assertEqual(fetch.call_count, 2)

    def test_news_requests_are_paced(self):
        with patch.object(tj, '_news_retry_after', 0.0), patch.object(tj, '_news_next_request', 0.0), \
             patch.object(tj.time, 'monotonic', return_value=100.0), patch.object(tj.time, 'sleep') as sleep, \
             patch.object(tj.urllib.request, 'urlopen', side_effect=OSError('offline')):
            tj.headlines('first', '2026-11-24')
            tj.headlines('second', '2026-11-24')
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.0, tj.NEWS_REQUEST_GAP])

    def test_store_versions_distinguish_updates_within_one_second(self):
        import sqlite3

        first = datetime(2026, 11, 27, 16, 30, 0, 1, tzinfo=KST)
        with tempfile.TemporaryDirectory() as d, patch.object(tj, 'datetime') as fake_datetime:
            db = Path(d) / 'journal.sqlite3'
            fake_datetime.now.side_effect = [first, first + timedelta(microseconds=1), first, first + timedelta(microseconds=1)]
            tj.store({'day': '2026-11-27', 'books': {}}, db)
            with sqlite3.connect(db) as conn:
                day_version = conn.execute('SELECT updated FROM days').fetchone()[0]
            tj.store({'day': '2026-11-27', 'books': {}}, db)
            with sqlite3.connect(db) as conn:
                self.assertNotEqual(day_version, conn.execute('SELECT updated FROM days').fetchone()[0])
            period = {'key': '2026-11', 'kind': 'month'}
            tj.store_period(period, db)
            with sqlite3.connect(db) as conn:
                period_version = conn.execute('SELECT updated FROM periods').fetchone()[0]
            tj.store_period(period, db)
            with sqlite3.connect(db) as conn:
                self.assertNotEqual(period_version, conn.execute('SELECT updated FROM periods').fetchone()[0])

    def test_merge_fills_only_the_topics_that_stayed_empty(self):
        with tempfile.TemporaryDirectory() as d, patch.object(tj, 'REVIEWS', Path(d)), \
             patch.object(tj, 'ISSUES', {'시황': 'q1', '원자재': 'q2', '반도체': 'q3'}), \
             patch.object(tj, 'headlines', side_effect=lambda q, day, **kw: None if q == 'q3' else [{'title': q}]) as search:
            db = Path(d) / 'j.sqlite3'
            tj.store({'day': '2026-11-24', 'books': {}, 'issues': {'시황': [{'title': 'kept'}], '원자재': [], '반도체': []}}, db)
            tj.merge('2026-11-24', db)
            self.assertEqual(tj.load('2026-11-24', db)['issues'], {'시황': [{'title': 'kept'}], '원자재': [{'title': 'q2'}], '반도체': []})
            self.assertEqual([c.args[0] for c in search.call_args_list], ['q2', 'q3'])

    def test_market_is_as_of_the_korean_close_of_that_day(self):
        from zoneinfo import ZoneInfo
        ny, utc = ZoneInfo('America/New_York'), ZoneInfo('UTC')
        series = {  # a Korean index whose 11/16 bar the source has dropped, and a US session that opens after the close
            '^KS11': [(datetime(2026, 11, 12, 9, tzinfo=KST), 0, 0, 0, 100.0), (datetime(2026, 11, 13, 9, tzinfo=KST), 0, 0, 0, 99.0)],
            '^KQ11': [(datetime(2026, 11, 13, 9, tzinfo=KST), 0, 0, 0, 50.0), (datetime(2026, 11, 16, 9, tzinfo=KST), 0, 0, 0, 48.0)],
            '^IXIC': [(datetime(2026, 11, 12, 9, 30, tzinfo=ny), 0, 0, 0, 200.0), (datetime(2026, 11, 13, 9, 30, tzinfo=ny), 0, 0, 0, 198.0),
                      (datetime(2026, 11, 16, 9, 30, tzinfo=ny), 0, 0, 0, 190.0)],
            'BTC-USD': [(datetime(2026, 11, 15, tzinfo=utc), 0, 0, 0, 10.0), (datetime(2026, 11, 16, tzinfo=utc), 0, 0, 0, 11.0)],
            # a still-open FX bar is stamped with its last trade time (08:19 KST the next morning), not its start
            'KRW=X': [(datetime(2026, 11, 13, tzinfo=utc), 0, 0, 0, 1000.0), (datetime(2026, 11, 16, 23, 19, tzinfo=utc), 0, 0, 0, 1010.0)],
            'CL=F': [(datetime(2026, 11, 13, tzinfo=ny), 0, 0, 0, 80.0), (datetime(2026, 11, 16, tzinfo=ny), 0, 0, 0, 84.0)]}
        import oversold_research
        with patch.object(oversold_research, 'fetch', side_effect=lambda symbol, *a, **k: series.get(symbol, [])):
            got = tj.market('2026-11-16')
        self.assertNotIn('코스피', got)
        self.assertEqual((got['코스닥']['on'], got['코스닥']['change_pct']), ('2026-11-16', -4.0))
        self.assertEqual((got['나스닥']['on'], got['나스닥']['close']), ('2026-11-13', 198.0))
        self.assertEqual(got['비트코인']['on'], '2026-11-16')  # started 09:00 KST, before the close
        self.assertEqual((got['원/달러']['on'], got['원/달러']['change_pct']), ('2026-11-16', 1.0))
        self.assertEqual(got['WTI 유가']['on'], '2026-11-16')  # futures session began the evening before

    def test_chart_prefers_the_runners_partial_bars_over_a_thinner_source(self):
        own = [[f'{9 + m // 60:02d}:{m % 60:02d}', 1, 1, 1, 1, 1] for m in range(200)]  # 09:00~12:19, not the whole day
        def fetch(symbol, interval, rng, volume=False):
            if interval == '1d':
                return [(datetime(2026, 11, 13, 9, tzinfo=KST), 0, 0, 0, 100.0)]
            return [(datetime(2026, 11, 16, 15, 19, tzinfo=KST), 1, 1, 1, 1, 1)] if interval == '1m' else []
        import oversold_cases
        import oversold_research
        with patch.object(tj, '_ledger_bars', return_value={'100790': own}), patch.object(oversold_research, 'fetch', side_effect=fetch), \
             patch.object(oversold_cases, 'symbol_of', return_value='100790.KQ'):
            got = tj.chart_data('2026-11-16', '100790', today=datetime(2026, 11, 17).date())
        self.assertEqual((len(got['bars']), got['source'], got['prev_close']), (200, 'NH (실행기 기록, 일부 시간)', 100.0))

    def test_chart_uses_kiwoom_minutes_before_yahoo_when_the_runner_has_none(self):
        import kiwoom_data
        import oversold_cases
        import oversold_research
        bars = [(datetime(2026, 8, 3, 9, m, tzinfo=KST), 10, 11, 9, 10, 5) for m in range(3)]
        with patch.object(tj, '_ledger_bars', return_value={}), patch.object(kiwoom_data, 'configured', return_value=True), \
             patch.object(kiwoom_data, 'day_bars', return_value={'bars': bars, 'prev_close': 9.5}), \
             patch.object(oversold_research, 'fetch', return_value=[]) as fetch, \
             patch.object(oversold_cases, 'symbol_of', return_value='005930.KS'):
            got = tj.chart_data('2026-08-03', '005930', today=datetime(2026, 11, 17).date())
        self.assertEqual((got['source'], got['interval'], got['prev_close']), ('Kiwoom 1m', '1m', 9.5))
        self.assertEqual(got['bars'][0], ['09:00', 10, 11, 9, 10, 5])
        self.assertTrue(all(c.args[1] == '1d' for c in fetch.call_args_list))  # no Yahoo minute request

    def test_kiwoom_bars_keep_kiwoom_previous_close_without_a_yahoo_request(self):
        import kiwoom_data
        import oversold_cases
        import oversold_research
        bars = [(datetime(2026, 8, 3, 9, m, tzinfo=KST), 10, 11, 9, 10, 5) for m in range(3)]
        daily = [(datetime(2026, 7, 31, tzinfo=KST), 8.7, 8.7, 8.7, 8.7)]
        with patch.object(tj, '_ledger_bars', return_value={}), patch.object(kiwoom_data, 'configured', return_value=True), \
             patch.object(kiwoom_data, 'day_bars', return_value={'bars': bars, 'prev_close': 9.5}), \
             patch.object(oversold_research, 'fetch', return_value=daily) as fetch, \
             patch.object(oversold_cases, 'symbol_of', return_value='005930.KS'):
            got = tj.chart_data('2026-08-03', '005930', today=datetime(2026, 11, 17).date())
        self.assertEqual(got['prev_close'], 9.5)  # the same raw-price basis as the bars
        fetch.assert_not_called()

    def test_chart_uses_kis_when_nh_and_kiwoom_are_unavailable(self):
        import kis_data
        import kiwoom_data
        import oversold_research

        bar = (datetime(2026, 11, 26, 9, 1, tzinfo=KST), 10, 11, 9, 10, 5)
        with patch.object(tj, '_ledger_bars', return_value={}), patch.object(kiwoom_data, 'configured', return_value=True), \
             patch.object(kiwoom_data, 'day_bars', side_effect=kiwoom_data.KiwoomError), \
             patch.object(kis_data, 'configured', return_value=True), \
             patch.object(kis_data, 'day_bars', return_value={'bars': [bar], 'prev_close': 9}), \
             patch.object(oversold_research, 'fetch') as yahoo:
            got = tj.chart_data('2026-11-26', '005930', today=datetime(2026, 11, 27).date())
        self.assertEqual((got['source'], got['prev_close'], got['bars']), ('KIS KRX 1m', 9, [['09:01', 10, 11, 9, 10, 5]]))
        yahoo.assert_not_called()

    def test_chart_does_not_hide_a_provider_programming_error(self):
        import kiwoom_data

        with patch.object(kiwoom_data, 'configured', return_value=True), \
             patch.object(kiwoom_data, 'day_bars', side_effect=AssertionError('unexpected error')):
            with self.assertRaisesRegex(AssertionError, 'unexpected error'):
                tj.chart_data('2026-11-26', '005930', own=[])

    def test_rebuild_keeps_each_pressure_part_toss_failed_to_return(self):
        good = {'short': {'date': '2026-11-16', 'amount_100m': 7.0}, 'credit': {'date': '2026-11-14', 'margin_balance': 5}, 'lending': None}
        old = {'day': '2026-11-16', 'books': {}, 'flows': {'pressure': {'005930': good}}}
        new = {'day': '2026-11-16', 'books': {}, 'flows': {'pressure': {'005930': {
            'short': {'error': 'RuntimeError'}, 'credit': {'date': '2026-11-16', 'margin_balance': 6}, 'lending': {'error': 'RuntimeError'}}}}}
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'j.sqlite3'
            tj.store(old, db)
            with patch.object(tj, 'build', return_value=new):
                tj.rebuild('2026-11-16', db)
            got = tj.load('2026-11-16', db)['flows']['pressure']['005930']
        self.assertEqual(got['short'], good['short'])  # failed now: the earlier fetch stays
        self.assertEqual(got['credit']['margin_balance'], 6)  # fetched now: the fresh value
        self.assertEqual(got['lending'], {'error': 'RuntimeError'})  # nothing better kept

    def test_investor_leaders_keep_only_rankings_of_that_day(self):
        import toss_data
        ranked = {'외국인': {'ranked_at': '2026-11-17T15:20:00+09:00', 'net_buy': [1]},
                  '개인': {'ranked_at': '2026-11-16T20:20:00+09:00', 'net_buy': [2]}}
        with patch.object(toss_data, 'configured', return_value=True), patch.object(toss_data, 'investor_rankings', return_value=ranked):
            self.assertEqual(list(tj.investor_leaders('2026-11-17')), ['외국인'])

    def test_daily_range_reaches_old_days(self):
        today = datetime.now(KST).date()
        from datetime import timedelta
        self.assertEqual([tj._daily_range(today - timedelta(days=n)) for n in (10, 200, 900)], ['3mo', '2y', '10y'])


if __name__ == '__main__':
    unittest.main()


def test_live_rows_carry_the_holding_after_each_fill_like_the_engine_journal():
    # 11-20: the first long-term live fills broke 종합 현황 (engine_compare.positions read r['after'], KeyError)
    import engine_compare as ec
    fills = [{'time': '2026-11-20T09:40:01+09:00', 'symbol': '379810', 'side': 'BUY', 'qty': 5, 'price': 20000},
             {'time': '2026-11-20T09:41:01+09:00', 'symbol': '379810', 'side': 'SELL', 'qty': 2, 'price': 21000}]
    with patch('live_fills.rows', return_value=fills):
        rows = tj._live_rows('live-2', '장기투자')
    assert [(r['after'], r['avg']) for r in rows] == [(5, 20000.0), (3, 20000.0)]
    assert rows[1]['cost'] == 40000.0 and rows[1]['pnl'] == 2000.0
    assert ec.positions(rows)['379810']['qty'] == 3 and ec.summary(rows)['sells'] == 1
    import engine_compare
    shape = set(engine_compare.journal.__doc__.split('[{')[1].split('}]')[0].replace(' ', '').split(','))
    assert shape <= set(rows[0])  # every key the engine journal promises (11-20: 'after', then 'basis')
