from datetime import datetime
import json
from zoneinfo import ZoneInfo

from new_listings import prepare_preopen, preopen_rows
from opening_observation import fresh_bar, observe_ipo
from trading_ledger import sanitize

KST = ZoneInfo('Asia/Seoul')


def test_opening_ipo_observation_uses_verified_date_and_price_once_per_minute(tmp_path):
    before = datetime(2026, 11, 27, 8, 55, tzinfo=KST)
    prepare_preopen(tmp_path, before,
                    get_listings=lambda *_: {'ok': True, 'rows': [{'code': '0061P0', 'name': '에이치스틸', 'listed': '20261127'}]},
                    get_offers=lambda _: {('에이치스틸', '20261127'): 9000})
    assert preopen_rows(tmp_path, before)[0]['offer_price'] == 9000
    at = before.replace(hour=9, minute=2)
    bar = {'bsop_time': '090000', 'stck_oprc': 9100, 'stck_hgpr': 9400,
           'stck_lwpr': 9000, 'stck_prpr': 9200, 'vol': 100}
    reads, records = [], []
    def read(code):
        reads.append(code)
        return [bar]
    def record(_, event, **fields):
        records.append(sanitize({'event': event, 'time': at.isoformat(), **fields}))
    for _ in range(2):
        observe_ipo(tmp_path, at, 542, read_bars=read, record=record)
    assert reads == ['0061P0']
    assert records[0]['offer_price'] == 9000 and records[0]['market_bars']['0061P0']


def test_strength_fresh_bar_is_not_rechecked_until_it_changes(tmp_path):
    at = datetime(2026, 11, 27, 9, 2, tzinfo=KST)
    assert fresh_bar(tmp_path, 'strength', '005930', [{'bsop_time': '090200'}], at) is None
    assert fresh_bar(tmp_path, 'strength', '005930', [{'bsop_time': '090000', 'market': 'NXT'}], at) is None
    assert fresh_bar(tmp_path, 'strength', '005930', [{'bsop_time': '090000'}], at)
    assert fresh_bar(tmp_path, 'strength', '005930', [{'bsop_time': '090000'}], at) is None
    assert fresh_bar(tmp_path, 'strength', '005930', [{'bsop_time': '090100'}], at)


def test_malformed_cached_listings_do_not_interrupt_an_entry_cycle(tmp_path):
    at = datetime(2026, 11, 27, 9, 2, tzinfo=KST)
    (tmp_path / 'ipo-preopen.json').write_text(json.dumps({
        'day': '20261127', 'rows': [None, {'code': '0061P0'}, {'code': '../../', 'listed': '20261127'}],
    }))
    reads = []
    observe_ipo(tmp_path, at, 542, read_bars=reads.append, record=lambda *_: None)
    assert reads == []


def test_bad_cache_timestamp_does_not_prevent_preopen_recovery(tmp_path):
    at = datetime(2026, 11, 27, 8, 50, tzinfo=KST)
    (tmp_path / 'ipo-preopen.json').write_text('{"day":"20261127","checked":"bad","ok":false}')
    result = prepare_preopen(tmp_path, at, get_listings=lambda *_: {'ok': True, 'rows': []})
    assert result['ok'] and result['rows'] == []
