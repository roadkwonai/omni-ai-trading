"""Keep display balances and fills up to date without a browser session."""
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic, sleep

import accounts
import live_fills
from nh_live_broker import KST, LiveOrderBlocked, rate_limited, read_balance, read_order_history, require_readonly
from src import file_lock
from src.tools.nh_budget import NHReadBudgetDeferred

LOOKBACK = 30
INTERVAL = 60


def sync_account(root, adapter, key, record, number, now, *, backfill=True, backfill_only=False):
    path = root / 'accounts.json'

    def current():
        latest = accounts.load(path).get(key)
        return bool(latest and latest.get('hash') == record['hash']
                    and latest.get('connected_at') == record.get('connected_at'))

    def publish_balance(balance, observed):
        with accounts.order_lock(path, record['hash'], blocking=False):
            return current() and live_fills.record_balance(root, key, balance, observed, every=0)

    today = now.date()
    open_session = now.weekday() < 5 and 8 <= now.hour < 16
    if not backfill_only:
        latest, _ = live_fills.balance_snapshots(live_fills.balance_file(root, key), today.isoformat())
        if open_session or not latest:
            problem = live_fills.refresh_balance(
                root, key, lambda: (read_balance(adapter, number), datetime.now(KST)), now,
                publish=publish_balance, raise_on=(LiveOrderBlocked, NHReadBudgetDeferred))
            if problem and problem not in ('다른 화면에서 잔고 갱신 중', '잠시 후 다시 조회할 수 있습니다'):
                print(f'{key} {problem}', flush=True)

    complete = live_fills.sync_range(root, key, today - timedelta(days=LOOKBACK), today)
    last = complete.get(today.strftime('%Y%m%d'))
    if not backfill_only and (last is None or (open_session and (now - last).total_seconds() >= INTERVAL)):
        day = today
    elif backfill:
        day = next((candidate for n in range(1, LOOKBACK + 1) if (candidate := today - timedelta(days=n)).weekday() < 5
                    and candidate.strftime('%Y%m%d') not in complete), None)
        if day is None:
            return False
    else:
        return False
    history = read_order_history(adapter, number, day)
    with accounts.order_lock(path, record['hash'], blocking=False):
        if current():
            live_fills.record_complete(root, key, day, history)
    return day != today


def sync_cycle(root, adapter, records, linked, now):
    resolved = list(accounts.resolve(records, linked).items())
    offset = int(now.timestamp() // INTERVAL) % len(resolved) if resolved else 0
    ordered = resolved[offset:] + resolved[:offset]

    # Always finish current lookups before taking a single historical session.
    for backward in (False, True):
        for key, number in ordered:
            try:
                if sync_account(root, adapter, key, records[key], number, now,
                                backfill=backward, backfill_only=backward):
                    return True
            except BlockingIOError:
                if backward:
                    return True
            except Exception as exc:
                print(f'{key} 자료 동기화 지연 ({type(exc).__name__})', flush=True)
                if isinstance(exc, NHReadBudgetDeferred) or (isinstance(exc, LiveOrderBlocked) and str(exc) == 'broker rate limit'):
                    return False
                if backward:
                    return True
    return True


def run(root, adapter):
    require_readonly(adapter)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / 'live-account-sync.lock').open('a', encoding='utf-8') as lock:
        file_lock.lock(lock, blocking=False)
        linked, linked_at = [], float('-inf')
        previous_keys = None
        last_cycle = float('-inf')
        defer_until = 0.0
        while True:
            started = monotonic()
            if started < defer_until:
                sleep(5)
                continue
            records = {key: record for key, record in accounts.load(root / 'accounts.json').items()
                       if record.get('kind') == 'live' and record.get('hash') and not record.get('invalid')}
            keys = tuple((key, rec.get('connected_at')) for key, rec in records.items())
            if keys == previous_keys and started - last_cycle < INTERVAL:
                sleep(5)
                continue
            last_cycle = started
            if keys and (keys != previous_keys or started - linked_at >= (600 if linked else INTERVAL)):
                linked_at = started
                try:
                    result = adapter.call_tool('list_accounts', {})
                    if rate_limited(result):
                        defer_until = monotonic() + INTERVAL
                        continue
                    rows = (result.get('data') or {}).get('Output_0')
                    if result.get('status') == 'ok' and isinstance(rows, list):
                        linked = rows
                except NHReadBudgetDeferred:
                    defer_until = monotonic() + INTERVAL
                    continue
                except Exception as exc:
                    print(f'계좌 목록 조회 지연 ({type(exc).__name__})', flush=True)
            previous_keys = keys
            if not sync_cycle(root, adapter, records, linked, datetime.now(KST)):
                defer_until = monotonic() + INTERVAL
            sleep(5)


def main():
    from src.config.loader import load_agent_config
    from src.config.paths import get_runtime_root
    from src.tools.mcp import MCPServerAdapter
    adapter = MCPServerAdapter('nhplug_readonly', load_agent_config().mcp_servers['nhplug_readonly'])
    try:
        run(Path(get_runtime_root()) / 'nhplug', adapter)
    except BlockingIOError:
        return


if __name__ == '__main__':
    main()
