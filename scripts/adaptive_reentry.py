"""Order-free comparison of same-day reentry rules after a confirmed stop."""
from dataclasses import dataclass
from math import isfinite

PROTECTIVE_EXITS = frozenset(('stop_loss', 'trailing_stop'))
REENTRY_SIZE_FRACTION = .25


def _finite(value):
    return type(value) in (int, float) and isfinite(value)


@dataclass(frozen=True)
class Sample:
    symbol: str
    price: float | None
    last_exit_price: float | None
    elapsed_seconds: float | None
    stop_confirmed: bool = False
    flat_confirmed: bool = False
    existing_gate: bool | None = None
    market: str = 'unknown'
    rebound_bars: int | None = None
    vwap_recovered: bool | None = None
    volume_ratio: float | None = None
    sector_support: bool | None = None
    catalyst: bool | None = None
    jev_choice: str | None = None
    jev_confidence: float | None = None
    jev_age_seconds: float | None = None
    earlier_reentries: int | None = None


@dataclass(frozen=True)
class Decision:
    status: str
    reason: str
    size_fraction: float | None = None


def evaluate(sample: Sample, mode: str) -> Decision:
    if mode not in ('off', 'on', 'adaptive'):
        raise ValueError('unknown reentry policy')
    if sample.stop_confirmed is not True:
        return Decision('out_of_scope', 'stop_unconfirmed')
    if sample.flat_confirmed is not True:
        return Decision('unknown', 'flat_unconfirmed')
    if sample.existing_gate is False:
        return Decision('blocked', 'existing_gate_blocked')
    if not all(_finite(value) and value > 0 for value in (sample.price, sample.last_exit_price)):
        return Decision('unknown', 'price_unconfirmed')

    above_exit = sample.price > sample.last_exit_price
    if mode == 'on' and not above_exit:
        return Decision('blocked', 'below_exit_floor')
    if mode != 'adaptive':
        return _require_existing_gate(sample, Decision('allowed', 'above_exit_floor' if mode == 'on' else 'floor_disabled'))

    if not _finite(sample.elapsed_seconds) or sample.elapsed_seconds < 0:
        return Decision('unknown', 'exit_time_unconfirmed')
    if sample.elapsed_seconds < 300:
        return Decision('blocked', 'cooldown')
    if type(sample.earlier_reentries) is not int or sample.earlier_reentries < 0:
        return Decision('unknown', 'reentry_history_unconfirmed')
    if sample.earlier_reentries > 0:
        return Decision('blocked', 'daily_reentry_limit')
    if sample.market not in ('weak', 'recovered'):
        return Decision('unknown', 'market_unconfirmed')
    if above_exit:
        if sample.market != 'recovered':
            return Decision('blocked', 'market_not_recovered')
        return _require_existing_gate(sample, Decision('allowed', 'market_recovered', REENTRY_SIZE_FRACTION))
    return _require_existing_gate(sample, _rebound_exception(sample))


def _require_existing_gate(sample, decision):
    if decision.status == 'allowed' and sample.existing_gate is not True:
        return Decision('unknown', 'existing_gate_unconfirmed')
    return decision


def _rebound_exception(sample):
    if _finite(sample.jev_age_seconds) and sample.jev_age_seconds > 60:
        return Decision('blocked', 'stale_jev')
    if ((type(sample.rebound_bars) is int and 0 <= sample.rebound_bars < 2)
            or (_finite(sample.volume_ratio) and 0 <= sample.volume_ratio < 1.2)
            or any(flag is False for flag in (sample.vwap_recovered, sample.sector_support, sample.catalyst))
            or sample.jev_choice in ('WAIT', 'SELL')
            or (_finite(sample.jev_confidence) and 0 <= sample.jev_confidence < .6)):
        return Decision('blocked', 'weak_rebound')
    if (type(sample.rebound_bars) is not int or sample.rebound_bars < 0
            or any(type(flag) is not bool for flag in (sample.vwap_recovered, sample.sector_support, sample.catalyst))
            or sample.jev_choice != 'BUY'
            or not _finite(sample.jev_age_seconds) or sample.jev_age_seconds < 0
            or not _finite(sample.volume_ratio) or sample.volume_ratio < 0
            or not _finite(sample.jev_confidence) or not 0 <= sample.jev_confidence <= 1):
        return Decision('unknown', 'rebound_evidence_unconfirmed')
    return Decision('allowed', 'rebound_exception', REENTRY_SIZE_FRACTION)
