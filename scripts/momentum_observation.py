"""Bounded momentum candidate substitution for nonexecuting observation cycles."""
from datetime import datetime, timedelta
import re

from etf_universe import CODE_PATTERN


def recent(stamp, now, *, minutes):
    try:
        recorded = datetime.fromisoformat(stamp)
        return (recorded.utcoffset() is not None and now.utcoffset() is not None
                and recorded.astimezone(now.tzinfo).date() == now.date()
                and timedelta(0) <= now - recorded <= timedelta(minutes=minutes))
    except (TypeError, ValueError, OverflowError):
        return False


def candidates_for_observation(selected, snapshot, now, *, enabled):
    if not enabled or len(selected) < 2 or not isinstance(snapshot, dict):
        return selected
    rows, momentum = snapshot.get('rows'), snapshot.get('momentum_candidates')
    if not isinstance(rows, dict) or not isinstance(momentum, dict) or not recent(snapshot.get('time'), now, minutes=12):
        return selected
    for code, candidate in momentum.items():
        row = rows.get(code)
        if (isinstance(code, str) and re.fullmatch(CODE_PATTERN, code) and code not in selected
                and isinstance(row, dict) and isinstance(candidate, dict)
                and recent(candidate.get('observed_at'), now, minutes=8)):
            result = dict(selected)
            del result[next(reversed(result))]
            result[code] = {**row, 'reasons': ['조기 강도 관찰'], 'early_candidate': candidate}
            return result
    return selected
