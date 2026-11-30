from dataclasses import replace

import pytest

from adaptive_reentry import Sample, evaluate


@pytest.fixture
def sample():
    return Sample('437730', 69500, 70000, 300, stop_confirmed=True, flat_confirmed=True,
                  existing_gate=True, market='weak', rebound_bars=2, vwap_recovered=True,
                  volume_ratio=1.2, sector_support=True, catalyst=True, jev_choice='BUY',
                  jev_confidence=.65, jev_age_seconds=60, earlier_reentries=0)


def test_three_policies_compare_same_confirmed_below_exit_sample(sample):
    assert evaluate(sample, 'off').status == 'allowed'
    assert evaluate(sample, 'on').reason == 'below_exit_floor'
    decision = evaluate(sample, 'adaptive')
    assert (decision.status, decision.reason, decision.size_fraction) == ('allowed', 'rebound_exception', .25)


@pytest.mark.parametrize('fields,reason', [
    ({'elapsed_seconds': 299}, 'cooldown'),
    ({'earlier_reentries': 1}, 'daily_reentry_limit'),
    ({'rebound_bars': 1}, 'weak_rebound'),
    ({'vwap_recovered': False}, 'weak_rebound'),
    ({'volume_ratio': 1.19}, 'weak_rebound'),
    ({'sector_support': False}, 'weak_rebound'),
    ({'catalyst': False}, 'weak_rebound'),
    ({'jev_choice': 'WAIT'}, 'weak_rebound'),
    ({'jev_confidence': .59}, 'weak_rebound'),
    ({'jev_age_seconds': 61}, 'stale_jev'),
])
def test_adaptive_policy_blocks_failed_gates(sample, fields, reason):
    result = evaluate(replace(sample, **fields), 'adaptive')
    assert (result.status, result.reason) == ('blocked', reason)


def test_missing_evidence_is_never_inferred_and_protection_has_precedence(sample):
    assert evaluate(replace(sample, stop_confirmed=False), 'adaptive').status == 'out_of_scope'
    for changes in ({'flat_confirmed': False}, {'existing_gate': None}, {'market': 'unknown'},
                    {'sector_support': None}, {'earlier_reentries': None}):
        assert evaluate(replace(sample, **changes), 'adaptive').status == 'unknown'
    assert evaluate(replace(sample, existing_gate=False), 'adaptive').reason == 'existing_gate_blocked'


def test_above_exit_requires_market_recovery_and_limits_the_first_tranche(sample):
    above = replace(sample, price=70100, catalyst=None)
    assert evaluate(above, 'adaptive').reason == 'market_not_recovered'
    decision = evaluate(replace(above, market='recovered'), 'adaptive')
    assert (decision.status, decision.reason, decision.size_fraction) == ('allowed', 'market_recovered', .25)


def test_market_recovery_cannot_bypass_evidence_at_or_below_last_sale(sample):
    same_price = replace(sample, price=70000, market='recovered')
    assert evaluate(replace(same_price, catalyst=None), 'adaptive').reason == 'rebound_evidence_unconfirmed'
    assert evaluate(replace(same_price, jev_choice='WAIT'), 'adaptive').reason == 'weak_rebound'
    decision = evaluate(same_price, 'adaptive')
    assert (decision.status, decision.reason, decision.size_fraction) == ('allowed', 'rebound_exception', .25)
    assert evaluate(replace(sample, price=70000), 'on').reason == 'below_exit_floor'


def test_cooldown_can_be_proven_even_when_other_gates_were_not_recorded(sample):
    result = evaluate(replace(sample, existing_gate=None, elapsed_seconds=20), 'adaptive')
    assert (result.status, result.reason) == ('blocked', 'cooldown')


def test_confirmed_failed_rebound_is_blocked_even_with_other_missing_data(sample):
    result = evaluate(replace(sample, sector_support=False, catalyst=None, jev_choice=None), 'adaptive')
    assert (result.status, result.reason) == ('blocked', 'weak_rebound')


def test_stale_jev_is_blocked_even_when_other_rebound_fields_are_missing(sample):
    result = evaluate(replace(sample, jev_age_seconds=61, catalyst=None), 'adaptive')
    assert (result.status, result.reason) == ('blocked', 'stale_jev')
