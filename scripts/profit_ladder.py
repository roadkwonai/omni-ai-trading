"""Research-only exit and reload decisions on ordered quotes and confirmed fills."""
from dataclasses import asdict, dataclass
from decimal import Decimal
from math import isfinite

from profit_fade import EARLY_TRIGGERS, WeaknessEvidence


@dataclass(frozen=True)
class Policy:
    first_pct: float
    trail_pct: float
    stop_pct: float
    cap_pct: float | None
    second_pct: float | None
    can_reload: bool
    defer_second: bool = False
    keep_runner: bool = False
    early_profit: bool = False
    early_loss_pct: float | None = None

    @classmethod
    def for_profile(cls, profile, stage):
        first, trail, stop, cap, second = {
            'trend': (2, 1.5, 2, 6, 4),
            'leveraged': (3, 2.25, 2, 9, 6),
            'ipo': (3, 2, 3, 8, None),
        }[profile]
        early_stages = {'early_profit': None, 'early_loss025': .25, 'early_loss05': .5}
        if stage in early_stages:
            return cls(first, trail, stop, None, None, False, early_profit=profile == 'trend',
                       early_loss_pct=early_stages[stage] if profile == 'trend' else None)
        if stage not in ('current', 'cap', 'split', 'reload', 'defer', 'runner'):
            raise ValueError('unknown comparison stage')
        return cls(first, trail, stop, cap if stage != 'current' else None,
                   second if stage in ('split', 'reload', 'defer', 'runner') else None,
                   stage == 'reload' and profile != 'ipo',
                   defer_second=stage in ('defer', 'runner') and profile == 'trend',
                   keep_runner=stage == 'runner' and profile == 'trend')


def _positive(value):
    return type(value) in (int, float) and isfinite(value) and value > 0


def _at_pct(price, pct):
    return float(Decimal(str(price)) * (1 + Decimal(str(pct)) / 100))


@dataclass
class Position:
    quantity: int
    average: float
    peak: float
    invested: float
    original_quantity: int
    tranche_quantity: int
    cost_bps: float = 0
    realized: float = 0
    protected_price: float = 0
    locked_profit: float = 0
    sold_first: int = 0
    sold_second: int = 0
    reload_filled: int = 0
    reload_used: bool = False
    terminal_reason: str | None = None
    policy_snapshot: dict | None = None
    second_deferral: dict | None = None
    runner_review: dict | None = None
    early_trim_goal: int = 0
    early_trim_filled: int = 0
    early_trim_reason: str | None = None

    @classmethod
    def open(cls, price, quantity, cost_bps=0, tranche_quantity=None):
        if (not _positive(price) or type(quantity) is not int or quantity <= 0
                or type(cost_bps) not in (int, float) or not 0 <= cost_bps < 10000):
            raise ValueError('invalid initial position')
        tranche = quantity if tranche_quantity is None else tranche_quantity
        if type(tranche) is not int or not 0 < tranche <= quantity:
            raise ValueError('invalid reference tranche')
        return cls(quantity, price, price, quantity * price * (1 + cost_bps / 10000), quantity, tranche, cost_bps)

    @property
    def first_quantity(self):
        return (self.original_quantity - self.early_trim_filled + 1) // 2

    @property
    def second_quantity(self):
        return self.original_quantity // 4

    @property
    def reload_quantity(self):
        return self.tranche_quantity // 4


@dataclass(frozen=True)
class StrengthEvidence:
    observed_at: float
    price_confirmed: bool
    sector_support: bool
    market_support: bool
    catalyst: bool
    volume_ratio: float

    def ready(self, at):
        return (_positive(at) and _positive(self.observed_at) and 0 <= at - self.observed_at <= 60
                and self.price_confirmed is True and self.sector_support is True
                and self.market_support is True and self.catalyst is True
                and _positive(self.volume_ratio) and self.volume_ratio >= 1.2)


@dataclass(frozen=True)
class Tick:
    bid: float
    ask: float | None = None
    reload_ready: bool = False
    flatten: bool = False
    at: float | None = None
    strength: StrengthEvidence | None = None
    weakness: WeaknessEvidence | None = None


@dataclass(frozen=True)
class Action:
    side: str
    reason: str
    quantity: int


@dataclass(frozen=True)
class ReloadEvidence:
    choice: str
    confidence: float
    age_seconds: float
    catalyst: bool
    market_support: bool
    confirmed_bars: bool
    volume_ratio: float

    def ready(self):
        return (self.choice == 'BUY' and _positive(self.confidence) and .65 <= self.confidence <= 1
                and type(self.age_seconds) in (int, float) and 0 <= self.age_seconds <= 60
                and self.catalyst is True and self.market_support is True and self.confirmed_bars is True
                and _positive(self.volume_ratio) and self.volume_ratio >= 1.2)


def reentry_allowed(evidence, *, seconds_since_exit, earlier_reentries, existing_guard_passed):
    return (existing_guard_passed is True and type(earlier_reentries) is int and earlier_reentries == 0
            and _positive(seconds_since_exit)
            and seconds_since_exit >= 300 and evidence.ready())


def _next_floor(position, policy):
    if not position.sold_first:
        return 0.0
    trail = _at_pct(position.peak, -policy.trail_pct)
    if policy.cap_pct is None:
        return max(position.average, trail)
    fee = position.cost_bps / 10000
    economic = (position.average * (1 + fee)
                + (position.locked_profit - position.realized) / position.quantity) / (1 - fee)
    return max(position.protected_price, position.average, trail, economic)


def _finish_deferral(position, tick, reason):
    review = position.second_deferral
    if review and review['status'] == 'active':
        position.second_deferral = {**review, 'status': 'ended', 'reason': reason,
                                    'ended_at': tick.at if _positive(tick.at) else None}


def _full_exit(position, tick, reason):
    _finish_deferral(position, tick, reason)
    review = position.runner_review
    if review and review['status'] == 'active':
        position.runner_review = {**review, 'status': 'ended', 'reason': reason,
                                  'ended_at': tick.at if _positive(tick.at) else None}
    return Action('SELL', reason, position.quantity)


def _second_ready(position, tick, reached):
    review = position.second_deferral
    confirmed = tick.strength is not None and tick.strength.ready(tick.at)
    if review is None:
        if not reached:
            return False
        if confirmed:
            position.second_deferral = {'status': 'active', 'reason': 'strength_confirmed',
                                        'started_at': tick.at, 'reviewed_at': tick.at,
                                        'evidence': asdict(tick.strength)}
            return False
        position.second_deferral = {'status': 'declined', 'reason': 'strength_unconfirmed',
                                    'ended_at': tick.at if _positive(tick.at) else None}
        return True
    if review['status'] != 'active':
        return reached or review['status'] == 'ended'
    if not _positive(tick.at):
        reason = 'invalid_review_time'
    elif tick.at - review['started_at'] >= 300:
        reason = 'timeout'
    elif not confirmed:
        reason = 'strength_unconfirmed'
    else:
        position.second_deferral = {**review, 'reviewed_at': tick.at, 'evidence': asdict(tick.strength)}
        return False
    _finish_deferral(position, tick, reason)
    return True


def _runner_action(position, tick):
    review = position.runner_review
    confirmed = tick.strength is not None and tick.strength.ready(tick.at)
    if review is not None:
        if review['status'] != 'active':
            return _full_exit(position, tick, review['reason'])
        if not confirmed:
            return _full_exit(position, tick, 'runner_strength_lost')
        review['reviewed_at'] = tick.at
        excess = position.quantity - review['keep']
        return Action('SELL', 'cap_trim', excess) if excess > 0 else None
    keep = position.original_quantity // 10
    if not confirmed or not 0 < keep < position.quantity or position.sold_first < position.first_quantity:
        position.runner_review = {'status': 'ended', 'reason': 'cap',
                                  'ended_at': tick.at if _positive(tick.at) else None}
        return _full_exit(position, tick, 'cap')
    position.protected_price = max(position.protected_price, _at_pct(position.average, 4))
    _finish_deferral(position, tick, 'cap_trim')
    position.runner_review = {'status': 'active', 'reason': 'strength_confirmed', 'keep': keep,
                              'started_at': tick.at, 'reviewed_at': tick.at,
                              'initial_floor': position.protected_price, 'evidence': asdict(tick.strength)}
    return Action('SELL', 'cap_trim', position.quantity - keep)


def _early_trim(position, policy, tick):
    evidence = tick.weakness
    if (not policy.early_profit or position.sold_first or position.quantity < 2
            or evidence is None or not evidence.price_weak(tick.at)):
        return None
    bid, avg = tick.bid, position.average
    cost = position.cost_bps / 10000
    reason = None
    if (position.peak >= _at_pct(avg, 1)
            and Decimal(str(position.peak)) - Decimal(str(bid))
            >= (Decimal(str(position.peak)) - Decimal(str(avg))) * Decimal('0.6')
            and bid * (1 - cost) > avg * (1 + cost)):
        reason = 'early_profit_trim'
    elif (policy.early_loss_pct is not None and bid <= _at_pct(avg, -policy.early_loss_pct)
          and evidence.loss_supported(tick.at)):
        reason = 'early_loss_trim'
    if reason is None or position.early_trim_reason not in (None, reason):
        return None
    if not position.early_trim_goal:
        position.early_trim_goal = min(position.quantity - 1, max(1, position.quantity * 33 // 100))
        position.early_trim_reason = reason
    remaining = min(position.quantity - 1, position.early_trim_goal - position.early_trim_filled)
    return Action('SELL', reason, remaining) if remaining > 0 else None



def decide(position, policy, tick):
    if not _positive(tick.bid):
        raise ValueError('invalid bid')
    for review in (position.second_deferral, position.runner_review):
        if review and review['status'] == 'active' and _positive(tick.at) and tick.at < review['reviewed_at']:
            raise ValueError('quote out of order during exit review')
    qty, avg = position.quantity, position.average
    if not qty:
        return None
    if position.terminal_reason:
        return Action('SELL', position.terminal_reason, qty)
    bid = tick.bid
    position.peak = max(position.peak, bid)
    if bid <= _at_pct(avg, -policy.stop_pct):
        return _full_exit(position, tick, 'stop')
    at_cap = policy.cap_pct is not None and bid >= _at_pct(avg, policy.cap_pct)
    if at_cap and not policy.keep_runner:
        return _full_exit(position, tick, 'cap')
    position.protected_price = _next_floor(position, policy)
    if position.protected_price and bid <= position.protected_price:
        return _full_exit(position, tick, 'profit_protection' if policy.cap_pct is not None else 'trailing')
    if tick.flatten:
        return _full_exit(position, tick, 'flatten')
    if policy.keep_runner and (at_cap or position.runner_review is not None):
        return _runner_action(position, tick)
    first = position.first_quantity - position.sold_first
    if first > 0 and bid >= _at_pct(avg, policy.first_pct):
        return Action('SELL', 'first', min(qty, first))
    early = _early_trim(position, policy, tick)
    if early is not None:
        return early
    second = position.second_quantity - position.sold_second
    if first == 0 and second > 0 and policy.second_pct is not None:
        reached = bid >= _at_pct(avg, policy.second_pct)
        second_ready = _second_ready(position, tick, reached) if policy.defer_second else reached
        if second_ready:
            return Action('SELL', 'second', min(qty, second))
    if (policy.can_reload and first == 0 and not position.reload_used and position.reload_quantity
            and tick.reload_ready is True and _positive(tick.ask) and bid <= tick.ask <= _at_pct(bid, .3)
            and tick.ask < position.peak and bid <= _at_pct(position.peak, -.5)):
        fee = position.cost_bps / 10000
        size = position.reload_quantity
        net_at_floor = (position.realized + (qty + size) * position.protected_price * (1 - fee)
                        - (qty * avg + size * tick.ask) * (1 + fee))
        if net_at_floor >= position.locked_profit:
            return Action('BUY', 'reload', size)
    return None


def apply_fill(position, action, quantity, price):
    """Apply one confirmed fill. The caller reconciles its unique broker or simulated fill ID."""
    qty = position.quantity
    if (type(quantity) is not int or not 0 < quantity <= action.quantity or not _positive(price) or qty <= 0
            or action.side not in ('BUY', 'SELL')):
        raise ValueError('invalid fill')
    fee = position.cost_bps / 10000
    if action.side == 'BUY':
        if action.reason != 'reload' or quantity > position.reload_quantity - position.reload_filled or position.terminal_reason:
            raise ValueError('unexpected reload fill')
        position.average = (position.average * qty + price * quantity) / (qty + quantity)
        position.invested += price * quantity * (1 + fee)
        position.quantity += quantity
        position.reload_filled += quantity
        position.reload_used = True
        return
    if action.reason in EARLY_TRIGGERS and (
        action.reason != position.early_trim_reason or quantity > position.early_trim_goal - position.early_trim_filled
    ):
        raise ValueError('trim exceeds early reservation')
    review = position.runner_review
    if action.reason == 'cap_trim' and (not review or 'keep' not in review or quantity > qty - review['keep']):
        raise ValueError('trim exceeds runner reservation')
    if (quantity > qty
            or action.reason == 'first' and quantity > position.first_quantity - position.sold_first
            or action.reason == 'second' and quantity > position.second_quantity - position.sold_second):
        raise ValueError('sell exceeds remaining quantity')
    position.realized += quantity * (price * (1 - fee) - position.average * (1 + fee))
    position.quantity -= quantity
    if action.reason == 'first':
        position.sold_first += quantity
    elif action.reason == 'second':
        position.sold_second += quantity
    elif action.reason in EARLY_TRIGGERS:
        position.early_trim_filled += quantity
    elif action.reason != 'cap_trim':
        position.terminal_reason = action.reason
    if action.reason in ('first', 'second', 'cap_trim'):
        position.locked_profit = max(position.locked_profit, position.realized / 2)
