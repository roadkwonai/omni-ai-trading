"""Failure diagnostics and serialization at the Jev HTTP boundary."""
from contextlib import nullcontext
import io
import json
import sqlite3
import urllib.error

import pytest

import nh_etf_auto_v2 as model


def test_json_safe_replaces_nonfinite_values_without_mutating_input():
    source = {'values': [float('nan'), float('inf'), -float('inf'), 4, {'x': 1.5}], 'ok': False}
    assert model.jev_json_safe(source) == {'values': [None, None, None, 4, {'x': 1.5}], 'ok': False}
    assert source['values'][0] != source['values'][0]


def test_jev_http_400_preserves_exception_and_safe_diagnostics(tmp_path, monkeypatch):
    import etf_news
    import jev_activity

    monkeypatch.setattr(model.old, 'dotenv_values', lambda *a, **kw: {'JEV_API_KEY': 'do-not-store-secret'})
    monkeypatch.setattr(jev_activity, 'regular_request', nullcontext)
    monkeypatch.setattr(etf_news, 'supplement_jev_topics', lambda *a: ([], None))
    attempts = []

    def fail(req, timeout):
        attempts.append(json.loads(req.data, parse_constant=lambda x: pytest.fail('invalid JSON constant')))
        body = b'{"error":{"message":"Invalid image dimensions. do-not-store-secret"}}'
        raise urllib.error.HTTPError(req.full_url, 400, 'Bad Request', {'x-typesafe-request-id': 'req_abcd1234'}, io.BytesIO(body))

    monkeypatch.setattr(model.urllib.request, 'urlopen', fail)
    bars = {'005930': [{'bsop_time': f'090{i:02d}00', 'stck_prpr': 100,
                        'stck_oprc': 100, 'stck_hgpr': 101, 'stck_lwpr': 99, 'vol': 1} for i in range(6)]}
    db_path = tmp_path / 'diagnostics.sqlite3'
    with pytest.raises(urllib.error.HTTPError) as raised:
        model._jev7_question(bars, [], 'program_entry', {'BUY': 'buy', 'WAIT': 'wait'},
                             extra_state={'volume': float('nan')}, program_research_db=db_path)
    assert raised.value.code == 400
    assert len(attempts) == 1
    assert attempts[0]['state']['volume'] is None
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT payload FROM snapshots WHERE kind='jev_http_error'").fetchall()
    assert len(rows) == 1
    text = rows[0][0]
    assert 'do-not-store-secret' not in text
    assert 'data_base64' not in text
    details = json.loads(text)
    assert details['http_status'] == 400
    assert details['request_metrics']['context_preflight']['profile'] == 'structured-v1'
    assert details['reason'] == 'image_dimensions'
    assert details['request_id'] == 'req_abcd1234'
    assert details['image_pixels'] == [1200, 300]
    assert details['request_bytes'] > 0
    assert len(details['request_sha256']) == 64


def test_unrecognized_error_response_is_not_persisted(tmp_path):
    secret = 'account-or-secret-do-not-store'
    error = urllib.error.HTTPError('https://example.invalid', 400, 'bad', {}, io.BytesIO(secret.encode()))
    payload = {'state': {'x': 1}, 'model': 'test', 'questions': {'candidate': {'criteria': {'WAIT': 'wait'}}}}
    path = tmp_path / 'errors.sqlite3'
    model.record_jev_http_error(error, payload, b'{}', b'image', 'candidate', path=path)
    with sqlite3.connect(path) as conn:
        text = conn.execute("SELECT payload FROM snapshots WHERE kind='jev_http_error'").fetchone()[0]
    assert secret not in text
    assert json.loads(text)['reason'] == 'unclassified'


@pytest.mark.parametrize('reason', ['json_depth', 'context_budget_question'])
def test_preflight_rejects_invalid_input_before_sending(tmp_path, monkeypatch, reason):
    import jev_activity

    monkeypatch.setattr(jev_activity, 'regular_request', nullcontext)
    monkeypatch.setattr(model.old, 'dotenv_values', lambda *a, **kw: {'JEV_API_KEY': 'test'})
    monkeypatch.setattr(model.urllib.request, 'urlopen', lambda *a, **kw: pytest.fail('invalid request reached HTTP'))
    nested = None
    for _ in range(65):
        nested = [nested]
    db_path = tmp_path / 'preflight.sqlite3'
    extra = {'deep': nested} if reason == 'json_depth' else {'position_notes': '가' * 9000}
    with pytest.raises(ValueError, match=reason):
        model._jev7_question(research_bars(), [], 'program_entry', {'WAIT': 'wait'},
                             extra_state=extra, program_research_db=db_path)
    with sqlite3.connect(db_path) as db:
        details = json.loads(db.execute("SELECT payload FROM snapshots WHERE kind='jev_request_rejected'").fetchone()[0])
    assert details['reason'] == reason
    if reason.startswith('context_budget'):
        assert details['context_preflight']['question_bytes_max'] > 24 * 1024


def research_bars():
    return {'005930': [{'bsop_time': f'09{i:02d}00', 'stck_prpr': 100,
                        'stck_oprc': 100, 'stck_hgpr': 101, 'stck_lwpr': 99, 'vol': 1} for i in range(6)]}


@pytest.mark.parametrize('response,reason', [('not-json', 'response_json'), ('{}', 'response_choice')])
def test_malformed_success_response_is_audited(response, reason, tmp_path, monkeypatch):
    import jev_activity

    monkeypatch.setattr(jev_activity, 'regular_request', nullcontext)
    monkeypatch.setattr(model.old, 'dotenv_values', lambda *a, **kw: {'JEV_API_KEY': 'test'})
    monkeypatch.setattr(model.urllib.request, 'urlopen', lambda *a, **kw: io.StringIO(response))
    path = tmp_path / 'bad-response.sqlite3'
    with pytest.raises(ValueError):
        model._jev7_question(research_bars(), [], 'program_entry', {'WAIT': 'wait'}, program_research_db=path)
    with sqlite3.connect(path) as db:
        payload = db.execute("SELECT payload FROM snapshots WHERE kind='jev_response_rejected'").fetchone()[0]
    assert json.loads(payload)['reason'] == reason


def test_transport_timeout_is_distinct_from_http_or_response_rejection(tmp_path, monkeypatch):
    import jev_activity

    monkeypatch.setattr(jev_activity, 'regular_request', nullcontext)
    monkeypatch.setattr(model.old, 'dotenv_values', lambda *a, **kw: {'JEV_API_KEY': 'test'})

    def timeout(*args, **kwargs):
        raise urllib.error.URLError(TimeoutError('private endpoint detail'))

    monkeypatch.setattr(model.urllib.request, 'urlopen', timeout)
    path = tmp_path / 'transport.sqlite3'
    with pytest.raises(urllib.error.URLError):
        model._jev7_question(research_bars(), [], 'program_entry', {'WAIT': 'wait'}, program_research_db=path)
    with sqlite3.connect(path) as db:
        payload = db.execute("SELECT payload FROM snapshots WHERE kind='jev_transport_error'").fetchone()[0]
    details = json.loads(payload)
    assert details['reason'] == 'timeout'
    assert details['request_metrics']['context_preflight']['profile'] == 'structured-v1'
    assert 'private endpoint detail' not in payload


def test_success_records_provider_tokens_and_timings_without_changing_choice(tmp_path, monkeypatch):
    import jev_activity

    monkeypatch.setattr(jev_activity, 'regular_request', nullcontext)
    monkeypatch.setattr(model.old, 'dotenv_values', lambda *a, **kw: {'JEV_API_KEY': 'test'})
    monkeypatch.setattr(model.urllib.request, 'urlopen', lambda *a, **kw: io.StringIO(json.dumps({
        'model': model.JEV_MODEL, 'usage': {'input_tokens': 321, 'ignored': 'secret'},
        'answers': {'program_entry': {'type': 'choice', 'choice': 'WAIT', 'confidence': 0.5}},
    })))
    db_path = tmp_path / 'metrics.sqlite3'
    result = model._jev7_question(research_bars(), [], 'program_entry', {'WAIT': 'wait'}, program_research_db=db_path)
    assert result['program_entry'] == {'type': 'choice', 'choice': 'WAIT', 'confidence': 0.5}
    with sqlite3.connect(db_path) as db:
        recorded = json.loads(db.execute('SELECT response FROM model_inputs').fetchone()[0])
    metrics = recorded['request_metrics']
    assert metrics['input_tokens'] == 321
    assert metrics['image_pixels'] == [1200, 300]
    assert metrics['criteria_count'] == 1
    assert metrics['total_ms'] >= metrics['chart_ms'] >= 0
    assert metrics['total_ms'] >= metrics['api_ms'] >= 0
    assert 'secret' not in json.dumps(recorded)


def test_metrics_keep_legacy_records_out_of_error_rate(tmp_path):
    from jev_explain import request_metrics

    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE model_inputs(time TEXT, engine TEXT, question TEXT, response TEXT)')
        db.execute('CREATE TABLE snapshots(time TEXT, kind TEXT, payload TEXT)')
        ts = '2026-11-26T10:00:00+09:00'
        for metrics in ({}, {'request_metrics': {'input_tokens': 40, 'total_ms': 10}},
                        {'request_metrics': {'input_tokens': None, 'total_ms': 20}}):
            db.execute('INSERT INTO model_inputs VALUES (?,?,?,?)', (ts, 'jev', 'candidate', json.dumps(metrics)))
        db.execute('INSERT INTO snapshots VALUES (?,?,?)', (ts, 'jev_http_error', json.dumps({
            'question': 'candidate', 'request_metrics': {'total_ms': 9}})))
    row = request_metrics(tmp_path, '2026-11-26')['candidate']
    assert row['success_measured'] == 2 and row['success_unmeasured'] == 1 and row['http_errors_measured'] == 1
    assert row['input_tokens'] == {'samples': 1, 'p50': 40, 'p95': 40}
    assert row['total_ms'] == {'samples': 2, 'p50': 15, 'p95': 20}
    assert request_metrics(tmp_path, '2026-11-26T01:01:00Z') == {}


def test_metrics_isolates_malformed_rows(tmp_path):
    from jev_explain import request_metrics

    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        db.execute('CREATE TABLE model_inputs(time TEXT, engine TEXT, question TEXT, response TEXT)')
        db.execute('CREATE TABLE snapshots(time TEXT, kind TEXT, payload TEXT)')
        ts = '2026-11-26T10:00:00+09:00'
        for raw in ('null', 'bad-json', '{"request_metrics":{"input_tokens":"invalid","total_ms":9}}',
                    '{"request_metrics":{"input_tokens":20,"total_ms":12}}'):
            db.execute('INSERT INTO model_inputs VALUES (?,?,?,?)', (ts, 'jev', 'candidate', raw))
        db.execute('INSERT INTO snapshots VALUES (?,?,?)', (ts, 'jev_http_error', 'null'))
    result = request_metrics(tmp_path, '2026-11-26')
    assert result['candidate']['invalid_rows'] == 2
    assert result['candidate']['input_tokens'] == {'samples': 1, 'p50': 20, 'p95': 20}
    assert result['candidate']['total_ms']['samples'] == 2
    assert result['_unattributed']['invalid_rows'] == 1


def test_archive_uses_the_transmitted_questions(tmp_path, monkeypatch):
    import jev_activity

    monkeypatch.setattr(jev_activity, 'regular_request', nullcontext)
    monkeypatch.setattr(model.old, 'dotenv_values', lambda *a, **kw: {'JEV_API_KEY': 'test'})
    sent = []

    def respond(req, **kwargs):
        sent.append(json.loads(req.data)['questions']['program_entry'])
        return io.StringIO(json.dumps({'model': model.JEV_MODEL, 'answers': {'program_entry': {
            'type': 'choice', 'choice': 'WAIT', 'confidence': 0.5}}}))

    monkeypatch.setattr(model.urllib.request, 'urlopen', respond)
    path = tmp_path / 'archive.sqlite3'
    model._jev7_question(research_bars(), [], 'program_entry', {'WAIT': {'data': float('nan')}},
                         instructions={'example': float('inf')}, program_research_db=path)
    with sqlite3.connect(path) as db:
        saved = json.loads(db.execute('SELECT inputs FROM model_inputs').fetchone()[0])
    assert {key: saved[key] for key in ('criteria', 'instructions')} == {
        key: sent[0][key] for key in ('criteria', 'instructions')}
    assert (saved['question'], saved['model']) == ('program_entry', model.JEV_MODEL)


def test_preflight_sends_the_image_it_validated():
    import base64
    from PIL import Image
    from jev_request import prepare_request

    image = io.BytesIO()
    Image.new('RGB', (280, 300)).save(image, 'PNG')
    payload = {'state': {'chart': 'asset'}, 'questions': {},
               'assets': {'asset': {'type': 'image', 'format': 'png', 'data_base64': 'd3Jvbmc='}}}
    wire = json.loads(prepare_request(payload, image.getvalue(), 'asset').body)
    assert base64.b64decode(wire['assets']['asset']['data_base64']) == image.getvalue()


def test_png_without_end_chunk_is_rejected():
    from PIL import Image
    from jev_request import JevRequestRejected, png_pixels

    image = io.BytesIO()
    Image.new('RGB', (280, 300)).save(image, 'PNG')
    with pytest.raises(JevRequestRejected, match='image_format'):
        png_pixels(image.getvalue()[:-12])


def test_png_with_corrupt_image_data_is_rejected():
    from PIL import Image
    from jev_request import JevRequestRejected, png_pixels

    image = io.BytesIO()
    Image.new('RGB', (280, 300)).save(image, 'PNG')
    damaged = bytearray(image.getvalue())
    damaged[damaged.index(b'IDAT') + 6] ^= 1
    with pytest.raises(JevRequestRejected, match='image_format'):
        png_pixels(bytes(damaged))


def test_animated_png_is_rejected_before_sending():
    from PIL import Image
    from jev_request import JevRequestRejected, png_pixels

    image = io.BytesIO()
    frame = Image.new('RGB', (300, 300), 'black')
    frame.save(image, 'PNG', save_all=True, append_images=[Image.new('RGB', frame.size, 'white')], duration=100)
    with pytest.raises(JevRequestRejected, match='image_animation'):
        png_pixels(image.getvalue())


@pytest.mark.parametrize('problem,reason', [('small_image', 'image_dimensions'), ('wrong_ref', 'image_reference'),
                                           ('large_int', 'json_number_range'), ('large_body', 'request_bytes')])
def test_request_preflight_validates_serialized_limits(problem, reason, monkeypatch):
    from PIL import Image
    import jev_request

    image = io.BytesIO()
    Image.new('RGB', (279 if problem == 'small_image' else 280, 300)).save(image, 'PNG')
    payload = {'state': {'chart': 'other' if problem == 'wrong_ref' else 'chart'},
               'assets': {'chart': {'type': 'image'}}, 'questions': {'entry': {'criteria': {'WAIT': 'wait'}}}}
    if problem == 'large_int':
        payload['state']['x'] = 1 << 2048
    if problem == 'large_body':
        monkeypatch.setattr(jev_request, 'MAX_BODY_BYTES', 30)
    with pytest.raises(jev_request.JevRequestRejected, match=reason):
        jev_request.prepare_request(payload, image.getvalue(), 'chart')


def test_context_preflight_distinguishes_request_and_question_budgets():
    from PIL import Image
    from jev_request import JevRequestRejected, prepare_request

    image = io.BytesIO()
    Image.new('RGB', (280, 280)).save(image, 'PNG')
    payload = {'state': {'chart': 'chart'}, 'assets': {'chart': {}}, 'questions': {
        'candidate': {'instructions': '가' * 9000, 'criteria': {'WAIT': 'wait'}}}}
    with pytest.raises(JevRequestRejected, match='context_budget_question'):
        prepare_request(payload, image.getvalue(), 'chart')
    payload['questions'] = {str(i): {'instructions': '가' * 4000} for i in range(3)}
    with pytest.raises(JevRequestRejected, match='context_budget_request'):
        prepare_request(payload, image.getvalue(), 'chart')


def test_context_preflight_drops_only_optional_fields_before_encoding():
    from PIL import Image
    from jev_request import prepare_request

    image = io.BytesIO()
    Image.new('RGB', (280, 280)).save(image, 'PNG')
    payload = {'state': {'chart': 'chart', 'trading_journal': '가' * 9000,
                         'premarket_context': {'nxt_premarket': {'rows': [{'code': '005930'}]}}},
               'assets': {'chart': {}}, 'questions': {'holding': {'criteria': {'HOLD': 'hold'}}}}
    prepared = prepare_request(payload, image.getvalue(), 'chart', optional_state=('trading_journal',))
    assert prepared.context['dropped'] == ['trading_journal']
    assert prepared.payload['state'] == {k: v for k, v in payload['state'].items() if k != 'trading_journal'}
    assert 'trading_journal' in payload['state']


@pytest.mark.parametrize('spare,expected', [(300, 'included'), (0, 'dropped')])
def test_learning_summary_survives_history_trimming_with_safe_capacity_fallback(monkeypatch, spare, expected):
    from PIL import Image
    import jev_request as request

    image = io.BytesIO()
    Image.new('RGB', (280, 280)).save(image, 'PNG')
    questions = {'candidate': {'criteria': {'WAIT': 'wait'}}}
    essential = {'chart': 'chart', 'recent_news_headlines': [{'title': '현재 뉴스'}]}
    learning = {'version': 1, 'through': '2026-11-27', 'routes': {'watchlist_strength': {'n': 12}}}
    baseline = {'state': essential, 'assets': {'chart': {}}, 'questions': questions}
    limit = request.prepare_request(baseline, image.getvalue(), 'chart').context['question_bytes_max']
    monkeypatch.setattr(request, 'CONTEXT_QUESTION_BYTES', limit + spare)
    payload = {**baseline, 'state': {**essential, 'selection_learning': learning, 'trading_journal': '가' * 1000}}
    result = request.prepare_request(payload, image.getvalue(), 'chart', optional_state=('trading_journal',),
                                     learning_summary=True)
    assert result.context['learning_summary'] == expected
    assert result.context['question_bytes_max'] <= limit + spare
    assert result.payload['state']['recent_news_headlines'] == essential['recent_news_headlines']
    assert result.payload['state'].get('selection_learning') == (learning if spare else None)
    assert 'trading_journal' not in result.payload['state']


@pytest.mark.parametrize('question', ['candidate', 'watchlist'])
@pytest.mark.parametrize('has_learning', [True, False])
def test_entry_and_selection_archive_the_actual_transmitted_learning(tmp_path, monkeypatch, question, has_learning):
    import etf_news
    import jev_activity
    import jev_context
    import research_store
    import selection_learning
    from etf_universe import SYMBOLS
    from selection_learning_audit import audit_day

    learning = {'version': 1, 'through': '2026-11-27', 'routes': {'watchlist_strength': {'n': 12}}} if has_learning else {}
    monkeypatch.setattr(selection_learning, 'brief', lambda **kwargs: learning)
    monkeypatch.setattr(model.old, 'dotenv_values', lambda *a, **kw: {'JEV_API_KEY': 'test'})
    monkeypatch.setattr(jev_activity, 'regular_request', nullcontext)
    monkeypatch.setattr(jev_context, 'context', lambda bars: (bars, {}))
    monkeypatch.setattr(etf_news, 'supplement_jev_topics', lambda *a: ([], None))
    sent = []
    db_path = tmp_path / 'market-research.sqlite3'
    record_input = research_store.record_input
    monkeypatch.setattr(research_store, 'record_input', lambda *a, **kw: record_input(*a, path=db_path))

    def respond(req, timeout):
        sent.append(json.loads(req.data))
        return io.StringIO(json.dumps({'model': model.JEV_MODEL, 'answers': {question: {
            'type': 'choice', 'choice': 'WAIT', 'confidence': 1.0,
        }}}))

    monkeypatch.setattr(model.urllib.request, 'urlopen', respond)
    bars = {name: research_bars()['005930'] for name in SYMBOLS}
    model._jev7_question(bars, [], question, {'WAIT': 'wait'},
                         extra_state={'trading_journal': {'estimate': '가' * 10000}})
    assert len(sent) == 1
    with sqlite3.connect(db_path) as db:
        time, inputs, response = db.execute('SELECT time,inputs,response FROM model_inputs').fetchone()
    assert json.loads(inputs)['state'] == sent[0]['state']
    assert sent[0]['state'].get('selection_learning') == (learning or None)
    metrics = json.loads(response)['request_metrics']['context_preflight']
    expected = 'included' if has_learning else 'unavailable'
    assert metrics['learning_summary'] == expected
    assert metrics['question_bytes_max'] <= 24 * 1024
    assert metrics['request_context_bytes'] <= 32 * 1024
    row, = audit_day(time[:10], db_path)['requests']
    assert (row['question'], row['total'], row[expected]) == (question, 1, 1)


def test_context_budget_cannot_remove_the_validated_chart_reference(monkeypatch):
    from PIL import Image
    import jev_request as request

    image = io.BytesIO()
    Image.new('RGB', (280, 280)).save(image, 'PNG')
    payload = {'state': {'chart': 'asset'}, 'assets': {'asset': {}}, 'questions': {}}
    monkeypatch.setattr(request, 'CONTEXT_QUESTION_BYTES', 2)
    with pytest.raises(request.JevRequestRejected, match='context_budget_question'):
        request.prepare_request(payload, image.getvalue(), 'asset', optional_state=('chart',))


def test_regular_budget_compacts_ten_summaries_without_removing_current_evidence():
    from PIL import Image
    from jev_context import compact_current_context
    from jev_request import prepare_request

    image = io.BytesIO()
    Image.new('RGB', (280, 280)).save(image, 'PNG')
    summaries = {str(i): {'to': '0912', 'bars': 10, 'last': 100, 'vs_open_pct': 1,
                          'vs_vwap_pct': 2, 'from_high_pct': -1, 'open': 99, 'high': 101,
                          'low': 98, 'vwap': 98.04, 'range_position_pct': 66}
                 for i in range(10)}
    state = {'chart': 'asset', 'intraday_summary': summaries,
             'premarket_context': {'nxt_premarket': {'rows': [{'code': '005930'}]}},
             'market_regime_themes_global': {'global_intraday': {'NQ': {'as_of': '09:00'}}},
             'recent_news_headlines': [{'title': '뉴스', 'published': '09:00'}],
             'investor_daily_net_qty': {'005930': {'foreign': 7}},
             'watchlist_details': {'9': {}}, 'fixed': '가' * 7560}
    payload = {'state': state, 'assets': {'asset': {}}, 'questions': {'candidate': {'criteria': {'WAIT': 'wait'}}}}
    prepared = prepare_request(payload, image.getvalue(), 'asset', compact_state=compact_current_context)
    assert prepared.context['compacted'] is True
    sent = prepared.payload['state']
    for field in ('chart', 'premarket_context', 'market_regime_themes_global', 'recent_news_headlines', 'investor_daily_net_qty'):
        assert sent[field] == state[field]
    assert sent['intraday_summary']['9']['range_position_pct'] == 66
    assert sent['intraday_summary']['9']['bars'] == 10
    assert sent['intraday_summary']['0']['vs_vwap_pct'] == 2
    assert 'high' not in sent['intraday_summary']['0']
    assert summaries['0']['high'] == 101


def test_watchlist_compaction_keeps_news_and_removes_per_source_retrieval_diagnostics():
    from jev_context import compact_current_context

    stock = {'news': [{'title': '시장 관련 공시', 'published': '2026-11-30T10:00:00+09:00'}],
             'disclosures': [{'title': '공시'}], 'investor_daily_net_qty': {'foreign': 100},
             'news_coverage': {'checked_at': '2026-11-30T10:11:00+09:00', 'status': 'recent',
                               'sources': {'source1': 'empty', 'source2': 'recent'}}}
    compact = compact_current_context({'chart': 'chart', 'stocks': {'039490': stock}})['stocks']['039490']
    assert compact['news_coverage'] == {'checked_at': '2026-11-30T10:11:00+09:00', 'status': 'recent'}
    assert {k: compact[k] for k in ('news', 'disclosures', 'investor_daily_net_qty')} == {
        k: stock[k] for k in ('news', 'disclosures', 'investor_daily_net_qty')}
    assert 'sources' in stock['news_coverage']


def test_compaction_keeps_independent_publisher_and_held_position_evidence():
    from jev_context import compact_current_context

    published = '2026-11-30T08:50:00+09:00'
    first = {'title': '실적 발표', 'publisher': '매체 A', 'published': published}
    second = {**first, 'publisher': '매체 B'}
    position = {'symbol': '122630', 'chart_title': 'LEV', 'stop': 99, 'target': 105}
    state = {'position': position,
             'intraday_summary': {'LEV': {'to': '0912', 'last': 100, 'range_position_pct': 25}},
             'premarket_context': {'news': [first, second]},
             'recent_news_headlines': [{**first, 'source': '매체 A'}]}
    compacted = compact_current_context(state)
    assert compacted['premarket_context']['news'] == [second]
    assert compacted['position'] == position
    assert compacted['intraday_summary']['LEV']['range_position_pct'] == 25


@pytest.mark.parametrize('compact,write_failure', [(True, False), (False, False), (True, True)])
def test_regular_summary_archive_keeps_local_values_out_of_request(tmp_path, monkeypatch, compact, write_failure):
    import etf_news
    import jev_activity
    import jev_context
    import research_store

    monkeypatch.setattr(research_store, 'ROOT', tmp_path)
    monkeypatch.setattr(jev_activity, 'regular_request', nullcontext)
    monkeypatch.setattr(model.old, 'dotenv_values', lambda *a, **kw: {'JEV_API_KEY': 'test'})
    monkeypatch.setattr(model, '_etf7_inputs', lambda *a, **kw: None)
    monkeypatch.setattr(etf_news, 'supplement_jev_topics', lambda *a: ([], None))
    summary = {'to': '0925', 'from': '0901', 'bars': 25, 'last': 66900,
               'high': 69300, 'low': 60400, 'vwap': 66813.14, 'vs_vwap_pct': 0.13,
               'range_position_pct': 73, 'session_source': 'nh_quote'}
    bars = research_bars()
    symbol = next(iter(bars))
    monkeypatch.setattr(jev_context, 'context', lambda bars: (bars, {'intraday_summary': {symbol: summary}}))
    if write_failure:
        monkeypatch.setattr(research_store, '_connect',
                            lambda path: (_ for _ in ()).throw(sqlite3.OperationalError('disk full')))
    sent = []

    def respond(req, **kwargs):
        sent.append(req.data)
        return io.StringIO(json.dumps({'model': model.JEV_MODEL, 'answers': {'candidate': {
            'type': 'choice', 'choice': 'WAIT', 'confidence': 0.5}}}))

    monkeypatch.setattr(model.urllib.request, 'urlopen', respond)
    extra_state = {'watchlist_details': {symbol: {}}, 'market_playbook': '가' * 8500} if compact else {}
    result = model._jev7_question(bars, [], 'candidate', {'WAIT': 'wait'}, extra_state=extra_state)
    assert result['candidate']['choice'] == 'WAIT'
    assert len(sent) == 1
    assert b'local_intraday_summary' not in sent[0]
    transmitted = json.loads(sent[0])['state']
    assert ('high' not in transmitted['intraday_summary'][symbol]) == compact
    if write_failure:
        assert result['input_digest'] is None
        return
    with sqlite3.connect(tmp_path / 'market-research.sqlite3') as db:
        inputs, response = db.execute('SELECT inputs, response FROM model_inputs WHERE digest=?',
                                      (result['input_digest'],)).fetchone()
    assert json.loads(inputs)['state'] == transmitted
    recorded = json.loads(response)
    assert recorded['request_metrics']['request_bytes'] == len(sent[0])
    if compact:
        assert recorded['local_intraday_summary'][symbol] == summary
    else:
        assert 'local_intraday_summary' not in recorded
