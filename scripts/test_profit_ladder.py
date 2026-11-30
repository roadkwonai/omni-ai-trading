from dataclasses import asdict

import pytest

from profit_ladder import Action, Policy, Position, ReloadEvidence, Tick, apply_fill, decide, reentry_allowed


@pytest.mark.parametrize('profile,bid', [('trend', 106), ('leveraged', 109), ('ipo', 108)])
def test_gap_to_cap_sells_entire_position_without_intermediate_order(profile, bid):
    position = Position.open(100, 100)
    policy = Policy.for_profile(profile, 'split')
    assert decide(position, policy, Tick(bid)) == Action('SELL', 'cap', 100)
    assert decide(Position.open(100, 100), Policy.for_profile(profile, 'current'), Tick(bid)).quantity == 50


def test_profit_targets_use_confirmed_fills_and_resume_remaining_quantity():
    policy = Policy.for_profile('trend', 'split')
    position = Position.open(100, 100, cost_bps=10)
    first = decide(position, policy, Tick(102))
    assert first == Action('SELL', 'first', 50)
    apply_fill(position, first, 20, 102)
    resumed = Position(**asdict(position))
    assert decide(resumed, policy, Tick(102)) == Action('SELL', 'first', 30)
    apply_fill(resumed, first, 30, 102)
    second = decide(resumed, policy, Tick(104))
    assert second == Action('SELL', 'second', 25)
    apply_fill(resumed, second, 25, 104)
    assert decide(resumed, policy, Tick(104)) is None
    assert resumed.quantity == 25
    assert decide(resumed, policy, Tick(102)).reason == 'profit_protection'


def test_reload_preserves_cost_adjusted_protection_and_is_only_one_tranche():
    policy = Policy.for_profile('trend', 'reload')
    position = Position.open(100, 100, cost_bps=10, tranche_quantity=40)
    apply_fill(position, decide(position, policy, Tick(102)), 50, 102)
    assert decide(position, policy, Tick(103)) is None
    floor = position.protected_price
    assert decide(position, policy, Tick(102, 104, reload_ready=True)) is None
    add = decide(position, policy, Tick(102, 102.1, reload_ready=True))
    assert add == Action('BUY', 'reload', 10)
    apply_fill(position, add, 4, 102.1)
    apply_fill(position, add, 6, 102.1)
    assert position.protected_price >= floor
    assert decide(position, policy, Tick(102.2, 102.25, reload_ready=True)) is None


def test_reentry_requires_fresh_evidence_cooldown_and_existing_guard():
    evidence = ReloadEvidence('BUY', .7, 30, True, True, True, 1.3)
    assert evidence.ready()
    assert not ReloadEvidence('BUY', .7, 90, True, True, True, 1.3).ready()
    assert not reentry_allowed(evidence, seconds_since_exit=299, earlier_reentries=0, existing_guard_passed=True)
    assert not reentry_allowed(evidence, seconds_since_exit=300, earlier_reentries=1, existing_guard_passed=True)
    assert not reentry_allowed(evidence, seconds_since_exit=300, earlier_reentries=0, existing_guard_passed=False)
    assert reentry_allowed(evidence, seconds_since_exit=300, earlier_reentries=0, existing_guard_passed=True)


def test_rejects_invalid_fill_without_mutating_position():
    position = Position.open(100, 100)
    snapshot = asdict(position)
    with pytest.raises(ValueError):
        apply_fill(position, Action('SELL', 'first', 50), 51, 102)
    assert asdict(position) == snapshot


def test_price_gap_does_not_book_the_protection_price():
    policy = Policy.for_profile('trend', 'split')
    position = Position.open(100, 10, cost_bps=10)
    apply_fill(position, decide(position, policy, Tick(102)), 5, 102)
    apply_fill(position, decide(position, policy, Tick(104)), 2, 104)
    floor = position.protected_price
    sell = decide(position, policy, Tick(99))
    assert sell == Action('SELL', 'profit_protection', 3)
    before = position.realized
    apply_fill(position, sell, 3, 99)
    assert position.realized < before and position.protected_price == floor


def test_old_stop_remains_terminal_after_partial_exit_even_if_price_recovers():
    policy = Policy.for_profile('trend', 'reload')
    position = Position.open(100, 10)
    stop = decide(position, policy, Tick(98))
    apply_fill(position, stop, 4, 97)
    assert decide(Position(**asdict(position)), policy, Tick(105, 105, True)) == Action('SELL', 'stop', 6)


@pytest.mark.parametrize('confidence,age,ratio', [(True, 30, 1.3), (0.7, False, 1.3), (.7, 30, '1.3')])
def test_reentry_does_not_treat_malformed_evidence_as_confirmation(confidence, age, ratio):
    assert not ReloadEvidence('BUY', confidence, age, True, True, True, ratio).ready()


def test_strong_second_target_defers_once_and_expires_below_target():
    from profit_ladder import StrengthEvidence

    policy = Policy.for_profile('trend', 'defer')
    position = Position.open(100, 100)
    apply_fill(position, decide(position, policy, Tick(102)), 50, 102)
    evidence = StrengthEvidence(1000, True, True, True, True, 1.3)
    assert decide(position, policy, Tick(104, at=1000, strength=evidence)) is None
    assert position.second_deferral['started_at'] == 1000
    assert position.second_deferral['reason'] == 'strength_confirmed'
    resumed = Position(**asdict(position))
    assert decide(resumed, policy, Tick(104, at=1299, strength=StrengthEvidence(1299, True, True, True, True, 1.3))) is None
    assert decide(resumed, policy, Tick(103.8, at=1300, strength=StrengthEvidence(1300, True, True, True, True, 1.3))) == Action('SELL', 'second', 25)
    assert resumed.second_deferral['reason'] == 'timeout'
    assert decide(resumed, policy, Tick(104, at=1301, strength=StrengthEvidence(1301, True, True, True, True, 1.3))) == Action('SELL', 'second', 25)


@pytest.mark.parametrize('bid,reason', [(106, 'cap'), (101, 'profit_protection')])
def test_cap_and_protected_exit_override_active_deferral(bid, reason):
    from profit_ladder import StrengthEvidence

    policy = Policy.for_profile('trend', 'defer')
    position = Position.open(100, 100)
    apply_fill(position, decide(position, policy, Tick(102)), 50, 102)
    strength = StrengthEvidence(1000, True, True, True, True, 1.3)
    assert decide(position, policy, Tick(104, at=1000, strength=strength)) is None
    assert decide(position, policy, Tick(bid, at=1001, strength=strength)) == Action('SELL', reason, 50)
    assert position.second_deferral['reason'] == reason


def test_stale_or_missing_strength_does_not_start_deferral():
    from profit_ladder import StrengthEvidence

    policy = Policy.for_profile('trend', 'defer')
    position = Position.open(100, 100)
    apply_fill(position, decide(position, policy, Tick(102)), 50, 102)
    stale = StrengthEvidence(939, True, True, True, True, 1.3)
    assert decide(position, policy, Tick(104, at=1000, strength=stale)) == Action('SELL', 'second', 25)
    assert position.second_deferral['status'] == 'declined'
    fresh = StrengthEvidence(1001, True, True, True, True, 1.3)
    assert decide(position, policy, Tick(104, at=1001, strength=fresh)) == Action('SELL', 'second', 25)


def test_strength_loss_below_target_ends_active_deferral():
    from profit_ladder import StrengthEvidence

    policy = Policy.for_profile('trend', 'defer')
    position = Position.open(100, 100)
    apply_fill(position, decide(position, policy, Tick(102)), 50, 102)
    strength = StrengthEvidence(1000, True, True, True, True, 1.3)
    assert decide(position, policy, Tick(104, at=1000, strength=strength)) is None
    assert decide(position, policy, Tick(103.9, at=1061, strength=strength)) == Action('SELL', 'second', 25)
    assert position.second_deferral['reason'] == 'strength_unconfirmed'


def test_active_deferral_rejects_out_of_order_quote_before_repricing():
    from profit_ladder import StrengthEvidence

    policy = Policy.for_profile('trend', 'defer')
    position = Position.open(100, 100)
    apply_fill(position, decide(position, policy, Tick(102)), 50, 102)
    evidence = StrengthEvidence(1000, True, True, True, True, 1.3)
    assert decide(position, policy, Tick(104, at=1000, strength=evidence)) is None
    before = asdict(position)
    with pytest.raises(ValueError, match='out of order'):
        decide(position, policy, Tick(106, at=999, strength=evidence))
    assert asdict(position) == before


def test_strong_cap_trims_once_and_tracks_rest_above_cap():
    from profit_ladder import StrengthEvidence

    policy = Policy.for_profile('trend', 'runner')
    position = Position.open(100, 100)
    apply_fill(position, decide(position, policy, Tick(102)), 50, 102)
    strength = StrengthEvidence(1000, True, True, True, True, 1.3)
    action = decide(position, policy, Tick(106, at=1000, strength=strength))
    assert action == Action('SELL', 'cap_trim', 40)
    apply_fill(position, action, 15, 106)
    position = Position(**asdict(position))
    assert decide(position, policy, Tick(106, at=1001, strength=strength)) == Action('SELL', 'cap_trim', 25)
    apply_fill(position, action, 25, 106)
    assert decide(position, policy, Tick(108, at=1030, strength=strength)) is None
    assert position.protected_price > 106
    assert decide(position, policy, Tick(106, at=1031, strength=strength)) == Action('SELL', 'profit_protection', 10)


def test_runner_closes_on_stale_strength_and_does_not_round_small_holdings_up():
    from profit_ladder import StrengthEvidence

    policy = Policy.for_profile('trend', 'runner')
    strength = StrengthEvidence(1000, True, True, True, True, 1.3)
    small = Position.open(100, 9)
    apply_fill(small, decide(small, policy, Tick(102)), 5, 102)
    assert decide(small, policy, Tick(106, at=1000, strength=strength)) == Action('SELL', 'cap', 4)
    position = Position.open(100, 10)
    apply_fill(position, decide(position, policy, Tick(102)), 5, 102)
    action = decide(position, policy, Tick(106, at=1000, strength=strength))
    apply_fill(position, action, 4, 106)
    assert decide(position, policy, Tick(106, at=1061, strength=strength)) == Action('SELL', 'runner_strength_lost', 1)


def test_early_profit_trim_and_loss_share_one_goal_and_rebase_first_target():
    from profit_fade import WeaknessEvidence

    policy = Policy.for_profile('trend', 'early_loss025')
    pos = Position.open(100, 10, cost_bps=10)
    assert decide(pos, policy, Tick(101.25)) is None
    weakness = WeaknessEvidence(1000, True, True, True, (960, 1000))
    first = decide(pos, policy, Tick(100.4, at=1000, weakness=weakness))
    assert first == Action('SELL', 'early_profit_trim', 3)
    apply_fill(pos, first, 1, 100.4)
    pos = Position(**asdict(pos))
    assert decide(pos, policy, Tick(100.4, at=1001, weakness=weakness)).quantity == 2
    apply_fill(pos, first, 2, 100.4)
    assert decide(pos, policy, Tick(99.67, at=1002, weakness=weakness)) is None
    assert decide(pos, policy, Tick(102)).quantity == 4


def test_early_loss_needs_two_distinct_sell_reviews_or_sector_and_is_not_a_stop():
    from profit_fade import WeaknessEvidence

    pos = Position.open(100, 2)
    policy = Policy.for_profile('trend', 'early_loss025')
    duplicate = WeaknessEvidence(1000, True, True, True, (1000, 1000))
    assert decide(pos, policy, Tick(99.67, at=1001, weakness=duplicate)) is None
    evidence = WeaknessEvidence(1000, True, True, True, (940, 1000))
    assert decide(pos, policy, Tick(99.67, at=1001, weakness=evidence)) == Action('SELL', 'early_loss_trim', 1)
    assert decide(Position.open(100, 2), Policy.for_profile('trend', 'early_loss05'),
                  Tick(99.67, at=1001, weakness=evidence)) is None
    assert decide(pos, policy, Tick(98, at=1002, weakness=evidence)) == Action('SELL', 'stop', 2)
    assert decide(Position.open(100, 2), policy, Tick(99.67, at=1200, weakness=evidence)) is None


def test_early_loss_sector_support_must_have_fresh_timestamp():
    from profit_fade import WeaknessEvidence

    policy = Policy.for_profile('trend', 'early_loss025')
    weak = WeaknessEvidence(1000, True, True, sector_weak=True)
    center = Tick(99.6, at=1001, weakness=weak)
    assert decide(Position.open(100, 2), policy, center) is None
    fresh = WeaknessEvidence(1000, True, True, sector_weak=True, sector_at=1000)
    assert decide(Position.open(100, 2), policy, Tick(99.6, at=1001, weakness=fresh)).reason == 'early_loss_trim'
