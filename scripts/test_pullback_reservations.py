import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from pullback_reservations import (
    ReservationError, begin_attempt, close_plan, finish_attempt, initialize,
    lock_exit, reserve_plan, totals,
)


@pytest.fixture
def db(tmp_path):
    with sqlite3.connect(tmp_path / 'orders.sqlite3', timeout=5) as connection:
        initialize(connection)
        yield connection


def plan(db, identity, *, account='paper-a', symbol='010140', cash=840_000, risk=8_400):
    return reserve_plan(db, account, identity, symbol, [(cash, risk)],
                        available_cash=1_000_000, available_risk=10_000)


def test_account_reservations_prevent_double_allocation_and_retries_are_idempotent(db):
    assert plan(db, 'one') is True
    assert plan(db, 'one') is False
    with pytest.raises(ReservationError, match='insufficient'):
        plan(db, 'two', symbol='062040')
    assert plan(db, 'two', account='paper-b') is True
    assert totals(db, 'paper-a') == (840_000, 8_400)


def test_partial_fill_closes_stage_and_frees_only_remaining_stage_budget(db):
    plan(db, 'one')
    assert begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000) is True
    assert begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000) is False
    assert finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=252_000, cancelled_qty=7) is True
    assert finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=252_000, cancelled_qty=7) is False
    assert totals(db, 'paper-a') == (252_000, 8_400)
    with pytest.raises(ReservationError, match='stage'):
        begin_attempt(db, 'one', 1, 'bar-2', 'intent-2', qty=7, limit_price=84_000)


def test_zero_fill_new_signal_and_uncertain_exit_survive_restart(db, tmp_path):
    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    finish_attempt(db, 'intent-1', filled_qty=0, filled_cash=0, cancelled_qty=10)
    with pytest.raises(ReservationError, match='signal'):
        begin_attempt(db, 'one', 1, 'bar-1', 'intent-2', qty=10, limit_price=84_000)
    begin_attempt(db, 'one', 1, 'bar-2', 'intent-3', qty=10, limit_price=84_000)
    lock_exit(db, 'one')
    assert totals(db, 'paper-a') == (840_000, 8_400)
    with pytest.raises(ReservationError, match='pending'):
        close_plan(db, 'one', confirmed_flat=True)
    with sqlite3.connect(tmp_path / 'orders.sqlite3') as restarted:
        initialize(restarted)
        with pytest.raises(ReservationError, match='locked'):
            begin_attempt(restarted, 'one', 1, 'bar-3', 'intent-4', qty=1, limit_price=84_000)
        finish_attempt(restarted, 'intent-3', filled_qty=3, filled_cash=252_000, cancelled_qty=7)
        close_plan(restarted, 'one', confirmed_flat=True)
        assert totals(restarted, 'paper-a') == (252_000, 8_400)


def test_concurrent_plans_cannot_reserve_same_cash(tmp_path):
    path = tmp_path / 'orders.sqlite3'
    with sqlite3.connect(path) as db:
        initialize(db)

    def reserve(name):
        with sqlite3.connect(path, timeout=5) as db:
            try:
                return plan(db, name, symbol=name)
            except ReservationError:
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, ('one', 'two'))) == [False, True]


def test_invalid_reconciliation_never_releases_pending_reservation(db):
    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    with pytest.raises(ReservationError):
        finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=252_000, cancelled_qty=6)
    assert totals(db, 'paper-a') == (840_000, 8_400)


def test_same_account_symbol_cannot_have_two_active_plans(db):
    plan(db, 'one', cash=200_000, risk=2_000)
    with pytest.raises(ReservationError, match='active plan'):
        plan(db, 'two', cash=200_000, risk=2_000)
    assert plan(db, 'other-account', account='paper-b', cash=200_000, risk=2_000)


def test_cannot_close_before_position_flat_is_confirmed(db):
    plan(db, 'one')
    lock_exit(db, 'one')
    with pytest.raises(ReservationError, match='flat'):
        close_plan(db, 'one', confirmed_flat=False)


def test_same_signal_cannot_consume_a_second_stage(db):
    reserve_plan(db, 'paper-a', 'one', '010140', [(400_000, 4_000), (400_000, 4_000)],
                 available_cash=1_000_000, available_risk=10_000)
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=40_000)
    finish_attempt(db, 'intent-1', filled_qty=10, filled_cash=400_000, cancelled_qty=0)
    with pytest.raises(ReservationError, match='signal'):
        begin_attempt(db, 'one', 2, 'bar-1', 'intent-2', qty=10, limit_price=40_000)


@pytest.mark.parametrize('cash,risk', [(2**63, 8400), (840000, 2**63)])
def test_unrepresentable_plan_limits_fail_cleanly_without_partial_writes(db, cash, risk):
    with pytest.raises(ReservationError):
        reserve_plan(db, 'paper-a', 'one', '010140', [(cash, risk)],
                     available_cash=cash, available_risk=risk)
    assert db.execute('SELECT count(*) FROM pullback_plans').fetchone()[0] == 0


def test_oversized_order_values_fail_cleanly_and_leave_stage_ready(db):
    plan(db, 'one')
    with pytest.raises(ReservationError):
        begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=2**63, limit_price=1)
    assert begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)


def test_same_signal_in_racing_attempts_is_claimed_once(tmp_path):
    path = tmp_path / 'orders.sqlite3'
    with sqlite3.connect(path) as connection:
        initialize(connection)
        plan(connection, 'one')

    def attempt(intent):
        with sqlite3.connect(path, timeout=5) as connection:
            try:
                return begin_attempt(connection, 'one', 1, 'same-bar', intent, qty=10, limit_price=84_000)
            except ReservationError:
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, ('intent-1', 'intent-2'))) == [False, True]
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM pullback_attempts WHERE status='pending'").fetchone() == (1,)


def test_invalid_fractional_won_equivalent_fill_preserves_reservation(db):
    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    with pytest.raises(ReservationError):
        finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=1, cancelled_qty=7)
    assert totals(db, 'paper-a') == (840_000, 8_400)


def test_active_symbol_index_releases_after_closed_position_and_recovers(db):
    plan(db, 'one', cash=200_000, risk=2_000)
    lock_exit(db, 'one')
    close_plan(db, 'one', confirmed_flat=True)
    assert plan(db, 'two', cash=200_000, risk=2_000)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO pullback_plans VALUES ('other', 'paper-a', '010140', 'open')")
    db.rollback()
    assert totals(db, 'paper-a') == (200_000, 2_000)


def test_filled_risk_and_cash_remain_reserved_until_snapshot_reconciled(db):
    from pullback_reservations import confirm_snapshot

    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=252_000, cancelled_qty=7)
    assert totals(db, 'paper-a') == (252_000, 8_400)
    with pytest.raises(ReservationError, match='insufficient'):
        plan(db, 'two', symbol='062040')
    with pytest.raises(ReservationError):
        confirm_snapshot(db, 'intent-1', account='paper-a', includes_fill=False)
    assert totals(db, 'paper-a') == (252_000, 8_400)
    assert confirm_snapshot(db, 'intent-1', account='paper-a', includes_fill=True) is True
    assert confirm_snapshot(db, 'intent-1', account='paper-a', includes_fill=True) is False
    assert totals(db, 'paper-a') == (0, 0)


def test_totals_are_safe_when_aggregate_exceeds_sqlite_integer(db):
    db.execute("INSERT INTO pullback_plans VALUES ('legacy-a','paper-x','010140','open')")
    db.execute("INSERT INTO pullback_plans VALUES ('legacy-b','paper-x','062040','open')")
    db.execute("INSERT INTO pullback_stages VALUES ('legacy-a',1,?,1,'ready')", (2**63-1,))
    db.execute("INSERT INTO pullback_stages VALUES ('legacy-b',1,1,1,'ready')")
    db.commit()
    assert totals(db, 'paper-x') == (2**63, 2)
    with pytest.raises(ReservationError, match='insufficient'):
        reserve_plan(db, 'paper-x', 'new', '000001', [(1,1)], available_cash=2**63-1, available_risk=10)


def test_confirmed_settlement_stays_confirmed_after_reinitialize(db):
    from pullback_reservations import confirm_snapshot

    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=252_000, cancelled_qty=7)
    with pytest.raises(ReservationError, match='account'):
        confirm_snapshot(db, 'intent-1', account='paper-b', includes_fill=True)
    confirm_snapshot(db, 'intent-1', account='paper-a', includes_fill=True)
    initialize(db)
    assert totals(db, 'paper-a') == (0, 0)


def test_legacy_terminal_fill_is_reserved_until_snapshot_confirms(db):
    from pullback_reservations import confirm_snapshot

    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=252_000, cancelled_qty=7)
    db.execute('DELETE FROM pullback_settlements')
    db.commit()
    initialize(db)
    assert totals(db, 'paper-a') == (252_000, 8_400)
    confirm_snapshot(db, 'intent-1', account='paper-a', includes_fill=True)
    initialize(db)
    assert totals(db, 'paper-a') == (0, 0)


def test_legacy_terminal_fill_without_stage_fails_closed_during_migration(db):
    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=252_000, cancelled_qty=7)
    db.execute('DELETE FROM pullback_settlements')
    db.execute('DELETE FROM pullback_stages')
    db.commit()
    with pytest.raises(ReservationError, match='legacy'):
        initialize(db)


def test_legacy_terminal_fill_with_impossible_cash_fails_closed_during_migration(db):
    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=252_000, cancelled_qty=7)
    db.execute('DELETE FROM pullback_settlements')
    db.execute("UPDATE pullback_attempts SET filled_cash=1 WHERE intent='intent-1'")
    db.commit()
    with pytest.raises(ReservationError, match='legacy'):
        initialize(db)


def test_initialize_rejects_a_filled_stage_marked_ready(db):
    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=252_000, cancelled_qty=7)
    db.execute("UPDATE pullback_stages SET state='ready' WHERE plan='one' AND stage=1")
    db.commit()

    with pytest.raises(ReservationError, match='legacy'):
        initialize(db)
    assert db.execute('SELECT filled_qty,filled_cash FROM pullback_attempts').fetchone() == (3, 252_000)


def test_pending_reservation_is_preserved_on_reinitialize(db):
    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    initialize(db)
    assert totals(db, 'paper-a') == (840_000, 8_400)
    with pytest.raises(ReservationError, match='stage'):
        begin_attempt(db, 'one', 1, 'bar-2', 'intent-2', qty=10, limit_price=84_000)


@pytest.mark.parametrize('damage', ['ready_stage', 'missing_attempt', 'closed_plan', 'duplicate_attempt'])
def test_initialize_rejects_inconsistent_pending_reservation(db, damage):
    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    if damage == 'ready_stage':
        db.execute("UPDATE pullback_stages SET state='ready' WHERE plan='one' AND stage=1")
    elif damage == 'missing_attempt':
        db.execute("DELETE FROM pullback_attempts WHERE intent='intent-1'")
    elif damage == 'closed_plan':
        db.execute("UPDATE pullback_plans SET state='closed' WHERE id='one'")
    else:
        db.execute('DROP INDEX IF EXISTS pullback_attempts_pending_plan')
        db.execute("INSERT INTO pullback_attempts VALUES ('intent-2','one',1,'bar-2',10,84000,'pending',NULL,NULL,NULL)")
    db.commit()

    with pytest.raises(ReservationError, match='pending'):
        initialize(db)
    assert not db.in_transaction
    assert db.execute("SELECT COUNT(*) FROM pullback_attempts WHERE status='pending'").fetchone()[0] == {
        'ready_stage': 1, 'missing_attempt': 0, 'closed_plan': 1, 'duplicate_attempt': 2,
    }[damage]


@pytest.mark.parametrize('field,value', [('cash', 1), ('risk', 1), ('plan', 'absent')])
def test_initialize_rejects_mismatched_existing_settlement(db, field, value):
    plan(db, 'one')
    begin_attempt(db, 'one', 1, 'bar-1', 'intent-1', qty=10, limit_price=84_000)
    finish_attempt(db, 'intent-1', filled_qty=3, filled_cash=252_000, cancelled_qty=7)
    db.execute(f'UPDATE pullback_settlements SET {field}=? WHERE intent=?', (value, 'intent-1'))
    db.commit()
    with pytest.raises(ReservationError, match='settlement'):
        initialize(db)
