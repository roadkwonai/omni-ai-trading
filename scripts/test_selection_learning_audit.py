import json
import sqlite3

from selection_learning_audit import audit_day


def make_db(path):
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE model_inputs (digest TEXT PRIMARY KEY, time TEXT NOT NULL, engine TEXT NOT NULL, '
               'question TEXT NOT NULL, inputs TEXT NOT NULL, response TEXT NOT NULL)')
    db.execute('CREATE INDEX model_inputs_time ON model_inputs(time)')
    return db


def add(db, key, time, question, state, summary, engine='jev'):
    inputs = {'state': state}
    metrics = {} if summary is None else {'learning_summary': summary}
    response = {'request_metrics': {'context_preflight': metrics}}
    db.execute('INSERT INTO model_inputs VALUES (?,?,?,?,?,?)',
               (key, time, engine, question, json.dumps(inputs), json.dumps(response)))
    db.commit()


def test_groups_recorded_inputs_without_guessing_missing_or_contradictory_fields(tmp_path):
    path = tmp_path / 'research.sqlite3'
    with make_db(path) as db:
        stamp = '2026-11-30T10:00:00+09:00'
        add(db, 'included', stamp, 'candidate', {'selection_learning': {'version': 1}}, 'included')
        add(db, 'dropped', stamp, 'candidate', {}, 'dropped')
        add(db, 'unavailable', stamp, 'candidate', {}, 'unavailable')
        add(db, 'old', stamp, 'candidate', {}, None)
        add(db, 'inconsistent', stamp, 'candidate', {}, 'included')
        add(db, 'watchlist', stamp, 'watchlist', {'selection_learning': {}}, 'included')
        add(db, 'other day', '2026-12-01T00:00:00+09:00', 'candidate', {}, 'dropped')
        add(db, 'other engine', stamp, 'candidate', {}, 'dropped', engine='vibe')
    result = audit_day('2026-11-30', path)
    assert result == {'status': 'ready', 'requests': [
        {'question': 'candidate', 'total': 5, 'included': 1, 'dropped': 1, 'unavailable': 1, 'legacy': 2},
        {'question': 'watchlist', 'total': 1, 'included': 1, 'dropped': 0, 'unavailable': 0, 'legacy': 0},
    ]}


def test_missing_or_empty_database_and_bad_date_are_distinct(tmp_path):
    path = tmp_path / 'missing.sqlite3'
    assert audit_day('2026-11-30', path) == {'status': 'unavailable', 'requests': []}
    with make_db(path):
        pass
    assert audit_day('2026-11-30', path) == {'status': 'ready', 'requests': []}
    assert audit_day('not-a-date', path) == {'status': 'unavailable', 'requests': []}


def test_wal_writes_invalidate_cache_and_return_values_are_independent(tmp_path):
    path = tmp_path / 'research.sqlite3'
    db = make_db(path)
    db.execute('PRAGMA journal_mode=WAL')
    add(db, 'one', '2026-11-30T10:00:00+09:00', 'candidate', {}, 'unavailable')
    first = audit_day('2026-11-30', path)
    first['requests'][0]['total'] = 99
    add(db, 'two', '2026-11-30T10:01:00+09:00', 'candidate', {}, 'dropped')
    result = audit_day('2026-11-30', path)
    assert result['requests'][0]['total'] == 2
    assert result['requests'][0]['unavailable'] == 1
    assert result['requests'][0]['dropped'] == 1
    db.close()
