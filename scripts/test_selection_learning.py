from datetime import datetime, timedelta
import json
import sqlite3
from zoneinfo import ZoneInfo

from selection_learning import brief

KST = ZoneInfo('Asia/Seoul')
NOW = datetime(2026, 11, 30, 12, tzinfo=KST)


def write_day(db, day, trips, updated=None):
    data = {'books': {'paper': {'round_trips': trips}}}
    db.execute('INSERT OR REPLACE INTO days VALUES (?, ?, ?)',
               (day, json.dumps(data), updated or f'{day}T16:50:00+09:00'))
    db.commit()


def trip(route, pnl, pct, **extra):
    return {'entry_route': route, 'close': '10:00:00', 'pnl': pnl, 'return_pct': pct, **extra}


def test_prior_closed_round_trips_aggregate_known_values_only(tmp_path):
    path = tmp_path / 'journal.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE days (day TEXT PRIMARY KEY, data TEXT, updated TEXT)')
        write_day(db, '2026-11-26', [trip('관심종목 강도', 100, 1.0), trip('Jev 후보', -3, None)])
        write_day(db, '2026-11-27', [trip('관심종목 강도', -50, -0.5), trip('관심종목 강도', None, 9),
                                    trip('관심종목 강도', 99, 99, close=None)])
        write_day(db, '2026-11-30', [trip('관심종목 강도', 999, 99)])
    result = brief(now=NOW, db=path)
    assert result['through'] == '2026-11-27'
    strength = result['routes']['watchlist_strength']
    assert strength == {'n': 2, 'wins': 1, 'gross_pnl_krw': 50, 'ret_n': 2, 'avg_return_pct': .25}
    assert result['routes']['jev']['n'] == 1
    assert result['routes']['jev']['ret_n'] == 0
    assert 'avg_return_pct' not in result['routes']['jev']
    assert len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode()) <= 512


def test_revisions_and_as_of_prevent_future_publication_and_cache_leaks(tmp_path):
    path = tmp_path / 'journal.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('CREATE TABLE days (day TEXT PRIMARY KEY, data TEXT, updated TEXT)')
        write_day(db, '2026-11-27', [trip('Jev 후보', 100, 1)], updated='2026-11-30T13:00:00+09:00')
        assert brief(now=NOW, db=path) == {}
        assert brief(now=NOW.replace(hour=14), db=path)['routes']['jev']['n'] == 1
        write_day(db, '2026-11-27', [trip('Jev 후보', -100, -1)], updated='2026-11-30T11:30:00+09:00')
        assert brief(now=NOW, db=path)['routes']['jev']['gross_pnl_krw'] == -100
        write_day(db, '2026-11-27', [trip('Jev 후보', 1, 1)], updated='2026-11-30T12:00:30+09:00')
        assert brief(now=NOW.replace(second=59), db=path)['routes']['jev']['n'] == 1
        assert brief(now=NOW.replace(second=10), db=path) == {}
    assert brief(now=NOW, db=tmp_path / 'missing.sqlite3') == {}


def test_caps_history_and_payload_without_unrecognized_route_labels(tmp_path):
    path = tmp_path / 'journal.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE days (day TEXT PRIMARY KEY, data TEXT, updated TEXT)')
        for day in range(1, 17):
            write_day(db, f'2026-11-{day:02}', [trip('관심종목 강도', 1, 1), trip('unknown' * 100, 1, 1)])
        write_day(db, '2026-11-17', [trip('new_listing', 1, 1), trip('낙폭과대 선별 v2', 1, 1)])
    result = brief(now=NOW, db=path)
    assert result['routes']['watchlist_strength']['n'] == 9
    assert set(result['routes']) == {'watchlist_strength', 'new_listing', 'oversold_v2'}
    assert len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode()) <= 512


def test_unknown_route_shape_and_unverified_publication_time_are_not_evidence(tmp_path):
    path = tmp_path / 'journal.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE days (day TEXT PRIMARY KEY, data TEXT, updated TEXT)')
        write_day(db, '2026-11-26', [trip([], 1, 1), trip('Jev 후보', 2, 2), trip('Jev 후보', 10**350, 1)])
        write_day(db, '2026-11-27', [trip('Jev 후보', 99, 99)], updated='2026-11-27T16:50:00')
    result = brief(now=NOW, db=path)
    assert result['through'] == '2026-11-26'
    assert result['routes']['jev']['gross_pnl_krw'] == 2


def test_reuses_journal_snapshot_until_the_next_publication(tmp_path, monkeypatch):
    import selection_learning

    path = tmp_path / 'journal.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE days (day TEXT PRIMARY KEY, data TEXT, updated TEXT)')
        write_day(db, '2026-11-26', [trip('Jev 후보', 2, 2)])
        write_day(db, '2026-11-27', [trip('Jev 후보', 9, 9)], updated='2026-11-30T13:00:00+09:00')
    connect = selection_learning.ro_connect
    opens = []

    def real_connection(path, **kwargs):
        opens.append(path)
        return connect(path, **kwargs)

    monkeypatch.setattr(selection_learning, 'ro_connect', real_connection)
    first = brief(NOW, path)
    assert brief(NOW + timedelta(minutes=10), path) == first
    assert brief(NOW + timedelta(minutes=50), path) == first
    assert len(opens) == 1
    assert brief(NOW + timedelta(hours=1), path)['through'] == '2026-11-27'
    assert len(opens) == 2


def test_observed_exit_and_excursion_counts_keep_missing_data_out_of_denominators(tmp_path):
    path = tmp_path / 'journal.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE days (day TEXT PRIMARY KEY, data TEXT, updated TEXT)')
        write_day(db, '2026-11-27', [trip('관심종목 강도', -100, -1, exit='손절', mfe_pct=2, mae_pct=-3),
                                    trip('관심종목 강도', 200, 2, exit='추적 손절', mfe_pct=4),
                                    trip('관심종목 강도', 300, 3)])
    result = brief(NOW, path)['routes']['watchlist_strength']
    assert result['risk'] == {'exit_n': 2, 'stop_loss_n': 1, 'mfe_n': 2, 'mean_mfe_pct': 3.0,
                              'mae_n': 1, 'mean_mae_pct': -3.0}
