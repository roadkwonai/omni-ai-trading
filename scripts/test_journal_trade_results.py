import journal_trade_results as trades
import report_figures as figures
import report_quality as quality


SOURCE = '# 매매일지\n\n## 3. 종목별 차트로 본 매매\n\n작성자 해석\n\n## 4. 시장과 수급\n\n본문\n'


def _record():
    def fill(side, qty, price, pnl=None):
        return {'side': side, 'symbol': '005930', 'qty': qty, 'price': price, 'pnl': pnl}
    return {'books': {
        'paper': {'label': '모의', 'fills': [fill('BUY', 1, 100), fill('BUY', 2, 130),
                                          fill('SELL', 2, 200, 150), fill('SELL', 1, 220)]},
        'longterm': {'label': '가상', 'fills': [fill('SELL', 1, 120, -25)]},
        'live-2': {'label': '실계좌 2 (장기투자)', 'fills': [fill('SELL', 1, 900000, 876543)]},
    }}


def test_rows_and_totals_share_the_same_confirmed_sale_calculation():
    first, *_ = trades.trade_rows(_record())
    assert (first.buy_price, first.buys, first.sells, first.realized, first.missing) == (120, 2, 2, 150, 1)
    assert trades.totals(_record()) == ((876668, 1), (876543, 0), (125, 1))


def test_portable_trade_template_is_reproducible_scoped_and_checks_its_total():
    text = figures.format_report_markdown(trades.install(SOURCE, _record()))
    assert text == figures.format_report_markdown(trades.install(text, _record()))
    assert trades.check(text, required=True) == []
    assert '실계좌 2' not in text and '876,543' not in text and '900,000' not in text
    assert '+125원 · 손익 미확인 1건 제외' in text
    assert '작성자 해석' in trades.without_table(text)
    assert trades.check(text.replace('+125원', '+126원'), required=True) == [
        '모의·가상 실현손익 합계가 종목별 표와 일치하지 않습니다.']
    assert trades.check(text.replace('모의 (Jev)', '실계좌 2'), required=True)
    assert trades.check(SOURCE, required=True)
    assert trades.check(trades.install(SOURCE, {}), required=True) == []


def test_versioned_writer_output_requires_the_reviewed_table():
    key = '2026-11-27'
    body = quality.template_text('journal', key).replace(quality.AUTHOR_PROMPT, '분석 [출처](https://example.com)')
    rendered = quality.prepare('journal', key, trades.install(body, _record()))
    assert quality.check_source('journal', key, rendered, extra='{"_journal_trade_summary_version": 1}') == []
    assert any('체결 요약' in issue for issue in quality.check_source('journal', key, trades.without_table(rendered),
                                                                    extra='{"_journal_trade_summary_version": 1}'))
