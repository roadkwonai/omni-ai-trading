"""Time-bounded weakness evidence for research-only early reduction."""
from dataclasses import dataclass
from math import isfinite

EARLY_TRIGGERS = frozenset(('early_profit_trim', 'early_loss_trim'))
MAX_EVIDENCE_AGE = 180


def _fresh(at, stamp):
    return (type(at) in (int, float) and type(stamp) in (int, float)
            and isfinite(at) and isfinite(stamp) and stamp > 0 and 0 <= at - stamp <= MAX_EVIDENCE_AGE)


@dataclass(frozen=True)
class WeaknessEvidence:
    bar_end: float
    lower_low: bool
    lower_high: bool
    sell_pressure: bool = False
    jev_sell_at: tuple[float, ...] = ()
    sector_weak: bool | None = None
    sector_at: float | None = None

    def price_weak(self, at):
        return (_fresh(at, self.bar_end) and self.lower_low is True
                and (self.lower_high is True or self.sell_pressure is True))

    def loss_supported(self, at):
        if self.sector_weak is True and _fresh(at, self.sector_at):
            return True
        last = self.jev_sell_at[-2:]
        return len(last) == 2 and all(_fresh(at, stamp) for stamp in last) and last[0] < last[1]
