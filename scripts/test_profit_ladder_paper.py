import pytest

from profit_ladder import Action, Position
from profit_ladder_paper import PaperBook


def test_partial_fill_restart_and_duplicate_intents(tmp_path):
    path = tmp_path / 'isolated.sqlite3'
    book = PaperBook(path)
    book.open('sample', Position.open(10000, 10))
    action = Action('SELL', 'first', 5)
    assert book.submit('sample', 'order-1', action)
    assert not book.submit('sample', 'order-1', action)
    with pytest.raises(ValueError):
        book.submit('sample', 'order-2', action)
    assert book.fill('sample', 'order-1', 'fill-1', 2, 10200)
    assert not book.fill('sample', 'order-1', 'fill-1', 2, 10200)
    book.close()

    book = PaperBook(path)
    assert book.pending('sample')['remaining'] == 3
    assert book.fill('sample', 'order-1', 'fill-2', 3, 10200)
    assert book.pending('sample') is None
    assert book.position('sample').quantity == 5
    with pytest.raises(ValueError):
        book.fill('sample', 'order-1', 'fill-3', 1, 10200)


def test_cancel_keeps_partial_fills_and_prevents_duplicate_fill_mismatch(tmp_path):
    book = PaperBook(tmp_path / 'paper.sqlite3')
    book.open('sample', Position.open(10000, 7))
    action = Action('SELL', 'first', 4)
    book.submit('sample', 'order-1', action)
    book.fill('sample', 'order-1', 'fill-1', 2, 10200)
    with pytest.raises(ValueError):
        book.fill('sample', 'order-1', 'fill-1', 1, 10200)
    assert book.cancel('sample', 'order-1')
    assert not book.cancel('sample', 'order-1')
    assert book.position('sample').quantity == 5
    with pytest.raises(ValueError):
        book.fill('sample', 'order-1', 'fill-2', 1, 10200)


def test_refuses_existing_unrelated_database(tmp_path):
    import sqlite3

    path = tmp_path / 'existing.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE important (value TEXT)')
        db.execute("INSERT INTO important VALUES ('preserved')")
    with pytest.raises(ValueError):
        PaperBook(path)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT value FROM important').fetchone() == ('preserved',)


def test_evaluate_does_not_replace_pending_order(tmp_path):
    from profit_ladder import Policy, Tick

    book = PaperBook(tmp_path / 'paper.sqlite3')
    book.open('sample', Position.open(10000, 10))
    action = book.evaluate('sample', Policy.for_profile('trend', 'split'), Tick(bid=10200))
    assert action and action.side == 'SELL'
    book.submit('sample', 'order-1', action)
    same = book.evaluate('sample', Policy.for_profile('trend', 'split'), Tick(bid=11000))
    assert same == action
    assert book.pending('sample')['remaining'] == action.quantity


def test_two_instances_share_one_pending_intent(tmp_path):
    from profit_ladder import Policy, Tick

    path = tmp_path / 'paper.sqlite3'
    one = PaperBook(path)
    two = PaperBook(path)
    one.open('sample', Position.open(10000, 10))
    first = one.evaluate_and_submit('sample', 'first', Policy.for_profile('trend', 'split'), Tick(bid=10200))
    second = two.evaluate_and_submit('sample', 'second', Policy.for_profile('trend', 'split'), Tick(bid=11000))
    assert first['id'] == second['id'] == 'first'
    one.fill('sample', 'first', 'fill', first['remaining'], 10200)
    assert two.position('sample').quantity == 5


def test_overfill_rolls_back_and_cancelled_partial_resumes_remaining_stage(tmp_path):
    from profit_ladder import Policy, Tick

    path = tmp_path / 'paper.sqlite3'
    book = PaperBook(path)
    book.open('stock', Position.open(10000, 10, cost_bps=15))
    book.evaluate_and_submit('stock', 'first', Policy.for_profile('trend', 'split'), Tick(bid=10200))
    book.fill('stock', 'first', 'fill-1', 2, 10200)
    with pytest.raises(ValueError):
        book.fill('stock', 'first', 'bad-fill', 4, 10200)
    assert book.pending('stock')['remaining'] == 3
    assert book.position('stock').quantity == 8
    book.cancel('stock', 'first')
    book.close()

    resumed = PaperBook(path)
    assert resumed.position('stock').sold_first == 2
    next_order = resumed.evaluate_and_submit('stock', 'second-attempt', Policy.for_profile('trend', 'split'), Tick(bid=10200))
    assert next_order['remaining'] == 3
    resumed.fill('stock', 'second-attempt', 'fill-2', 3, 10200)
    assert resumed.position('stock').quantity == 5
    assert resumed.position('stock').sold_first == 5


def test_first_position_id_and_order_identity_do_not_collide(tmp_path):
    book = PaperBook(tmp_path / 'paper.sqlite3')
    book.open('a', Position.open(10000, 10))
    book.open('b', Position.open(20000, 10))
    book.submit('a', 'same', Action('SELL', 'first', 5))
    with pytest.raises(ValueError):
        book.submit('b', 'same', Action('SELL', 'first', 5))
    with pytest.raises(ValueError):
        book.fill('b', 'same', 'fake', 1, 10200)
    assert book.position('a').quantity == book.position('b').quantity == 10


def test_finished_order_id_cannot_create_phantom_pending_order(tmp_path):
    from profit_ladder import Policy, Tick

    book = PaperBook(tmp_path / 'paper.sqlite3')
    book.open('sample', Position.open(10000, 10))
    policy = Policy.for_profile('trend', 'split')
    book.evaluate_and_submit('sample', 'first', policy, Tick(bid=10200))
    book.cancel('sample', 'first')
    with pytest.raises(ValueError, match='order id already finished'):
        book.evaluate_and_submit('sample', 'first', policy, Tick(bid=10200))
    assert book.pending('sample') is None
    assert book.position('sample').quantity == 10


def test_concurrent_evaluation_creates_one_order(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from profit_ladder import Policy, Tick

    path = tmp_path / 'paper.sqlite3'
    book = PaperBook(path)
    book.open('sample', Position.open(10000, 10))
    book.close()
    barrier = Barrier(2)

    def place(order_id):
        instance = PaperBook(path)
        barrier.wait(timeout=5)
        result = instance.evaluate_and_submit('sample', order_id, Policy.for_profile('trend', 'split'), Tick(bid=10200))
        instance.close()
        return result

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(place, ('a', 'b')))
    assert results[0]['id'] == results[1]['id']
    book = PaperBook(path)
    assert book.db.execute('SELECT COUNT(*) FROM orders').fetchone()[0] == 1


def test_restart_keeps_the_original_policy_for_an_open_position(tmp_path):
    from profit_ladder import Policy, Tick

    path = tmp_path / 'paper.sqlite3'
    book = PaperBook(path)
    book.open('stock', Position.open(100, 10))
    assert book.evaluate_and_submit('stock', 'observe', Policy.for_profile('trend', 'cap'), Tick(101)) is None
    book.close()
    resumed = PaperBook(path)
    with pytest.raises(ValueError, match='policy changed'):
        resumed.evaluate_and_submit('stock', 'different', Policy.for_profile('trend', 'current'), Tick(106))
    assert resumed.evaluate_and_submit('stock', 'cap', Policy.for_profile('trend', 'cap'), Tick(106))['action'].reason == 'cap'
    resumed.close()


def test_active_deferral_survives_restart_and_creates_one_order(tmp_path):
    from profit_ladder import Policy, StrengthEvidence, Tick

    path = tmp_path / 'defer.sqlite3'
    policy = Policy.for_profile('trend', 'defer')
    book = PaperBook(path)
    book.open('sample', Position.open(100, 100))
    book.evaluate_and_submit('sample', 'first', policy, Tick(102))
    book.fill('sample', 'first', 'fill1', 50, 102)
    signal = StrengthEvidence(1000, True, True, True, True, 1.3)
    assert book.evaluate_and_submit('sample', 'held', policy, Tick(104, at=1000, strength=signal)) is None
    book.close()
    book = PaperBook(path)
    later = StrengthEvidence(1300, True, True, True, True, 1.3)
    sold = book.evaluate_and_submit('sample', 'second', policy, Tick(103.8, at=1300, strength=later))
    assert sold['remaining'] == 25
    assert book.position('sample').second_deferral['started_at'] == 1000
    assert book.evaluate_and_submit('sample', 'duplicate', policy, Tick(103.8, at=1300, strength=later)) == sold
    book.close()


def test_cancelled_immediate_second_sale_does_not_sell_below_target(tmp_path):
    from profit_ladder import Policy, StrengthEvidence, Tick

    path = tmp_path / 'defer.sqlite3'
    policy = Policy.for_profile('trend', 'defer')
    book = PaperBook(path)
    book.open('sample', Position.open(100, 100))
    book.evaluate_and_submit('sample', 'first', policy, Tick(102))
    book.fill('sample', 'first', 'fill1', 50, 102)
    assert book.evaluate_and_submit('sample', 'second', policy, Tick(104, at=1000))['remaining'] == 25
    assert book.cancel('sample', 'second')
    book.close()
    book = PaperBook(path)
    assert book.evaluate_and_submit('sample', 'retry', policy, Tick(103.8, at=1001)) is None
    strength = StrengthEvidence(1002, True, True, True, True, 1.3)
    assert book.evaluate_and_submit('sample', 'retry', policy, Tick(104, at=1002, strength=strength))['remaining'] == 25
    book.close()


def test_identical_observation_does_not_write_position_again(tmp_path):
    from profit_ladder import Policy, Tick

    book = PaperBook(tmp_path / 'defer.sqlite3')
    policy = Policy.for_profile('trend', 'defer')
    book.open('sample', Position.open(100, 100))
    assert book.evaluate('sample', policy, Tick(101)) is None
    before = book.db.total_changes
    assert book.evaluate('sample', policy, Tick(101)) is None
    assert book.db.total_changes == before
    book.close()


def test_partial_cap_trim_restarts_and_resumes_without_selling_runner(tmp_path):
    from profit_ladder import Policy, StrengthEvidence, Tick

    path = tmp_path / 'runner.sqlite3'
    policy = Policy.for_profile('trend', 'runner')
    book = PaperBook(path)
    book.open('sample', Position.open(100, 100))
    book.evaluate_and_submit('sample', 'first', policy, Tick(102))
    book.fill('sample', 'first', 'fill1', 50, 102)
    strength = StrengthEvidence(1000, True, True, True, True, 1.3)
    trim = book.evaluate_and_submit('sample', 'trim', policy, Tick(106, at=1000, strength=strength))
    assert trim['remaining'] == 40
    book.fill('sample', 'trim', 'trim1', 17, 106)
    book.close()

    book = PaperBook(path)
    assert book.evaluate_and_submit('sample', 'duplicate', policy, Tick(107, at=1001, strength=strength))['remaining'] == 23
    assert not book.fill('sample', 'trim', 'trim1', 17, 106)
    assert book.fill('sample', 'trim', 'trim2', 23, 106)
    assert book.position('sample').quantity == 10
    assert book.evaluate_and_submit('sample', 'new_high', policy, Tick(108, at=1002, strength=strength)) is None
    assert book.evaluate_and_submit('sample', 'close', policy, Tick(108, flatten=True, at=1003,
                                                                  strength=strength))['remaining'] == 10
    book.close()


def test_protection_during_pending_trim_requests_cancellation_and_reconciles_late_fill(tmp_path):
    from profit_ladder import Policy, StrengthEvidence, Tick

    path = tmp_path / 'runner.sqlite3'
    policy = Policy.for_profile('trend', 'runner')
    book = PaperBook(path)
    book.open('sample', Position.open(100, 100))
    book.evaluate_and_submit('sample', 'first', policy, Tick(102))
    book.fill('sample', 'first', 'fill1', 50, 102)
    signal = StrengthEvidence(1000, True, True, True, True, 1.3)
    book.evaluate_and_submit('sample', 'trim', policy, Tick(106, at=1000, strength=signal))
    book.fill('sample', 'trim', 'trim1', 17, 106)
    pending = book.evaluate_and_submit('sample', 'exit', policy, Tick(103, at=1001, strength=signal))
    assert pending['id'] == 'trim' and pending['cancel_reason'] == 'profit_protection'
    book.close()

    book = PaperBook(path)
    assert book.fill('sample', 'trim', 'late', 3, 105)
    assert not book.fill('sample', 'trim', 'late', 3, 105)
    book.cancel('sample', 'trim')
    exit_order = book.evaluate_and_submit('sample', 'exit', policy, Tick(107, at=1002, strength=signal))
    assert exit_order['action'].reason == 'profit_protection' and exit_order['remaining'] == 30
    book.close()


def test_early_partial_trim_restarts_reconciles_late_fill_and_prioritizes_stop(tmp_path):
    from profit_fade import WeaknessEvidence
    from profit_ladder import Policy, Tick

    path = tmp_path / 'early.sqlite3'
    policy = Policy.for_profile('trend', 'early_loss025')
    weakness = WeaknessEvidence(1000, True, True, True, (940, 1000))
    book = PaperBook(path)
    book.open('sample', Position.open(100, 10))
    trim = book.evaluate_and_submit('sample', 'trim', policy, Tick(99.67, at=1000, weakness=weakness))
    assert trim['remaining'] == 3
    assert book.fill('sample', 'trim', 'first_fill', 1, 99.67)
    book.close()

    book = PaperBook(path)
    old = book.evaluate_and_submit('sample', 'stop', policy, Tick(98, at=1001, weakness=weakness))
    assert old['id'] == 'trim' and old['remaining'] == 2 and old['cancel_reason'] == 'stop'
    assert book.fill('sample', 'trim', 'late', 1, 98)
    assert not book.fill('sample', 'trim', 'late', 1, 98)
    assert book.cancel('sample', 'trim')
    after = book.evaluate_and_submit('sample', 'stop', policy, Tick(100, at=1002))
    assert after['action'] == Action('SELL', 'stop', 8)
    assert book.evaluate_and_submit('sample', 'duplicate', policy, Tick(98, at=1003))['id'] == 'stop'
    book.close()


def test_unfilled_cancelled_profit_trim_allows_one_later_loss_trim(tmp_path):
    from profit_fade import WeaknessEvidence
    from profit_ladder import Policy, Tick

    book = PaperBook(tmp_path / 'early-switch.sqlite3')
    policy = Policy.for_profile('trend', 'early_loss025')
    weakness = WeaknessEvidence(1000, True, True, True, (940, 1000))
    book.open('sample', Position.open(100, 10))
    assert book.evaluate_and_submit('sample', 'observe', policy, Tick(101.25)) is None
    first = book.evaluate_and_submit('sample', 'profit', policy, Tick(100.4, at=1000, weakness=weakness))
    assert first['action'].reason == 'early_profit_trim'
    assert book.cancel('sample', 'profit')
    book.close()
    book = PaperBook(tmp_path / 'early-switch.sqlite3')
    later = book.evaluate_and_submit('sample', 'loss', policy, Tick(99.7, at=1001, weakness=weakness))
    assert later['action'].reason == 'early_loss_trim'
    assert later['remaining'] == 3
    book.close()


def test_partial_cancelled_early_profit_trim_keeps_the_one_trim_reservation(tmp_path):
    from profit_fade import WeaknessEvidence
    from profit_ladder import Policy, Tick

    book = PaperBook(tmp_path / 'early-partial.sqlite3')
    policy = Policy.for_profile('trend', 'early_loss025')
    weak = WeaknessEvidence(1000, True, True, True, (940, 1000))
    book.open('sample', Position.open(100, 10))
    assert book.evaluate_and_submit('sample', 'observe', policy, Tick(101.25)) is None
    assert book.evaluate_and_submit('sample', 'profit', policy, Tick(100.4, at=1000, weakness=weak))['remaining'] == 3
    assert book.fill('sample', 'profit', 'one', 1, 100.4)
    assert book.cancel('sample', 'profit')
    book.close()
    book = PaperBook(tmp_path / 'early-partial.sqlite3')
    assert book.evaluate_and_submit('sample', 'loss', policy, Tick(99.7, at=1001, weakness=weak)) is None
    assert book.position('sample').early_trim_filled == 1
    assert book.position('sample').early_trim_goal == 3
    book.close()


def test_unsubmitted_preview_does_not_lock_the_next_signal(tmp_path):
    from profit_fade import WeaknessEvidence
    from profit_ladder import Policy, Tick

    book = PaperBook(tmp_path / 'preview.sqlite3')
    policy = Policy.for_profile('trend', 'early_loss025')
    weak = WeaknessEvidence(1000, True, True, True, (940, 1000))
    book.open('sample', Position.open(100, 10))
    book.evaluate('sample', policy, Tick(101.25))
    assert book.evaluate('sample', policy, Tick(100.4, at=1000, weakness=weak)).reason == 'early_profit_trim'
    assert book.evaluate_and_submit('sample', 'loss', policy, Tick(99.7, at=1001, weakness=weak))['action'].reason == 'early_loss_trim'
    book.close()
