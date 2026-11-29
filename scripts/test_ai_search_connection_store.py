from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

import ai_search_connection_store as store


def test_latest_state_survives_new_connections_and_is_private(tmp_path):
    path = tmp_path / 'nhplug' / 'connection.sqlite3'
    assert store.load(path) == {}
    store.save(path, 'claude', 'connected', 1700000000)
    store.save(path, 'codex', 'required', 1700000001)
    store.save(path, 'claude', 'unavailable', 1700000002)
    store.save(path, 'claude', 'connected', 1699999999)
    assert store.load(path) == {'claude': ('unavailable', 1700000002), 'codex': ('required', 1700000001)}
    assert path.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(path) as db:
        columns = [column[1] for column in db.execute('PRAGMA table_info(connections)')]
        assert columns == ['provider', 'state', 'checked_at']


@pytest.mark.parametrize('provider,state,stamp', [
    ('unknown', 'connected', 1),
    ('claude', 'secret@example.com', 1),
    ('codex', 'connected', float('nan')),
    ('codex', 'connected', float('inf')),
    ('codex', 'connected', -1),
    ('codex', 'connected', True),
])
def test_rejects_invalid_or_sensitive_values_before_creating_db(tmp_path, provider, state, stamp):
    path = tmp_path / 'connection.sqlite3'
    with pytest.raises(ValueError):
        store.save(path, provider, state, stamp)
    assert not path.exists()


def test_parallel_observations_keep_the_latest_timestamp(tmp_path):
    path = tmp_path / 'connection.sqlite3'
    store.save(path, 'antigravity', 'required', 1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda stamp: store.save(path, 'antigravity', 'connected', stamp), range(2, 22)))
    assert store.load(path) == {'antigravity': ('connected', 21)}


def test_proofs_are_scoped_by_provider_and_model_and_preserve_latest(tmp_path):
    path = tmp_path / 'nhplug' / 'connection.sqlite3'
    proof = store.Proof('a' * 64, 1700000000, 43200, True, 'verified')
    assert store.load_proofs(path) == {}
    store.save(path, 'codex', 'connected', 1700000000)
    assert store.load_proofs(path) == {}
    store.save_proof(path, 'codex', '', proof)
    store.save_proof(path, 'codex', 'gpt-model', store.Proof('b' * 64, 1700000001, 300, False, 'no_sources'))
    store.save_proof(path, 'claude', '', store.Proof('c' * 64, 1700000002, 300, False, 'no_search'))
    store.save_proof(path, 'codex', '', store.Proof('d' * 64, 1699999999, 300, False, 'failed'))
    loaded = store.load_proofs(path)
    assert loaded['codex', '', ''] == proof
    assert loaded['codex', 'gpt-model', ''].reason == 'no_sources'
    assert loaded['claude', '', ''].reason == 'no_search'
    assert store.load(path) == {'codex': ('connected', 1700000000)}
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('provider,model,proof', [
    ('unknown', '', store.Proof('a' * 64, 1, 300, True, 'verified')),
    ('codex', 'bad model', store.Proof('a' * 64, 1, 300, True, 'verified')),
    ('codex', '', store.Proof('person@example.com', 1, 300, True, 'verified')),
    ('codex', '', store.Proof('a' * 64, float('nan'), 300, True, 'verified')),
    ('codex', '', store.Proof('a' * 64, 1, 86401, True, 'verified')),
    ('codex', '', store.Proof('a' * 64, 1, 300, True, 'secret text')),
    ('codex', '', store.Proof('a' * 64, 1, 300, True, 'failed')),
    ('codex', '', store.Proof('a' * 64, 1, 300, False, 'verified')),
])
def test_rejects_bad_or_sensitive_proof_before_creating_db(tmp_path, provider, model, proof):
    path = tmp_path / 'connection.sqlite3'
    with pytest.raises(ValueError):
        store.save_proof(path, provider, model, proof)
    assert not path.exists()


def test_proof_only_db_remains_compatible_with_connection_observations(tmp_path):
    path = tmp_path / 'connection.sqlite3'
    store.save_proof(path, 'codex', '', store.Proof('a' * 64, 1, 300, True, 'verified'))
    assert store.load(path) == {}
    store.save(path, 'codex', 'connected', 2)
    assert store.load(path) == {'codex': ('connected', 2)}
    assert len(store.load_proofs(path)) == 1


def test_snapshot_handles_missing_legacy_tables_and_reads_both_in_one_connection(tmp_path, monkeypatch):
    path = tmp_path / 'connection.sqlite3'
    assert store.load_snapshot(path) == ({}, {})
    store.save(path, 'codex', 'connected', 12)
    assert store.load_snapshot(path) == ({'codex': ('connected', 12)}, {})
    proof = store.Proof('a' * 64, 13, 300, True, 'verified')
    store.save_proof(path, 'codex', '', proof)
    original = store.ro_connect
    calls = []

    def counted(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(store, 'ro_connect', counted)
    assert store.load_snapshot(path) == ({'codex': ('connected', 12)}, {('codex', '', ''): proof})
    assert calls == [path]
    with sqlite3.connect(path) as db:
        db.execute('DROP TABLE connections')
    assert store.load_snapshot(path) == ({}, {('codex', '', ''): proof})


def test_bounded_proofs_keep_most_recent_models(tmp_path):
    path = tmp_path / 'connection.sqlite3'
    for index in range(70):
        store.save_proof(path, 'codex', f'model-{index}', store.Proof('a' * 64, index, 300, True, 'verified'))
    proofs = store.load_proofs(path)
    assert len(proofs) == store.MAX_PROOFS
    assert ('codex', 'model-0', '') not in proofs
    assert ('codex', 'model-69', '') in proofs


def test_concurrent_proofs_keep_latest_timestamp(tmp_path):
    path = tmp_path / 'connection.sqlite3'
    store.save_proof(path, 'codex', '', store.Proof('a' * 64, 1, 300, False, 'failed'))
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda n: store.save_proof(path, 'codex', '', store.Proof('b' * 64, n, 300, False, 'no_sources')),
                      range(2, 22)))
    assert store.load_proofs(path)['codex', '', ''].checked_at == 21


def test_invalid_persisted_proofs_do_not_hide_valid_cached_models(tmp_path):
    path = tmp_path / 'connection.sqlite3'
    valid = store.Proof('a' * 64, 20, 300, True, 'verified')
    store.save_proof(path, 'codex', 'valid', valid)
    store.save_proof(path, 'codex', 'broken', valid)
    store.save_proof(path, 'claude', '', valid)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE search_proofs SET reason = 'unknown' WHERE model = 'broken'")
        db.execute("UPDATE search_proofs SET ready = 2 WHERE provider = 'claude'")
    assert store.load_snapshot(path)[1] == {('codex', 'valid', ''): valid}
    assert store.load_proofs(path) == {('codex', 'valid', ''): valid}


def test_legacy_proofs_are_read_as_default_effort_and_migrated_on_write(tmp_path):
    path = tmp_path / 'connection.sqlite3'
    original = store.Proof('a' * 64, 10, 300, True, 'verified')
    changed = store.Proof('b' * 64, 20, 300, True, 'verified')
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE search_proofs (provider TEXT NOT NULL, model TEXT NOT NULL, binding TEXT NOT NULL, '
                   'checked_at REAL NOT NULL, ttl INTEGER NOT NULL, ready INTEGER NOT NULL, reason TEXT NOT NULL, '
                   'PRIMARY KEY (provider, model))')
        db.execute('INSERT INTO search_proofs VALUES (?, ?, ?, ?, ?, ?, ?)',
                   ('codex', 'model', original.binding, original.checked_at, original.ttl, 1, original.reason))
    assert store.load_proofs(path) == {('codex', 'model', ''): original}
    store.save_proof(path, 'codex', 'model', changed, effort='high')
    assert store.load_snapshot(path)[1] == {('codex', 'model', ''): original, ('codex', 'model', 'high'): changed}


def test_efforts_keep_independent_results_and_out_of_order_writes(tmp_path):
    path = tmp_path / 'connection.sqlite3'
    low = store.Proof('a' * 64, 30, 300, True, 'verified')
    high = store.Proof('b' * 64, 40, 300, False, 'no_search')
    older = store.Proof('c' * 64, 20, 300, False, 'failed')
    store.save_proof(path, 'codex', 'model', low, effort='low')
    store.save_proof(path, 'codex', 'model', high, effort='high')
    store.save_proof(path, 'codex', 'model', older, effort='low')
    assert store.load_proofs(path) == {('codex', 'model', 'low'): low, ('codex', 'model', 'high'): high}
    with pytest.raises(ValueError):
        store.save_proof(path, 'codex', 'model', low, effort='invalid')


def test_concurrent_first_writes_preserve_legacy_and_each_effort(tmp_path):
    path = tmp_path / 'connection.sqlite3'
    previous = store.Proof('a' * 64, 10, 300, True, 'verified')
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE search_proofs (provider TEXT NOT NULL, model TEXT NOT NULL, binding TEXT NOT NULL, '
                   'checked_at REAL NOT NULL, ttl INTEGER NOT NULL, ready INTEGER NOT NULL, reason TEXT NOT NULL, '
                   'PRIMARY KEY (provider, model))')
        db.execute('INSERT INTO search_proofs VALUES (?, ?, ?, ?, ?, ?, ?)',
                   ('codex', 'model', previous.binding, previous.checked_at, previous.ttl, 1, previous.reason))

    def save(effort):
        store.save_proof(path, 'codex', 'model', store.Proof('b' * 64, 11, 300, True, 'verified'), effort=effort)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(save, ('low', 'high')))
    proofs = store.load_proofs(path)
    assert set(proofs) == {('codex', 'model', ''), ('codex', 'model', 'low'), ('codex', 'model', 'high')}
    assert proofs['codex', 'model', ''] == previous


def test_snapshot_keeps_valid_connections_and_ignores_malformed_rows(tmp_path):
    path = tmp_path / 'connections.sqlite3'
    store.save(path, 'claude', 'connected', 1000)
    proof = store.Proof('a' * 64, 1000, 300, True, 'verified')
    store.save_proof(path, 'claude', '', proof)
    with sqlite3.connect(path) as db:
        db.execute('INSERT INTO connections VALUES (?, ?, ?)', ('codex', 'connected', 'not-a-time'))
    connections, proofs = store.load_snapshot(path)
    assert connections == {'claude': ('connected', 1000)}
    assert store.load(path) == connections
    assert proofs['claude', '', ''] == proof
