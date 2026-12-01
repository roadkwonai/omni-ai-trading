from datetime import datetime, timedelta

from momentum_observation import candidates_for_observation


def test_only_isolated_fresh_momentum_uses_an_existing_slot():
    now = datetime.fromisoformat('2026-12-01T09:10:00+09:00')
    selected = {'005930': {'name': '삼성전자'}, '010140': {'name': '삼성중공업'}}
    snapshot = {'time': now.isoformat(), 'momentum_candidates': {'062040': {'observed_at': now.isoformat()}},
                'rows': {'062040': {'name': '산일전기'}}}
    assert candidates_for_observation(selected, snapshot, now, enabled=False) == selected
    got = candidates_for_observation(selected, snapshot, now, enabled=True)
    assert list(got) == ['005930', '062040']
    assert got['062040']['name'] == '산일전기'
    assert len(got) == len(selected)
    assert candidates_for_observation({}, snapshot, now, enabled=True) == {}
    stale = {**snapshot, 'time': (now - timedelta(minutes=13)).isoformat()}
    assert candidates_for_observation(selected, stale, now, enabled=True) == selected
    wrong_day = {**snapshot, 'momentum_candidates': {'062040': {'observed_at': '2026-11-30T09:10:00+09:00'}}}
    assert candidates_for_observation(selected, wrong_day, now, enabled=True) == selected


def test_malformed_first_momentum_record_does_not_hide_a_valid_second_record():
    now = datetime.fromisoformat('2026-12-01T09:10:00+09:00')
    selected = {'005930': {}, '010140': {}}
    snapshot = {'time': now.isoformat(), 'momentum_candidates': {'272210': {}, '062040': {'observed_at': now.isoformat()}},
                'rows': {'272210': {'name': '한화시스템'}, '062040': {'name': '산일전기'}}}
    assert list(candidates_for_observation(selected, snapshot, now, enabled=True)) == ['005930', '062040']


def test_ranking_rows_and_momentum_share_one_decode_per_revision(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from nh_paper_isolated import latest_mover_rows, load_market

    now = datetime.fromisoformat('2026-12-01T09:10:00+09:00')
    path = tmp_path / 'movers.json'
    original = Path.read_text
    calls = []

    def load(shared_path, *args, **kwargs):
        if shared_path == path:
            calls.append(shared_path)
        return original(shared_path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', load)
    for value in (10, 20):
        pending = tmp_path / 'pending.json'
        pending.write_text(json.dumps({'time': now.isoformat(), 'rows': {'062040': {'price': value}}}))
        pending.replace(path)
        assert latest_mover_rows(tmp_path, now)['062040']['price'] == value
        assert load_market(path)['rows']['062040']['price'] == value
        assert latest_mover_rows(tmp_path, now)['062040']['price'] == value
    assert calls == [path, path]
