from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from profit_ladder_evidence import evaluate_strength

NOW = datetime(2026, 11, 30, 10, 10, tzinfo=ZoneInfo('Asia/Seoul'))


def sample():
    bars = [{'bsop_time': (NOW - timedelta(minutes=i + 1)).strftime('%H%M%S'),
             'bsop_date': '20261130', 'stck_lwpr': 110 - i, 'stck_hgpr': 114 if i == 0 else 112 - i,
             'stck_prpr': 113 if i == 0 else 111 - i, 'vol': 200 if i < 5 else 100}
            for i in range(10)]
    quote = {'iem_cd': '005930', 'wghn_avrg_prc': 105, 'bidp': 113,
             'hoga_bsop_hour': '10:10:00'}
    view = {'as_of': '2026-11-30T10:10', '코스피': {'today_change_pct': 0.3, 'today_tone': '강세'},
            'theme_groups_today_pct': {'반도체': 2.0}}
    movers = {'time': NOW.isoformat(), 'theme_picks': [{'code': '005930', 'group': '반도체'}],
              'rows': {'005930': {'index': 'KOSPI'}}}
    catalyst = {'time': NOW.isoformat(), 'stocks': {'005930': {'direction': '호재', 'items': [
        {'title': '실적 개선', 'type': '실적', 'source': 'publisher', 'direction': 1,
         'time': (NOW - timedelta(hours=1)).isoformat()}]}}}
    return bars, quote, view, movers, catalyst


def test_valid_evidence_uses_existing_snapshots_without_external_calls():
    evidence, reason = evaluate_strength(NOW, '005930', *sample())
    assert reason == 'confirmed' and evidence.ready(NOW.timestamp())


def test_existing_gate_can_take_a_quarter_below_exit_on_confirmed_rebound(monkeypatch, tmp_path):
    import live_adaptive_reentry as adaptive

    bars, quote, view, movers, catalyst = sample()
    view['코스피']['regime'] = '하락장'
    view['코스피'].update(today_tone='약세', today_change_pct=-.3)
    view['index_intraday'] = {'코스피': {'as_of': '10:09'}}
    stop = {'status': 'stop', 'time': NOW - timedelta(minutes=6), 'exit_price': 115, 'reentries': 0}
    model = {'symbol': '005930', 'choice': 'BUY', 'confidence': .65, 'at': NOW.isoformat()}
    monkeypatch.setattr(adaptive, 'confirmed_stop', lambda *args: stop)

    def signal_for(stop, now, view):
        return adaptive.rebound_signal(now, '005930', stop['time'], bars, quote, view, movers, catalyst, model)

    args = (None, tmp_path, '005930', 'watchlist_strength', {'005930': 115}, 114, NOW, view, '코스피')
    decision, _ = adaptive.entry_guard(*args, signal_for=signal_for)
    assert (decision.reason, decision.size_fraction) == ('rebound_exception', .25)
    bars.pop(1)
    bars.append({**bars[-1], 'bsop_time': '095900'})
    decision, _ = adaptive.entry_guard(*args, signal_for=signal_for)
    assert (decision.status, decision.reason) == ('unknown', 'rebound_evidence_unconfirmed')


@pytest.mark.parametrize('which', ['stale_bars', 'future_bar', 'bad_date', 'zero_volume', 'stale_quote',
                                    'wrong_symbol', 'no_sector', 'weak_sector', 'falling_market',
                                    'expired_market', 'unknown_catalyst', 'negative_catalyst'])
def test_missing_stale_or_opposing_evidence_fails_closed(which):
    bars, quote, view, movers, catalyst = sample()
    if which == 'stale_bars':
        bars[0]['bsop_time'] = '100000'
    if which == 'future_bar':
        bars[0]['bsop_time'] = '101100'
    if which == 'bad_date':
        bars[0]['bsop_date'] = '20261127'
    if which == 'zero_volume':
        for row in bars:
            row['vol'] = 0
    if which == 'stale_quote':
        quote['hoga_bsop_hour'] = '10:00:00'
    if which == 'wrong_symbol':
        quote['iem_cd'] = '000660'
    if which == 'no_sector':
        movers['theme_picks'] = []
    if which == 'weak_sector':
        view['theme_groups_today_pct']['반도체'] = 0.1
    if which == 'falling_market':
        view['코스피']['today_tone'] = '약세'
    if which == 'expired_market':
        view['as_of'] = '2026-11-30T10:00'
    if which == 'unknown_catalyst':
        catalyst['stocks']['005930']['items'] = []
    if which == 'negative_catalyst':
        catalyst['stocks']['005930']['items'][0]['direction'] = -1
    evidence, reason = evaluate_strength(NOW, '005930', bars, quote, view, movers, catalyst)
    assert evidence is None and reason != 'confirmed'


def test_observation_keeps_provenance_and_deduplicates_status_by_position(tmp_path):
    from profit_ladder_evidence import ObservationJournal

    bars, quote, view, movers, catalyst = sample()
    quote['bidp'] = 106
    journal = ObservationJournal()
    sent = []
    fields = dict(now=NOW, symbol='005930', average=100, peak=106, quantity=10, opened='2026-11-30T09:00:00+09:00',
                  bars=bars, quote=quote, view=view, movers=movers, catalyst=catalyst)
    journal.observe(tmp_path, 'cycle-1', sent.append, **fields)
    journal.observe(tmp_path, 'cycle-2', sent.append, **fields)
    assert len(sent) == 1
    assert sent[0]['threshold_pct'] == 6
    assert sent[0]['status'] == 'confirmed'
    assert sent[0]['quote']['hoga_bsop_hour'] == '10:10:00'
    assert sent[0]['bars']['latest'] == '100900'
    assert sent[0]['market']['sectors'] == {'반도체': 2.0}
    assert sent[0]['catalysts'][0]['source'] == 'publisher'
    journal.observe(tmp_path, 'cycle-3', sent.append, **{**fields, 'movers': {}})
    assert sent[-1]['status'] == 'unavailable'
    assert sent[-1]['reason'] == 'sector_mapping_stale'


def test_invalid_snapshot_shape_still_emits_unavailable_observation(tmp_path):
    from profit_ladder_evidence import ObservationJournal

    bars, quote, view, movers, catalyst = sample()
    sent = []
    ObservationJournal().observe(tmp_path, 'cycle', sent.append, now=NOW, symbol='005930',
                                 average=100, peak=106, quantity=10, opened='2026-11-30T09:00:00+09:00',
                                 bars=bars, quote=quote, view=view, movers={**movers, 'rows': ['bad']},
                                 catalyst=catalyst)
    assert sent[0]['status'] == 'unavailable'
    assert sent[0]['reason'] == 'evidence_invalid'
