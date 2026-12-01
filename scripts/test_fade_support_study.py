from datetime import datetime, timedelta
import json
import sqlite3


def at(clock):
    return datetime.fromisoformat(f'2026-12-01T{clock}+09:00')


def test_fade_strength_requires_same_session_turnover_sector_and_support():
    from fade_support import evaluate_fade_support

    now = at('11:00:10')
    rows = [{'bsop_time': (now - timedelta(minutes=i + 2)).strftime('%H%M00'),
             'stck_prpr': '125000', 'stck_lwpr': '124800', 'vol': 200 if i < 3 else 100}
            for i in range(6)]
    quote = {'iem_cd': '062040', 'hoga_bsop_hour': '11:00:07', 'bidp': 125400, 'stck_prdy_clpr': 114600}
    view = {'as_of': at('10:56:00').isoformat(), '코스피': {'today_change_pct': 1.64},
            'theme_groups_today_pct': {'전력기기': 4}}
    movers = {'time': at('10:55:00').isoformat(), 'rows': {'062040': {'index': 'KOSPI200'}},
              'theme_picks': [{'code': '062040', 'group': '전력기기'}]}
    record = evaluate_fade_support(now, '062040', rows, quote, view, movers)
    assert record['status'] == 'confirmed'
    assert record['turnover_ratio'] == 2
    assert record['support_price'] == 124800
    assert evaluate_fade_support(now, '062040', rows, quote, view, {**movers, 'theme_picks': []})['status'] == 'unknown'
    assert evaluate_fade_support(now, '062040', rows, {**quote, 'bidp': 124500}, view, movers)['status'] == 'weak'
    assert evaluate_fade_support(now, '062040', [dict(rows[0], bsop_date='20261130'), *rows[1:]], quote, view, movers)['status'] == 'unknown'
    overflow = [dict(row, stck_prpr='1e308', vol='1e308') for row in rows]
    assert evaluate_fade_support(now, '062040', overflow, quote, view, movers)['status'] == 'unknown'


def test_partial_fade_keeps_actual_earlier_trim_and_uses_only_the_same_position():
    from fade_exit_study import replay_partial_fade

    opened = at('10:05:12').isoformat()
    code = '062040'
    position = {'symbol': code, 'position_opened': opened, 'stop_price': 121740,
                'baseline_net_krw': 1651,
                'baseline_fills': [{'side': side, 'quantity': qty, 'price': price, 'time': at(stamp).isoformat()}
                                   for side, qty, price, stamp in [('BUY', 4, 124225, '10:06:00'),
                                   ('SELL', 1, 123200, '10:16:00'), ('SELL', 3, 125500, '11:01:00')]]}
    decision = {'symbol': code, 'cycle_id': 'a', 'position_opened': opened, 'time': at('11:00:07').isoformat(),
                'exit_reason': 'fade_exit', 'hard_exit': False,
                'fade_support': {'status': 'confirmed', 'support_price': 124800,
                                 'quote_at': at('11:00:06').isoformat(), 'bar_at': at('10:58:00').isoformat(),
                                 'market_at': at('10:56:00').isoformat(), 'ranking_at': at('10:55:00').isoformat()}}
    exit_fill = position['baseline_fills'][-1]
    def quote(stamp, bid, **kw):
        return {'symbol': code, 'position_opened': opened, 'time': at(stamp).isoformat(),
                'quote_time': stamp, 'bid': bid, 'bid_qty': 10, 'ask': bid + 100,
                **({'hard_exit': False} | kw)}
    later = [quote('11:02:00', 127400), quote('11:03:00', 126000, hard_exit=True)]
    result = replay_partial_fade(position, decision, exit_fill, later)
    assert result['partial_quantity'] == 1 and result['retained_quantity'] == 2
    assert result['exit_reason'] == 'protective_exit'
    assert result['net_krw'] == 2649
    assert result['post_fade_max_drawdown_krw'] > 0
    assert replay_partial_fade(position, decision, exit_fill, [{**q, 'position_opened': 'another'} for q in later])['net_krw'] is None
    assert replay_partial_fade(position, {**decision, 'hard_exit': True}, exit_fill, later)['status'] == 'ineligible'
    assert replay_partial_fade(position, decision, exit_fill, [quote('11:04:00', 126000, hard_exit=True)])['reason'] == 'post_fade_coverage_gap'
    assert replay_partial_fade(position, decision, exit_fill, [later[0], {**later[1], 'bid_qty': 1}])['reason'] == 'exit_depth_unavailable'
    trailed = replay_partial_fade(position, decision, exit_fill, [later[0], quote('11:03:00', 125400)])
    assert trailed['exit_reason'] == 'support_or_trailing_stop'

    detached = [{k: v for k, v in dict(q, fade_cycle_id='a').items() if k != 'hard_exit'}
                for q in (later[0], quote('11:03:00', 125400))]
    detached_result = replay_partial_fade(position, decision, exit_fill, [], post_fade_quotes=detached)
    assert detached_result['exit_reason'] == 'support_or_trailing_stop'
    assert detached_result['protection_scope'] == 'price_only_after_full_exit'
    assert replay_partial_fade(position, decision, exit_fill, [], post_fade_quotes=[
        {**q, 'fade_cycle_id': 'different_cycle'} for q in detached])['net_krw'] is None
    tightened = replay_partial_fade(position, {**decision, 'stop_price': 125300}, exit_fill,
                                    [quote('11:02:00', 125500), quote('11:03:00', 125200)])
    assert tightened['exit_bid'] == 125200
    malformed = replay_partial_fade(position, {**decision, 'fade_support': ['confirmed']}, exit_fill, later)
    assert malformed['status'] == 'unverified' and malformed['net_krw'] is None
    delayed = quote('11:02:30', 127400, quote_time='11:02:00')
    later_stop = quote('11:04:15', 125400)
    gapped = replay_partial_fade(position, decision, exit_fill, [delayed, later_stop])
    assert gapped['reason'] == 'post_fade_coverage_gap' and gapped['net_krw'] is None


def test_study_can_read_post_exit_quotes_after_actual_position_is_flat(tmp_path):
    from fade_exit_study import study

    code, opened = '062040', at('10:05:00').isoformat()
    entry_cycle, fade_cycle = 'a' * 32, 'b' * 32
    fade_at = at('11:00:07').isoformat()
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript('CREATE TABLE fills (order_id TEXT, symbol TEXT, side TEXT, quantity INT, price REAL, time TEXT);'
                         'CREATE TABLE decision_order_links (order_id TEXT, cycle_id TEXT);')
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?)', [
            ('buy', code, 'BUY', 4, 124225, at('10:06:00').isoformat()),
            ('trim', code, 'SELL', 1, 123200, at('10:16:00').isoformat()),
            ('fade', code, 'SELL', 3, 125500, at('11:01:00').isoformat())])
        db.executemany('INSERT INTO decision_order_links VALUES (?,?)', [('buy', entry_cycle), ('fade', fade_cycle)])
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute('CREATE TABLE events_v2 (time TEXT, event TEXT, data TEXT)')
        shared = {'time': fade_at, 'cycle_id': fade_cycle, 'symbol': code}
        decision = {**shared, 'position_opened': opened, 'exit_reason': 'fade_exit', 'hard_exit': False,
                    'fade_support': {'status': 'confirmed', 'support_price': 124800,
                                     'quote_at': fade_at, 'bar_at': at('10:58:00').isoformat(),
                                     'market_at': at('10:56:00').isoformat(), 'ranking_at': at('10:55:00').isoformat()}}
        db.executemany('INSERT INTO events_v2 VALUES (?,?,?)', [
            (fade_at, 'pullback_split_observation', 'malformed'),
            (fade_at, 'v2_risk_exit', json.dumps({**shared, 'reason': 'fade_exit'})),
            (fade_at, 'v2_risk_exit', json.dumps({**shared, 'reason': 'fade_exit'})),
            (fade_at, 'pullback_split_observation', json.dumps(decision))])
    with (tmp_path / 'events.jsonl').open('w') as out:
        for row in ({'time': opened, 'event': 'exit_plan', 'cycle_id': entry_cycle, 'opened': opened, 'stop_pct': 2},
                    {'time': opened, 'event': 'submitted', 'cycle_id': entry_cycle, 'source': 'watchlist_strength'}):
            out.write(json.dumps(row) + '\n')
    with (tmp_path / 'fade-post-quotes.jsonl').open('w') as out:
        out.write('malformed\n')
        for clock, price in (('11:02:00', 127400), ('11:03:00', 125400)):
            stamp = at(clock).isoformat()
            out.write(json.dumps({'time': stamp, 'quote_time': stamp, 'symbol': code, 'position_opened': opened,
                                  'fade_cycle_id': fade_cycle, 'bid': price, 'ask': price + 100, 'bid_qty': 10}) + '\n')
    report = study(tmp_path, at('09:00:00').date())
    assert report['paired'] == 1 and report['actual_paired_net_krw'] == 1651
    assert report['cases'][0]['partial_fade']['exit_bid'] == 125400
    assert report['orders_placed'] is False
    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        late = at('11:01:01').isoformat()
        db.execute("UPDATE events_v2 SET time=?,data=json_set(data,'$.time',?) WHERE event='v2_risk_exit'", (late, late))
    delayed_risk = study(tmp_path, at('09:00:00').date())
    assert delayed_risk['paired'] == 0
    assert delayed_risk['cases'][0]['partial_fade']['reason'] == 'fade_fill_unconfirmed'
