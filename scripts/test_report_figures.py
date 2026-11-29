import json

import report_figures as F
import report_pages as rp


def test_callouts_turn_github_alerts_into_labelled_boxes():
    html = rp.markdown('> [!WARNING] 확인할 것\n> VIX가 **25**를 넘으면 미룬다.\n\n> [!참고]\n> 그냥 참고\n\n> 평범한 인용')
    out = F.callouts(html)
    assert '<aside class="callout warning" role="note" aria-label="주의">' in out and '확인할 것</p>' in out
    assert 'VIX가 <strong>25</strong>를' in out  # inline markup and its spacing survive
    assert 'class="callout note"' in out and out.count('<blockquote>') == 1  # a plain quote stays a quote


def test_marks_skip_code():
    assert F.marks('<p>==핵심== <code>==x==</code></p>') == '<p><mark>핵심</mark> <code>==x==</code></p>'


def test_korean_emphasis_renders_without_backslash_or_literal_asterisks():
    phrase = '**KRX 일별 통계가 오류(0건)**라서'
    escaped = r'\*\*중요\*\* 안내'
    literal = f'`{escaped}`\n\n```text\n{phrase}\n```'
    text = f'- {phrase}\n- {escaped}\n\n{literal}'
    fixed = F.normalize_emphasis(text)
    assert fixed.endswith(literal) and F.for_streamlit(text) == fixed
    assert F.normalize_emphasis(fixed) == fixed
    html = rp.markdown(text)
    assert '<strong>KRX 일별 통계가 오류(0건)</strong>\u200b라서' in html
    assert '<strong>중요</strong> 안내' in html
    assert F.inline_text(phrase) == 'KRX 일별 통계가 오류(0건)라서'
    assert not F.has_literal_emphasis(html)
    assert F.has_literal_emphasis('<p>**오류(0건)**라서</p>')


def test_scenario_diagram_uses_only_explicit_table_responses():
    table = ('| 시나리오 | 확인 조건 | 대응 |\n|---|---|---|\n'
             '| **상승** | 거래량 | 기존 조건 확인 |\n| 혼조 | 지연 | 대기 |\n')
    assert F.scenario_steps(table) == (('상승', '기존 조건 확인'), ('혼조', '대기'))
    assert F.scenario_steps(table.replace('확인 조건', '설명')) == ()


def test_report_dividers_split_sections_once_and_keep_literal_code():
    source = '## 처음\n\n자료\n\n---\n\n## 다음\n\n```text\n## 코드 제목\n```\n\n## 끝\n\n### 하위\n본문\n'
    fixed = F.format_report_markdown(source)
    assert fixed.count('\n---\n') == 2
    assert '```text\n## 코드 제목\n```' in fixed and F.format_report_markdown(fixed) == fixed


def test_signed_changes_have_color_without_rewriting_urls_or_code():
    source = '본문 +1.20%, −2.40%, -1,230억 원, +0.00% `-5%` [자료](https://example.org/-2%)\n\n```text\n+9%\n```'
    colored = F.color_report_moves(source)
    assert ':red[+1.20%], :blue[−2.40%], :blue[-1,230억 원], +0.00%' in colored
    assert '`-5%` [자료](https://example.org/-2%)' in colored
    assert colored.endswith('```text\n+9%\n```')


def test_signed_table_changes_have_color_when_the_unit_is_in_the_heading():
    source = ('| 순매수 (억 원) | 수량(주) | 기준 시각 |\n|---|---|---|\n'
              '| **+10,597** / -17,224 | 3,733,270주 (+8,081주) | 11-27 15:30 |\n'
              '| +0 | 0주 (+0주) | 2026-11-27 |\n')
    colored = F.color_report_moves(source)
    assert '**:red[+10,597]** / :blue[-17,224]' in colored
    assert '3,733,270주 (:red[+8,081주])' in colored
    assert '| +0 | 0주 (+0주) | 2026-11-27 |' in colored
    assert '11-27 15:30' in colored


def test_table_with_signed_change_column_gets_bars_once():
    body, _ = rp.decorate(rp.markdown('| 지표 | 등락 |\n|---|---|\n| 나스닥 | -2.67% |\n| VIX | +18.70% |\n| 금 | −0.73% |\n'))
    out = F.table_charts(body)
    assert out.count('class="bars"') == 1 and 'bar up' in out and 'bar down' in out and '+18.7%' in out
    short, _ = rp.decorate(rp.markdown('| 지표 | 등락 |\n|---|---|\n| 나스닥 | -2.67% |\n| VIX | +18.70% |\n'))
    assert 'class="bars"' not in F.table_charts(short)  # fewer than three rows: no chart


def test_chart_blocks_and_bad_specs():
    line = F.chart_block(json.dumps({'type': 'line', 'title': '순자산', 'series': [{'name': 'a', 'points': [['1', 1], ['2', 2], ['3', 1.5]]}]}))
    assert '<polyline' in line and '순자산' in line
    bar = F.chart_block(json.dumps({'type': 'bar', 'data': [{'label': 'x', 'value': -1}, {'label': 'y', 'value': 2}]}))
    assert 'bar-row' in bar
    assert '차트를 그리지 못했습니다' in F.chart_block('{bad')


def test_page_has_theme_button_and_figures_and_passes_check(tmp_path, monkeypatch):
    md = tmp_path / 'premarket-2026-11-18.md'
    md.write_text('# 장전\n\n## 1. 시장\n\n> [!TIP]\n> ==핵심==\n\n```chart\n{"type":"bar","title":"t","data":[{"label":"a","value":1},{"label":"b","value":-2}]}\n```\n\n'
                  '```archify-workflow\n{"meta":{"title":"흐름"}}\n```\n')
    monkeypatch.setattr(rp, 'ARCHIFY', tmp_path / 'missing.mjs')  # no archify: a warning box, the page still builds
    out = rp.preview('premarket', md, tmp_path / 'site')
    page = out.read_text()
    assert rp.check(page) == [] and 'class="theme-toggle"' in page and 'assets/theme.js' in page
    assert 'callout tip' in page and '<mark>핵심</mark>' in page and 'bar-row' in page and '도식을 그리지 못했습니다' in page
    assert (tmp_path / 'site/assets/theme.js').exists()
