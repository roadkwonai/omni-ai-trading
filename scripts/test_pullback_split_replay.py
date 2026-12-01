from pullback_split_replay import compare


def at(minute):
    return f'2026-12-01T09:{minute}:00+09:00'


def sample():
    return {
        'symbol': '417200', 'entry_at': at('05'), 'entry_price': 10_000, 'entry_qty': 100,
        'baseline_net_krw': 9500, 'stop_price': 9700, 'closed_at': at('20'),
        'observations': [
            {'time': at('11'), 'quote_time': at('11'), 'bid': 9950, 'ask': 9960, 'ask_qty': 20,
             'holding_ok': True, 'market_ok': True, 'add_window_open': True, 'exit_required': False, 'stop_price': 9700,
             'bars': [
                 {'time': at('09'), 'open': 9920, 'high': 9930, 'low': 9870, 'close': 9910},
                 {'time': at('10'), 'open': 9910, 'high': 9960, 'low': 9900, 'close': 9960},
             ]},
            {'time': at('20'), 'quote_time': at('20'), 'bid': 10100, 'ask': 10110, 'ask_qty': 30,
             'holding_ok': False, 'market_ok': True, 'exit_required': True, 'stop_price': 9700},
        ],
    }


def run(position):
    return compare('2026-12-01', [position], total_krw=1_000_000, order_cap_krw=1_000_000,
                   risk_cap_krw=50_000, slippage_pct=0)


def test_split_recovery_cannot_use_an_ask_from_before_the_bar_completed():
    position = sample()
    position['observations'][0]['quote_time'] = '09:10:50'
    assert run(position)['variants']['six']['adds'] == 0
    position['observations'][0]['quote_time'] = '09:11:00'
    assert run(position)['variants']['six']['adds'] == 1


def test_optional_trailing_exit_never_delays_existing_exit_and_requires_verified_profit_partial():
    from pullback_split_replay import simulate, trade_value

    p = sample()
    p['observations'] = [
        {'time': at('10'), 'quote_time': at('10'), 'bid': 10200, 'ask': 10210,
         'exit_required': True, 'exit_fraction_pct': 50, 'exit_qty': 50, 'exit_base_qty': 100},
        {'time': at('11'), 'quote_time': at('11'), 'bid': 10500, 'ask': 10510},
        {'time': at('12'), 'quote_time': at('12'), 'bid': 10300, 'ask': 10310},
        {'time': at('20'), 'quote_time': at('20'), 'bid': 10100, 'ask': 10110, 'exit_required': True},
    ]
    row = simulate(p, (35,), 1_000_000, 1_000_000, 50_000, 0, .7, 5, trailing_pct=1.5)
    assert row['status'] == 'closed'
    assert row['net_krw'] == round(trade_value('417200', 'SELL', 18, 10200)
                                   + trade_value('417200', 'SELL', 17, 10300)
                                   - trade_value('417200', 'BUY', 35, 10000))
    p['observations'][1]['exit_required'] = True
    row = simulate(p, (35,), 1_000_000, 1_000_000, 50_000, 0, .7, 5, trailing_pct=1.5)
    assert row['net_krw'] == round(trade_value('417200', 'SELL', 18, 10200)
                                   + trade_value('417200', 'SELL', 17, 10500)
                                   - trade_value('417200', 'BUY', 35, 10000))
    p['observations'][1].pop('exit_required')
    del p['observations'][0]['exit_qty']
    del p['observations'][0]['exit_base_qty']
    p['observations'][0]['exit_fraction_pct'] = 50
    row = simulate(p, (35,), 1_000_000, 1_000_000, 50_000, 0, .7, 5, trailing_pct=1.5)
    assert row['net_krw'] == round(trade_value('417200', 'SELL', 18, 10200)
                                   + trade_value('417200', 'SELL', 17, 10100)
                                   - trade_value('417200', 'BUY', 35, 10000))


def test_trailing_compare_is_opt_in_and_incomplete_positions_stay_unverified():
    p = sample()
    p['observations'] = p['observations'][:1]
    args = {'total_krw': 1_000_000, 'order_cap_krw': 1_000_000, 'risk_cap_krw': 50_000}
    assert 'six_trailing' not in compare('2026-12-01', [p], **args)['variants']
    result = compare('2026-12-01', [p], trend_runner=True, **args)
    assert result['variants']['six_trailing']['net_krw'] is None
    assert result['variants']['six_trailing']['unverified'] == 1


def test_second_partial_exit_does_not_lower_the_trailing_peak():
    from pullback_split_replay import simulate

    p = sample()
    p['observations'] = [
        {'time': at('10'), 'quote_time': at('10'), 'bid': 10200, 'ask': 10210,
         'exit_required': True, 'exit_qty': 25, 'exit_base_qty': 100},
        {'time': at('11'), 'quote_time': at('11'), 'bid': 10500, 'ask': 10510},
        {'time': at('12'), 'quote_time': at('12'), 'bid': 10450, 'ask': 10460,
         'exit_required': True, 'exit_qty': 25, 'exit_base_qty': 75},
        {'time': at('13'), 'quote_time': at('13'), 'bid': 10300, 'ask': 10310},
    ]
    row = simulate(p, (35,), 1_000_000, 1_000_000, 50_000, 0, .7, 5, trailing_pct=1.5)
    assert row['status'] == 'closed'


def test_nonprofit_partial_cannot_enable_trailing_and_missing_remaining_quote_is_unknown():
    from pullback_split_replay import simulate

    p = sample()
    p['observations'] = [
        {'time': at('10'), 'quote_time': at('10'), 'bid': 10010, 'ask': 10020,
         'exit_required': True, 'exit_fraction_pct': 50, 'exit_qty': 50, 'exit_base_qty': 100},
        {'time': at('11'), 'quote_time': at('11'), 'bid': 10500, 'ask': 10510},
        {'time': at('12'), 'quote_time': at('12'), 'bid': 10300, 'ask': 10310},
    ]
    row = simulate(p, (35,), 1_000_000, 1_000_000, 50_000, 0, .7, 5, trailing_pct=1.5)
    assert row['status'] == 'unverified'
    assert row['net_krw'] is None


def test_support_add_is_opt_in_uses_distinct_fresh_bars_and_does_not_change_original():
    from pullback_split_replay import simulate

    p = sample()
    first = p['observations'][0]
    first['bars'] = [
        {'time': at('09'), 'open': 9980, 'high': 10000, 'low': 9960, 'close': 9980},
        {'time': at('10'), 'open': 9990, 'high': 10030, 'low': 9970, 'close': 10020},
    ]
    first.update(bid=10010, ask=10020)
    p['observations'].insert(1, {**first, 'time': at('12'), 'quote_time': at('12')})
    args = (p, (35, 13, 13), 1_000_000, 1_000_000, 50_000, 0, 0.7, 0)
    assert simulate(*args)['stages_filled'] == 1
    assert simulate(*args, support_add=True)['stages_filled'] == 2
    first['ask_qty'] = None
    p['observations'][1]['ask_qty'] = None
    assert simulate(*args, support_add=True)['stages_filled'] == 1


def test_consolidation_breakout_requires_four_distinct_completed_bars_after_fill():
    from pullback_split_replay import support_signal

    bars = [
        {'time': at('06'), 'open': 10000, 'high': 10020, 'low': 9980, 'close': 10000, 'volume': 90},
        {'time': at('07'), 'open': 10000, 'high': 10010, 'low': 9990, 'close': 10000, 'volume': 90},
        {'time': at('08'), 'open': 10000, 'high': 10020, 'low': 9990, 'close': 10010, 'volume': 100},
        {'time': at('09'), 'open': 10010, 'high': 10060, 'low': 9985, 'close': 10050, 'volume': 101},
    ]
    assert support_signal(bars, at('05'), 10000, at('10'), 10050) == at('09')
    bars[-1]['volume'] = 99
    assert support_signal(bars, at('05'), 10000, at('10'), 10050) is None
    bars[-1]['volume'] = 101
    bars[2]['time'] = at('07')
    assert support_signal(bars, at('05'), 10000, at('10'), 10050) is None


def test_support_rejects_future_stale_and_other_session_bars():
    from pullback_split_replay import support_signal

    bars = [
        {'time': at('09'), 'open': 9980, 'high': 10000, 'low': 9960, 'close': 9980},
        {'time': at('10'), 'open': 9990, 'high': 10030, 'low': 9970, 'close': 10020},
    ]
    assert support_signal(bars, at('05'), 10000, at('11'), 10020) == at('10')
    prior = {'time': at('04'), 'open': 9980, 'high': 10000, 'low': 9960, 'close': 9980}
    assert support_signal([prior, *bars], at('05'), 10000, at('11'), 10020) == at('10')
    assert support_signal(bars, at('05'), 10000, at('10'), 10020) is None
    assert support_signal(bars, at('05'), 10000, at('13'), 10020) is None
    bars[0]['time'] = '2026-11-30T09:09:00+09:00'
    assert support_signal(bars, at('05'), 10000, at('11'), 10020) is None


def test_optional_support_and_trailing_compare_share_baseline_and_leave_unknown_positions_out():
    position = sample()
    args = {'total_krw': 1_000_000, 'order_cap_krw': 1_000_000, 'risk_cap_krw': 50_000, 'slippage_pct': 0}
    report = compare('2026-12-01', [position], support_add=True, trend_runner=True, **args)
    for name in ('six_support', 'six_trailing', 'six_support_trailing'):
        variant = report['variants'][name]
        assert variant['entries'] == 1
        assert variant['paired_reference_net_krw'] == report['variants']['six']['net_krw']
    position['observations'].pop()
    report = compare('2026-12-01', [position], support_add=True, trend_runner=True, **args)
    assert all(report['variants'][name]['net_krw'] is None
               for name in ('six_support', 'six_trailing', 'six_support_trailing'))


def test_peak_capture_needs_a_fully_observed_closed_path():
    from pullback_split_replay import simulate

    p = sample()
    p['closed_at'] = at('08')
    p['observations'] = [
        {'time': at('06'), 'quote_time': at('06'), 'bid': 10100, 'ask': 10110},
        {'time': at('07'), 'quote_time': at('07'), 'bid': 10300, 'ask': 10310},
        {'time': at('08'), 'quote_time': at('08'), 'bid': 10200, 'ask': 10210, 'exit_required': True},
    ]
    args = (p, (35,), 1_000_000, 1_000_000, 50_000, 0, .7, 5)
    row = simulate(*args)
    assert row['peak_net_krw'] > row['net_krw'] > 0
    assert 0 < row['captured_peak_pct'] < 100
    p['observations'].pop(0)
    p['entry_at'] = '2026-12-01T09:04:30+09:00'
    row = simulate(*args)
    assert row['peak_net_krw'] is None
    assert row['captured_peak_pct'] is None


def test_matched_replay_compares_only_reconciled_exits_and_same_recovery_once():
    position = sample()
    position['observations'].insert(1, {**position['observations'][0], 'time': at('12'), 'quote_time': at('12')})
    report = run(position)
    assert report['variants']['current']['net_krw'] == 9500
    assert report['variants']['small_first']['adds'] == 0
    assert report['variants']['three']['adds'] == 1
    assert report['variants']['six']['adds'] == 1
    assert {p['stages_filled'] for p in report['positions'] if p['variant'] == 'six'} == {2}


def test_missing_historical_quote_cannot_be_counted_as_success():
    position = sample()
    position['observations'].pop()
    report = run(position)
    assert report['variants']['six']['net_krw'] is None
    assert report['variants']['six']['unverified'] == 1


def test_unverified_depth_or_stale_quote_cannot_create_add():
    position = sample()
    position['observations'][0]['ask_qty'] = None
    assert run(position)['variants']['six']['adds'] == 0
    position['observations'][0].update(ask_qty=20, quote_time=at('09'))
    assert run(position)['variants']['six']['adds'] == 0


def test_replay_cannot_sell_using_a_quote_from_before_the_buy_fill():
    position = sample()
    position['observations'] = [
        {'time': '2026-12-01T09:05:10+09:00', 'quote_time': '09:04:55',
         'bid': 10200, 'ask': 10210, 'exit_required': True},
    ]
    report = run(position)
    assert report['paired_positions'] == 0
    assert report['variants']['six']['net_krw'] is None


def test_read_only_ledger_joins_entry_and_observation_using_original_plan(tmp_path, monkeypatch):
    from datetime import date
    import json
    import sqlite3

    from pullback_split_replay import ledger_positions, main
    from trading_ledger import ingest, sanitize

    position = sample()
    opened = at('04')
    cycle = 'a' * 32
    source_events = [
        {'event': 'exit_plan', 'time': opened, 'opened': opened, 'stop_pct': 3, 'cycle_id': cycle},
        {'event': 'submitted', 'time': opened, 'cycle_id': cycle, 'source': 'jev'},
    ]
    for event in position['observations']:
        record = {**event, 'event': 'pullback_split_observation', 'symbol': '417200',
                  'source': 'jev', 'position_opened': opened, 'quote_time': event['time'][11:19]}
        source_events.append(record)
        assert sanitize(record)['position_opened'] == opened
    (tmp_path / 'events.jsonl').write_text('\n'.join(map(json.dumps, source_events)) + '\n', encoding='utf-8')
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript('''
            CREATE TABLE fills(order_id, symbol, side, quantity, price, time);
            CREATE TABLE decision_order_links(order_id, cycle_id);
        ''')
        db.execute('INSERT INTO decision_order_links VALUES (?, ?)', ('buy', cycle))
        db.executemany('INSERT INTO fills VALUES (?, ?, ?, ?, ?, ?)', [
            ('buy', '417200', 'BUY', 100, 10000, at('05')),
            ('sell', '417200', 'SELL', 100, 10100, at('20')),
        ])
    journal = tmp_path / 'trading-ledger.sqlite3'
    assert ingest(tmp_path / 'events.jsonl', journal) == 4
    assert ingest(tmp_path / 'events.jsonl', journal) == 0
    with sqlite3.connect(journal) as db:
        assert db.execute("SELECT COUNT(*) FROM events_v2 WHERE event='pullback_split_observation'").fetchone() == (2,)
    positions = ledger_positions(tmp_path, date(2026, 12, 1))
    assert len(positions) == 1
    assert len(positions[0]['observations']) == 2
    assert run(positions[0])['variants']['six']['adds'] == 1
    monkeypatch.setattr('sys.argv', ['pullback_split_replay', '--day', '2026-12-01', '--root', str(tmp_path),
                                     '--total-krw', '1000000', '--order-cap-krw', '1000000',
                                     '--risk-cap-krw', '50000', '--save-report'])
    main()
    report = json.loads((tmp_path / 'pullback-split-report.json').read_text(encoding='utf-8'))
    assert report['paired_positions'] == 1
    assert report['variants']['six']['adds'] == 1


def test_ledger_snapshot_includes_submission_recorded_before_visible_fill(tmp_path, monkeypatch):
    from datetime import date
    import json
    import sqlite3

    import pullback_split_replay as replay

    orders = tmp_path / 'orders.sqlite3'
    journal = tmp_path / 'events.jsonl'
    journal.touch()
    with sqlite3.connect(orders) as db:
        db.executescript('''CREATE TABLE fills(order_id, symbol, side, quantity, price, time);
                            CREATE TABLE decision_order_links(order_id, cycle_id);''')
    connect = replay.ro_connect

    def read_orders(path):
        cycle = 'a' * 32
        submission = {'event': 'submitted', 'time': at('04'), 'cycle_id': cycle, 'source': 'jev'}
        journal.write_text(json.dumps(submission) + '\n', encoding='utf-8')
        with sqlite3.connect(path) as db:
            db.execute('INSERT INTO decision_order_links VALUES (?, ?)', ('buy', cycle))
            db.execute('INSERT INTO fills VALUES (?,?,?,?,?,?)', ('buy', '417200', 'BUY', 100, 10000, at('05')))
        return connect(path)

    monkeypatch.setattr(replay, 'ro_connect', read_orders)
    [position] = replay.ledger_positions(tmp_path, date(2026, 12, 1))
    assert position['symbol'] == '417200'
    assert position['entry_at'] == at('05')


def test_replay_with_no_buys_does_not_need_event_history(tmp_path):
    from datetime import date
    import sqlite3

    from pullback_split_replay import ledger_positions

    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript('''CREATE TABLE fills(order_id, symbol, side, quantity, price, time);
                            CREATE TABLE decision_order_links(order_id, cycle_id);''')
        db.execute('INSERT INTO fills VALUES (?,?,?,?,?,?)', ('sell', '417200', 'SELL', 100, 10100, at('20')))
    assert ledger_positions(tmp_path, date(2026, 12, 1)) == []


def test_exit_priority_and_closed_buy_window_prevent_a_new_stage():
    position = sample()
    position['observations'][0]['add_window_open'] = False
    assert run(position)['variants']['six']['adds'] == 0
    position['observations'][0].update(add_window_open=True, exit_required=True)
    assert run(position)['variants']['six']['adds'] == 0


def test_size_blocked_without_observations_does_not_count_as_paired():
    position = sample()
    position.update(entry_price=400_000, entry_qty=1, stop_price=390_000, observations=[])
    report = run(position)
    assert report['paired_positions'] == 0
    assert report['variants']['six']['net_krw'] is None


def test_partial_exit_preserves_position_until_final_exit():
    from pullback_split_replay import simulate, trade_value

    position = sample()
    position['observations'] = [
        {'time': at('10'), 'quote_time': at('10'), 'bid': 10100, 'ask': 10110,
         'exit_required': True, 'exit_fraction_pct': 50},
        {'time': at('20'), 'quote_time': at('20'), 'bid': 10300, 'ask': 10310,
         'exit_required': True},
    ]
    result = simulate(position, (35,), 1_000_000, 1_000_000, 50_000, 0, 0.7, 5)
    expected = round(trade_value('417200', 'SELL', 18, 10100)
                     + trade_value('417200', 'SELL', 17, 10300)
                     - trade_value('417200', 'BUY', 35, 10000))
    assert result['status'] == 'closed'
    assert result['net_krw'] == expected


def test_partial_exit_without_final_exit_is_unverified():
    from pullback_split_replay import simulate

    position = sample()
    position['observations'] = [
        {'time': at('10'), 'quote_time': at('10'), 'bid': 10100, 'ask': 10110,
         'exit_required': True, 'exit_fraction_pct': 50},
    ]
    result = simulate(position, (35,), 1_000_000, 1_000_000, 50_000, 0, 0.7, 5)
    assert result['status'] == 'unverified'
    assert result['net_krw'] is None


def test_repeated_legacy_partial_exit_without_quantity_evidence_is_unverified():
    from pullback_split_replay import simulate

    position = sample()
    partial = {'bid': 10100, 'ask': 10110, 'exit_required': True, 'exit_fraction_pct': 50}
    position['observations'] = [
        {**partial, 'time': at('10'), 'quote_time': at('10')},
        {**partial, 'time': at('11'), 'quote_time': at('11')},
        {'time': at('20'), 'quote_time': at('20'), 'bid': 10300, 'ask': 10310, 'exit_required': True},
    ]
    result = simulate(position, (35,), 1_000_000, 1_000_000, 50_000, 0, 0.7, 5)
    assert result['status'] == 'unverified'
    assert result['net_krw'] is None


def test_replay_cannot_sell_the_remainder_using_a_quote_older_than_the_partial_exit():
    from pullback_split_replay import simulate

    position = sample()
    position['observations'] = [
        {'time': '2026-12-01T09:10:10+09:00', 'quote_time': '09:10:05', 'bid': 10100, 'ask': 10110,
         'exit_required': True, 'exit_fraction_pct': 50, 'exit_qty': 50, 'exit_base_qty': 100},
        {'time': '2026-12-01T09:10:20+09:00', 'quote_time': '09:10:05', 'bid': 10100, 'ask': 10110,
         'exit_required': True},
    ]
    result = simulate(position, (35,), 1_000_000, 1_000_000, 50_000, 0, 0.7, 5)
    assert result['status'] == 'unverified'
    assert result['net_krw'] is None


def test_stop_closes_all_even_when_partial_requested():
    from pullback_split_replay import simulate, trade_value

    position = sample()
    position['observations'] = [
        {'time': at('10'), 'quote_time': at('10'), 'bid': 9600, 'ask': 9610,
         'exit_required': True, 'exit_fraction_pct': 50},
    ]
    result = simulate(position, (35,), 1_000_000, 1_000_000, 50_000, 0, 0.7, 5)
    assert result['net_krw'] == round(trade_value('417200', 'SELL', 35, 9600)
                                      - trade_value('417200', 'BUY', 35, 10000))


def test_recorded_hard_exit_takes_precedence_over_a_partial_signal():
    from pullback_split_replay import simulate, trade_value

    position = sample()
    position['observations'] = [
        {'time': at('10'), 'quote_time': at('10'), 'bid': 10100, 'ask': 10110,
         'exit_required': True, 'hard_exit': True, 'exit_fraction_pct': 50,
         'exit_qty': 50, 'exit_base_qty': 100},
    ]
    row = simulate(position, (35,), 1_000_000, 1_000_000, 50_000, 0, 0.7, 5)
    assert row['status'] == 'closed'
    assert row['net_krw'] == round(trade_value('417200', 'SELL', 35, 10100)
                                  - trade_value('417200', 'BUY', 35, 10000))


def test_baseline_drawdown_uses_actual_fills_and_observed_liquidation_values():
    from pullback_split_replay import baseline_drawdown

    position = sample()
    position['entry_at'], position['closed_at'] = at('05'), at('09')
    position['baseline_fills'] = [
        {'time': at('05'), 'side': 'BUY', 'quantity': 10, 'price': 10000},
        {'time': at('07'), 'side': 'SELL', 'quantity': 5, 'price': 10200},
        {'time': at('09'), 'side': 'SELL', 'quantity': 5, 'price': 9900},
    ]
    position['observations'] = [
        {'time': at('06'), 'quote_time': at('06'), 'bid': 10200, 'ask': 10210},
        {'time': at('08'), 'quote_time': at('08'), 'bid': 9900, 'ask': 9910},
        {'time': at('09'), 'quote_time': at('09'), 'bid': 9900, 'ask': 9910},
    ]
    assert baseline_drawdown(position) > 0
    position['observations'] = position['observations'][:1]
    assert baseline_drawdown(position) is None


def test_partial_exit_uses_exact_quantity_ratio_for_rounding():
    from pullback_split_replay import simulate, trade_value

    position = sample()
    position['observations'] = [
        {'time': at('10'), 'quote_time': at('10'), 'bid': 10100, 'ask': 10110,
         'exit_required': True, 'exit_fraction_pct': 100 / 3, 'exit_qty': 2, 'exit_base_qty': 6},
        {'time': at('20'), 'quote_time': at('20'), 'bid': 10300, 'ask': 10310, 'exit_required': True},
    ]
    result = simulate(position, (100,), 61_000, 61_000, 50_000, 0, 0.7, 5)
    expected = round(trade_value('417200', 'SELL', 2, 10100)
                     + trade_value('417200', 'SELL', 4, 10300)
                     - trade_value('417200', 'BUY', 6, 10000))
    assert result['net_krw'] == expected


def test_baseline_drawdown_accepts_final_fill_after_last_recent_quote():
    from pullback_split_replay import baseline_drawdown

    position = sample()
    position.update(entry_at=at('05'), closed_at=at('09'), baseline_fills=[
        {'time': at('05'), 'side': 'BUY', 'quantity': 10, 'price': 10000},
        {'time': at('09'), 'side': 'SELL', 'quantity': 10, 'price': 9900},
    ], observations=[
        {'time': at('06'), 'quote_time': at('06'), 'bid': 10200, 'ask': 10210},
        {'time': at('08'), 'quote_time': at('08'), 'bid': 9900, 'ask': 9910},
    ])
    assert baseline_drawdown(position) > 0


def test_baseline_drawdown_marks_only_the_shares_owned_at_the_quote_time():
    from pullback_split_replay import baseline_drawdown, trade_value

    position = sample()
    position.update(closed_at=at('08'), baseline_fills=[
        {'time': at('05'), 'side': 'BUY', 'quantity': 10, 'price': 10000},
        {'time': at('07'), 'side': 'BUY', 'quantity': 10, 'price': 10300},
        {'time': at('08'), 'side': 'SELL', 'quantity': 20, 'price': 10400},
    ], observations=[
        {'time': at('06'), 'quote_time': at('06'), 'bid': 10000, 'ask': 10010},
        {'time': '2026-12-01T09:07:10+09:00', 'quote_time': '09:06:50', 'bid': 9900, 'ask': 9910},
    ])
    expected = round(trade_value('417200', 'BUY', 10, 10000) - trade_value('417200', 'SELL', 10, 9900))
    assert baseline_drawdown(position) == expected


def test_repeated_partial_exit_same_base_does_not_sell_twice():
    from pullback_split_replay import simulate

    position = sample()
    position['observations'] = [
        {'time': at('10'), 'quote_time': at('10'), 'bid': 10100, 'ask': 10110,
         'exit_required': True, 'exit_fraction_pct': 50, 'exit_qty': 50, 'exit_base_qty': 100},
        {'time': at('11'), 'quote_time': at('11'), 'bid': 10100, 'ask': 10110,
         'exit_required': True, 'exit_fraction_pct': 50, 'exit_qty': 50, 'exit_base_qty': 100},
        {'time': at('20'), 'quote_time': at('20'), 'bid': 10300, 'ask': 10310, 'exit_required': True},
    ]
    result = simulate(position, (35,), 1_000_000, 1_000_000, 50_000, 0, 0.7, 5)
    assert result['status'] == 'unverified'
    assert result['net_krw'] is None


def test_ledger_positions_excludes_later_observations_and_preserves_carried_ownership(tmp_path):
    from datetime import date
    import json
    import sqlite3

    from pullback_split_replay import ledger_positions

    cycle = 'a' * 32
    opened = at('04')
    events = [
        {'event': 'exit_plan', 'time': opened, 'opened': opened, 'stop_pct': 3, 'cycle_id': cycle},
        {'event': 'submitted', 'time': opened, 'cycle_id': cycle, 'source': 'jev'},
        {'event': 'pullback_split_observation', 'time': at('06'), 'symbol': '417200', 'position_opened': opened},
        {'event': 'pullback_split_observation', 'time': at('10'), 'symbol': '417200', 'position_opened': opened},
    ]
    (tmp_path / 'events.jsonl').write_text('\n'.join(json.dumps({'time': event['time'], **event}) for event in events) + '\n', encoding='utf-8')
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as db:
        db.executescript('''
            CREATE TABLE fills(order_id, symbol, side, quantity, price, time);
            CREATE TABLE decision_order_links(order_id, cycle_id);
        ''')
        db.executemany('INSERT INTO decision_order_links VALUES (?, ?)', [('buy', cycle), ('carried', cycle)])
        db.executemany('INSERT INTO fills VALUES (?, ?, ?, ?, ?, ?)', [
            ('old1', '010140', 'BUY', 2, 10000, '2026-11-30T10:00:00+09:00'),
            ('carried', '010140', 'BUY', 1, 10000, at('05')),
            ('old2', '417200', 'BUY', 2, 10000, '2026-11-29T10:00:00+09:00'),
            ('old3', '417200', 'SELL', 2, 10000, '2026-11-30T10:00:00+09:00'),
            ('buy', '417200', 'BUY', 10, 10000, at('05')),
            ('sell', '417200', 'SELL', 10, 10200, at('09')),
        ])
    positions = ledger_positions(tmp_path, date(2026, 12, 1))
    assert [position['symbol'] for position in positions] == ['417200']
    assert [event['time'] for event in positions[0]['observations']] == [at('06')]
    with (tmp_path / 'events.jsonl').open('a', encoding='utf-8') as stream:
        malformed = {'time': None, **events[2]}
        malformed['time'] = [at('06')]
        stream.write(json.dumps(malformed) + '\n')
    assert ledger_positions(tmp_path, date(2026, 12, 1)) == positions


def test_compare_validates_recorded_quotes_once_for_all_variants(monkeypatch):
    import pullback_split_replay as replay

    calls = 0
    original = replay.observed_quotes

    def counted(position):
        nonlocal calls
        calls += 1
        return original(position)

    monkeypatch.setattr(replay, 'observed_quotes', counted)
    run(sample())
    assert calls == 1


def test_sparse_position_quotes_do_not_report_known_maximum_drawdown():
    report = run(sample())
    assert report['paired_positions'] == 1
    assert report['variants']['current']['max_drawdown_krw'] is None
    assert report['variants']['six']['max_drawdown_krw'] is None
    assert next(row for row in report['positions'] if row['variant'] == 'six')['max_drawdown_krw'] is None


def test_position_event_lookup_reuses_index_and_reads_pending_tail(tmp_path):
    import json

    from pullback_split_replay import position_event_lines
    from trading_ledger import ingest

    path = tmp_path / 'events.jsonl'
    first = {'time': at('06'), 'event': 'submitted', 'symbol': '417200', 'cycle_id': 'a' * 32}
    observed = {**first, 'event': 'pullback_split_observation', 'time': at('10')}
    noise = {**first, 'event': 'holding_quote', 'time': at('09')}
    path.write_text(''.join(json.dumps(row) + '\n' for row in [first, noise]))
    ingest(path, tmp_path / 'trading-ledger.sqlite3')
    with path.open('a') as stream:
        stream.write(json.dumps(observed) + '\n')
        stream.write('{"time":')
    lines = position_event_lines(tmp_path, '2026-12-01', '2026-12-02')
    assert [json.loads(line) for line in lines] == [first, observed]
    # A replaced index must never hide either intact raw event.
    import sqlite3

    with sqlite3.connect(tmp_path / 'trading-ledger.sqlite3') as db:
        db.execute("UPDATE events_v2 SET digest='wrong'")
    assert [json.loads(line) for line in position_event_lines(tmp_path, '2026-12-01', '2026-12-02')] == [first, observed]


def test_missing_partial_exit_base_is_unverified_not_a_full_sale():
    from pullback_split_replay import simulate

    position = sample()
    position['observations'] = [
        {'time': at('10'), 'quote_time': at('10'), 'bid': 10100, 'ask': 10110,
         'exit_required': True, 'exit_qty': 2},
    ]
    result = simulate(position, (35,), 1_000_000, 1_000_000, 50_000, 0, 0.7, 5)
    assert result['status'] == 'unverified'
    assert result['net_krw'] is None


def test_nonfinite_recorded_fill_price_cannot_be_used_for_drawdown():
    from pullback_split_replay import baseline_drawdown

    position = sample()
    position.update(entry_at=at('05'), closed_at=at('09'), baseline_fills=[
        {'time': at('05'), 'side': 'BUY', 'quantity': 10, 'price': float('nan')},
        {'time': at('09'), 'side': 'SELL', 'quantity': 10, 'price': 9900},
    ], observations=[
        {'time': at('06'), 'quote_time': at('06'), 'bid': 10200, 'ask': 10210},
        {'time': at('08'), 'quote_time': at('08'), 'bid': 9900, 'ask': 9910},
    ])
    assert baseline_drawdown(position) is None
