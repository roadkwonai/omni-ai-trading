"""Render the same intraday table used by the trading desk."""
import json

import pytest
from streamlit.testing.v1 import AppTest

from streamlit_namuh import jev_symbol_detail as detail


@pytest.mark.parametrize('summary,compacted,local,expected,source', [
    ({'to': '0925', 'last': 66900, 'vs_vwap_pct': 0.13, 'range_position_pct': 73},
     True, False, ('요청 축약으로 생략',) * 3, 'Jev 전송 입력'),
    ({'to': '0925', 'last': 66900, 'high': 69300, 'low': 60400, 'vwap': 66900,
      'vs_vwap_pct': 0.0, 'from': '0901', 'bars': 25, 'session_source': 'nh_quote'},
     True, True, (69300, 60400, 66900), '축약 전 로컬 기록'),
    ({'to': '0925', 'last': 66900, 'high': 69300, 'low': 60400, 'bars': 10,
      'vwap_partial': True, 'session_source': 'nh_quote'},
     False, False, (69300, 60400, '계산 자료 부족'), 'Jev 전송 입력'),
])
def test_intraday_table_renders_values_and_provenance(summary, compacted, local, expected, source):
    app = AppTest.from_string(f"""
from streamlit_namuh.jev_symbol_detail import render_intraday_summary
render_intraday_summary({summary!r}, compacted={compacted!r}, local={local!r})
""").run()
    assert not app.exception
    row = app.dataframe[0].value.iloc[0]
    assert tuple(row[['고가(원)', '저가(원)', 'VWAP(원)']]) == expected
    if 'vs_vwap_pct' in summary:
        assert row['VWAP 대비(%)'] == summary['vs_vwap_pct']
    assert any(source in caption.value for caption in app.caption)


def test_no_summary_explains_missing_record():
    app = AppTest.from_string(f"""
from {detail.__name__} import render_intraday_summary
render_intraday_summary({{}}, compacted=False, local=False)
""").run()
    assert not app.exception
    assert not app.dataframe
    assert any('분봉 요약 기록이 없습니다' in caption.value for caption in app.caption)


def test_round_switch_loads_only_selected_snapshot_and_preserves_sent_input(tmp_path):
    from research_store import record_input

    symbol = '437730'
    sent = {'to': '0925', 'last': 66900, 'vs_vwap_pct': 0.13, 'range_position_pct': 73}
    inputs = {'question': 'candidate', 'criteria': {symbol: '삼현'},
              'state': {'intraday_summary': {symbol: sent}}}
    answer = {'choice': 'WAIT', 'request_metrics': {'context_preflight': {'compacted': True}}}
    path = tmp_path / 'market-research.sqlite3'
    old_digest = record_input('jev', 'candidate', inputs, answer, path=path)
    snapshot = {**sent, 'high': 69300, 'low': 60400, 'vwap': 66813.14}
    new_digest = record_input('jev', 'candidate', inputs,
                              {**answer, 'local_intraday_summary': {symbol: snapshot, '005930': {'high': 1}}},
                              path=path)
    events = [
        {'cycle_id': 'new', 'event': 'jev_shadow', 'jev': {'input_digest': new_digest}},
        {'cycle_id': 'new', 'event': 'market_context', 'market_bars': {symbol: [
            {'bsop_time': '092500', 'stck_oprc': 66700, 'stck_hgpr': 66900,
             'stck_lwpr': 66600, 'stck_prpr': 66900, 'vol': 100}]}},
    ]
    script = f"""
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from streamlit_namuh.jev_symbol_detail import render
render(Path({str(tmp_path)!r}), '437730', '삼현', '삼현', {events!r}, [],
       datetime.now(ZoneInfo('Asia/Seoul')), 'test', {{}}, {{}})
"""
    app = AppTest.from_string(script)
    app.session_state['test_detail_tab'] = '가격·거래량·수급'
    app.run()
    assert not app.exception
    assert app.selectbox[0].value == new_digest
    assert app.dataframe[0].value.iloc[0]['고가(원)'] == 69300
    app.selectbox[0].set_value(old_digest).run()
    assert not app.exception
    assert app.dataframe[0].value.iloc[0]['고가(원)'] == '요청 축약으로 생략'
    app.session_state['test_detail_tab'] = '저장된 입력'
    app.selectbox[0].set_value(new_digest).run()
    assert not app.exception
    raw = json.loads(app.json[0].value)
    assert raw['입력'] == inputs
    assert raw['응답'] == answer
    chart_app = AppTest.from_string(script).run()
    assert not chart_app.exception
    assert chart_app.selectbox[0].value == new_digest
    spec = chart_app.get('vega_lite_chart')[0].proto.spec
    chart = json.loads(spec)
    assert chart['vconcat'][0]['layer'][2]['mark']['type'] == 'rule'
    assert any('VWAP 기준선은 축약 전 로컬 기록' in item.value for item in chart_app.caption)


@pytest.mark.parametrize('summary,compacted,local,label,expected', [
    ({'to': '0925', 'high': None, 'vs_vwap_pct': 0.0}, True, False, '고가(원)', '기록 없음'),
    ({'to': '0925', 'from': '0901', 'bars': 25}, True, False, '종가(원)', '기록 없음'),
    ({'to': '0925', 'vwap_partial': True}, True, True, 'VWAP(원)', '계산 자료 부족'),
    ({'to': '0925', 'vwap_partial': True}, False, False, 'VWAP 대비(%)', '계산 자료 부족'),
])
def test_missing_reason_requires_evidence(summary, compacted, local, label, expected):
    app = AppTest.from_string(f"""
from streamlit_namuh.jev_symbol_detail import render_intraday_summary
render_intraday_summary({summary!r}, compacted={compacted!r}, local={local!r})
""").run()
    assert not app.exception
    assert app.dataframe[0].value.iloc[0][label] == expected
