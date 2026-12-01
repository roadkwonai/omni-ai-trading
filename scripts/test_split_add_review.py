import json
import sqlite3

import pytest

from split_add_review import review


@pytest.mark.parametrize('middle_side,final_qty', [('BUY', 13), ('SELL', 7)])
def test_observation_continues_until_full_exit(tmp_path, middle_side, final_qty):
    def stamp(time):
        return f'2026-12-01T{time}+09:00'

    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.execute('CREATE TABLE fills(symbol, side, quantity, price, time)')
        db.executemany('INSERT INTO fills VALUES (?, ?, ?, ?, ?)', [
            ('417200', 'BUY', 10, 10000, stamp('09:00:00')),
            ('417200', middle_side, 3, 9960, stamp('09:06:00')),
            ('417200', 'SELL', final_qty, 9900, stamp('09:45:00')),
        ])
    events = [
        {'time': stamp(time), 'symbol': '417200', 'event': 'holding_quote', 'bid': price - 10, 'ask': price}
        for time, price in [('09:08:00', 9920), ('09:38:00', 9960)]
    ]
    (tmp_path / 'events.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf-8')
    result = review(tmp_path, '2026-12-01', '2026-12-01')

    assert result['positions_with_quotes'] == 1
    assert result['thresholds']['0.7']['hits'] == 1
    assert result['thresholds']['0.7']['observed_30m'] == 1
