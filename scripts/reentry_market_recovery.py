"""Two completed, consecutive rising index bars from an already cached market snapshot."""
from datetime import datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

KST = ZoneInfo('Asia/Seoul')
INDEX_CODES = {'코스피': 'KOSPI', '코스닥': 'KOSDAQ'}


def market_recovered(view, index, now, *, snapshot=None):
    """Return True only for two positive moves visible in a fresh same-day snapshot."""
    try:
        if not isinstance(now, datetime) or now.utcoffset() is None or not isinstance(snapshot, dict):
            return False
        now = now.astimezone(KST)
        captured = datetime.fromisoformat(snapshot['time'])
        if captured.utcoffset() is None:
            return False
        captured = captured.astimezone(KST)
        if captured.date() != now.date() or not timedelta(0) <= now - captured <= timedelta(minutes=5):
            return False
        code = INDEX_CODES.get(index)
        market = snapshot['index_intraday']['markets'][code]
        observations = market['last_30']
        if not isinstance(observations, list) or len(observations) < 3:
            return False
        current_minute = captured.replace(second=0, microsecond=0)
        newest_possible = current_minute + timedelta(minutes=1)
        parsed = []
        for row in observations:
            if not isinstance(row, list) or len(row) != 2 or not isinstance(row[0], str):
                return False
            stamp = datetime.strptime(row[0], '%H:%M').time()
            at = datetime.combine(now.date(), stamp, KST)
            price = row[1]
            if (at > newest_possible
                    or type(price) not in (int, float) or not isfinite(price) or price <= 0
                    or parsed and at <= parsed[-1][0]):
                return False
            parsed.append((at, price))
        if market['as_of'] != observations[-1][0]:
            return False
        completed = [(at, price) for at, price in parsed if at < current_minute]
        if len(completed) < 3:
            return False
        first, middle, last = completed[-3:]
        return (timedelta(0) < now-last[0] <= timedelta(minutes=3)
                and middle[0]-first[0] == timedelta(minutes=1)
                and last[0]-middle[0] == timedelta(minutes=1)
                and first[1] < middle[1] < last[1])
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
        return False
