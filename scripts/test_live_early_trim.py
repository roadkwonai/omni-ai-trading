from datetime import datetime, timedelta
import sqlite3
from zoneinfo import ZoneInfo

from live_early_trim import early_action, holding_weakness, progress

KST = ZoneInfo('Asia/Seoul')
NOW = datetime(2026, 11, 30, 10, 40, 30, tzinfo=KST)


def db():
    con = sqlite3.connect(':memory:')
    con.executescript("""
       CREATE TABLE fills(order_id TEXT, symbol TEXT, side TEXT, quantity INTEGER, price REAL, time TEXT);
       CREATE TABLE intents(id TEXT, symbol TEXT, side TEXT, qty INTEGER, status TEXT);
       CREATE TABLE sell_order_triggers(order_id TEXT, trigger TEXT);
    """)
    con.execute("INSERT INTO fills VALUES ('buy','005930','BUY',10,100,'2026-11-30T09:30:00+09:00')")
    return con


def bars():
    return [{'bsop_time': (NOW - timedelta(minutes=i+2)).strftime('%H%M00'),
             'stck_lwpr': 95+i, 'stck_hgpr': 101+i, 'stck_oprc': 100+i,
             'stck_prpr': 99+i, 'vol': 200} for i in range(4)]


def test_partial_trim_is_reconstructed_from_verified_fills():
    con = db()
    con.execute("INSERT INTO intents VALUES ('x','005930','SELL',3,'terminal')")
    con.execute("INSERT INTO sell_order_triggers VALUES ('x','early_profit_trim:3')")
    con.execute("INSERT INTO fills VALUES ('x','005930','SELL',1,100.4,'2026-11-30T10:39:00+09:00')")
    assert progress(con, '005930', 9) == ('early_profit_trim', 2, 3)
    con.execute("UPDATE intents SET status='acknowledged'")
    assert progress(con, '005930', 9) is None


def test_stale_bars_and_unconfirmed_sell_never_create_loss_trim():
    con = db()
    recent = [(NOW-timedelta(seconds=70), 'SELL'), (NOW-timedelta(seconds=10), 'SELL')]
    weak = holding_weakness(bars(), NOW, recent)
    assert early_action(con, '005930', 10, 100, 99.7, 101.25, weak, NOW)[0].reason == 'early_loss_trim'
    assert early_action(con, '005930', 10, 100, 99.7, 101.25, holding_weakness(bars(), NOW, recent[-1:]), NOW) is None
    assert holding_weakness(bars(), NOW+timedelta(minutes=4), recent) is None


def test_profit_trim_rejects_stale_prior_position_and_stop_priority():
    con = db()
    weak = holding_weakness(bars(), NOW, [])
    assert early_action(con, '005930', 10, 100, 100.4, 101.25, weak, NOW)[0].reason == 'early_profit_trim'
    assert early_action(con, '005930', 10, 100, 98, 101.25, weak, NOW) is None
    con.execute("INSERT INTO fills VALUES ('x','005930','SELL',5,102,'2026-11-30T09:40:00+09:00')")
    con.execute("INSERT INTO sell_order_triggers VALUES ('x','take_profit')")
    assert early_action(con, '005930', 5, 100, 100.4, 101.25, weak, NOW) is None


def test_recheck_rejects_old_evidence_and_changed_profit_quote():
    from live_early_trim import eligible_reason

    weak = holding_weakness(bars(), NOW, [])
    assert eligible_reason(100, 100.4, 101.25, weak, NOW) == 'early_profit_trim'
    assert eligible_reason(100, 100.1, 101.25, weak, NOW) is None
    assert eligible_reason(100, 100.4, 101.25, weak, NOW + timedelta(minutes=4)) is None


def test_existing_profit_helpers_treat_early_fill_as_nonprofit_sale(tmp_path):
    import nh_paper_isolated as runner

    con = runner.connect_journal(tmp_path / 'orders.sqlite3', 'test-hash')
    con.execute("INSERT INTO fills VALUES ('buy','005930','BUY',10,100,'2026-11-30T09:30:00+09:00')")
    con.execute("INSERT INTO intents VALUES ('trim','20261130','005930','SELL',3,100,'terminal',1,1)")
    con.execute("INSERT INTO sell_order_triggers VALUES ('trim','early_loss_trim:3')")
    con.execute("INSERT INTO fills VALUES ('trim','005930','SELL',2,100,'2026-11-30T10:00:00+09:00')")
    con.commit()
    assert runner.take_profit_base(con, '005930', 8) == 8
    assert runner.verified_take_profit_sold(con, '005930', 8) == 0
    assert progress(con, '005930', 8) == ('early_loss_trim', 1, 3)
    assert runner.scale_in_history(con, tmp_path, '005930', 8) is None
    con.close()


def test_unknown_or_unconfirmed_trim_cannot_create_more_orders():
    con = db()
    con.execute("INSERT INTO intents VALUES ('x','005930','SELL',3,'uncertain')")
    con.execute("INSERT INTO sell_order_triggers VALUES ('x','early_loss_trim:3')")
    con.execute("INSERT INTO fills VALUES ('x','005930','SELL',1,99,'2026-11-30T10:39:00+09:00')")
    assert progress(con, '005930', 9) is None
    con.execute("UPDATE intents SET status='terminal'")
    con.execute("UPDATE sell_order_triggers SET trigger='early_loss_trim:0'")
    assert progress(con, '005930', 9) is None


def test_exact_decimal_boundaries_for_profit_and_loss_are_inclusive():
    from live_early_trim import eligible_reason

    recent = [(NOW-timedelta(seconds=70), 'SELL'), (NOW-timedelta(seconds=10), 'SELL')]
    weak = holding_weakness(bars(), NOW, recent)
    assert eligible_reason(100, 99.75, 101, weak, NOW) == 'early_loss_trim'
    assert eligible_reason(100, 100.4, 101, weak, NOW) == 'early_profit_trim'
    assert eligible_reason(100, 100.41, 101, weak, NOW) is None
