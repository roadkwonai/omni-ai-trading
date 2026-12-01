"""Confirmed live fills per live account, kept locally so realized P&L and trade history survive past today's broker view.

The live mirror (nh_live_follow) already reads the broker's daily order/execution list every minute; `record` stores each
order with a filled quantity (order number, symbol, side, filled quantity, average fill price, order time) under the
accounts.json key (never the account number). A later partial fill of the same order replaces its row. Read-only for
everything else: the dashboard and comparisons read `rows`.

    PYTHONPATH=agent:scripts .venv/bin/python scripts/live_fills.py --account live-1     # print the recorded fills
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import time
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo
from sqlite_ro import ro_connect

KST = ZoneInfo('Asia/Seoul')
NAME = 'live-fills.sqlite3'
SCHEMA = ('CREATE TABLE IF NOT EXISTS fills (account TEXT NOT NULL, day TEXT NOT NULL, order_no INTEGER NOT NULL, '
          'symbol TEXT NOT NULL, side TEXT NOT NULL, quantity INTEGER NOT NULL, price REAL NOT NULL, time TEXT NOT NULL, '
          'recorded TEXT NOT NULL, PRIMARY KEY (account, day, order_no))')


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(str(value).replace(',', ''))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def parse(history_rows, day, *, complete=False):
    """Normalize a broker day's executed orders. A complete sync rejects malformed fills."""
    fills = []
    for row in history_rows or []:
        if not isinstance(row, dict):
            if complete:
                raise ValueError('체결 행 형식이 올바르지 않습니다.')
            continue
        qty = _number(row.get('tot_cns_qty'))
        if qty == 0:
            continue
        number = row.get('itg_orr_no')
        price = _number(row.get('cns_avg_uit_pr'))
        symbol, side = row.get('iem_cd'), str(row.get('sby_dit_cd_nm') or '')
        if (type(number) is not int or number <= 0 or not qty or not qty.is_integer() or not price
                or not isinstance(symbol, str) or not symbol or ('매수' not in side and '매도' not in side)):
            if complete:
                raise ValueError('체결 자료의 수량·종목·단가를 확인하지 못했습니다.')
            continue
        raw = str(row.get('orr_tmd') or '').replace(':', '')[:6]
        clock = '00:00:00'
        if len(raw) == 6 and raw.isascii() and raw.isdigit():
            hour, minute, second = raw[:2], raw[2:4], raw[4:]
            if int(hour) < 24 and int(minute) < 60 and int(second) < 60:
                clock = f'{hour}:{minute}:{second}'
        stamp = f'{day[:4]}-{day[4:6]}-{day[6:8]}T{clock}+09:00'
        fills.append((number, symbol, 'BUY' if '매수' in side else 'SELL', int(qty), price, stamp))
    return fills


SYNC_SCHEMA = ('CREATE TABLE IF NOT EXISTS fill_sync (account TEXT NOT NULL, day TEXT NOT NULL, '
               'observed TEXT NOT NULL, PRIMARY KEY (account, day))')


def _write_fills(root, account_key, day, fills, *, complete=False):
    from contextlib import closing
    if not fills and not complete:
        return 0
    stamp = datetime.now(KST).isoformat()
    with closing(sqlite3.connect(Path(root) / NAME, timeout=5)) as db, db:
        db.execute(SCHEMA)
        db.execute("CREATE TABLE IF NOT EXISTS fills_revision (id INTEGER PRIMARY KEY CHECK (id=1), version INTEGER NOT NULL)")
        db.execute('INSERT OR IGNORE INTO fills_revision VALUES (1,0)')
        for action in ('INSERT', 'UPDATE', 'DELETE'):
            db.execute(f'CREATE TRIGGER IF NOT EXISTS fills_revision_{action} AFTER {action} ON fills '
                       'BEGIN UPDATE fills_revision SET version=version+1 WHERE id=1; END')
        db.executemany('INSERT INTO fills VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (account, day, order_no) DO UPDATE SET '
                       'symbol=excluded.symbol, side=excluded.side, price=excluded.price, time=excluded.time, '
                       'recorded=CASE WHEN quantity=excluded.quantity THEN recorded ELSE excluded.recorded END, '
                       'quantity=excluded.quantity WHERE excluded.quantity > fills.quantity OR '
                       '(excluded.quantity = fills.quantity AND excluded.price = fills.price AND '
                       "fills.time LIKE '%T00:00:00%' AND excluded.time NOT LIKE '%T00:00:00%')",
                       [(account_key, day, *fill, stamp) for fill in fills])
        if complete:
            db.execute(SYNC_SCHEMA)
            db.execute('INSERT INTO fill_sync VALUES (?,?,?) ON CONFLICT (account, day) DO UPDATE SET observed=excluded.observed',
                       (account_key, day, stamp))
    return len(fills)


def record(root, account_key, history, now=None):
    """Keep existing executor calls nonblocking on a failed write."""
    try:
        day = history.get('_day') or (now or datetime.now(KST)).strftime('%Y%m%d')
        if history.get('_pagination_complete') is True:
            return record_complete(root, account_key, datetime.strptime(day, '%Y%m%d').date(), history)
        return _write_fills(root, account_key, day, parse(history.get('Output_0'), day))
    except Exception:
        return 0


def record_complete(root, account_key, day, history):
    """Publish fully paginated rows and their checkpoint together, including a confirmed empty day."""
    rows = history.get('Output_0')
    if history.get('_pagination_complete') is not True or not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise ValueError('체결 조회가 끝나지 않았습니다.')
    stamp = day.strftime('%Y%m%d')
    return _write_fills(root, account_key, stamp, parse(rows, stamp, complete=True), complete=True)


@lru_cache(maxsize=16)
def fills_revision(path, signature):
    """Checkpoint-only writes leave cached trade rows unchanged; older ledgers use the file signature."""
    if signature[0] is None:
        return signature
    try:
        with ro_connect(path) as db:
            version = db.execute('SELECT version FROM fills_revision WHERE id=1').fetchone()
    except sqlite3.Error:
        return signature
    return (*signature[0][:2], version[0]) if version else signature


def sync_times(root, account_keys, day):
    path = Path(root) / NAME
    if not account_keys or not path.exists():
        return {}
    with ro_connect(path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fill_sync'").fetchone():
            return {}
        marks = ','.join('?' for _ in account_keys)
        return {key: datetime.fromisoformat(stamp) for key, stamp in db.execute(
            f'SELECT account, observed FROM fill_sync WHERE account IN ({marks}) AND day=?',
            (*account_keys, day.strftime('%Y%m%d')))}


def last_complete(root, account_key, day):
    return sync_range(root, account_key, day, day).get(day.strftime('%Y%m%d'))


def sync_range(root, account_key, start, end):
    path = Path(root) / NAME
    if not path.exists():
        return {}
    with ro_connect(path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fill_sync'").fetchone():
            return {}
        return {day: datetime.fromisoformat(stamp) for day, stamp in db.execute(
            'SELECT day, observed FROM fill_sync WHERE account=? AND day BETWEEN ? AND ?',
            (account_key, start.strftime('%Y%m%d'), end.strftime('%Y%m%d')))}


SENT_LOGS = ('live-follow.jsonl', 'longterm-live.jsonl')  # the two live executors' records (time + guard intent)


def order_times(root, account_key, day):
    """{broker order number: ISO time} of one live account's orders sent on `day` (YYYY-MM-DD). NH's live order list has
    no time (orr_tmd is missing), so the executors' own submission records are joined to the guard's intents
    (fingerprint -> order number). Submission time, not fill time: the mirror's limit orders fill within the minute."""
    return days_order_times(root, account_key, {day}).get(day, {})


def days_order_times(root, account_key, days):
    """{day: order_times of that day} for every day in `days`, with one pass over each executor log (review 3 M7)."""
    if not days:
        return {}
    sent = {}  # (day, fingerprint) -> first submission time
    for name in SENT_LOGS:
        try:
            lines = (Path(root) / name).read_text(encoding='utf-8').splitlines()
        except OSError:
            continue
        for line in lines:
            if account_key not in line or '"intent"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            day = str(e.get('time', ''))[:10]
            if e.get('account') == account_key and isinstance(e.get('intent'), str) and day in days:
                sent.setdefault((day, e['intent']), e['time'])
    if not sent:
        return {}
    fingerprints = json.dumps(list({fingerprint for _, fingerprint in sent}))
    try:
        with ro_connect(Path(root) / 'live-orders.sqlite3', 2) as db:
            found = db.execute(
                'SELECT i.day, i.fingerprint, i.order_number FROM json_each(?) AS wanted '
                'JOIN live_intents AS i ON i.fingerprint = wanted.value WHERE i.order_number IS NOT NULL',
                (fingerprints,),
            ).fetchall()
    except sqlite3.Error:
        return {}
    out = {}
    for stamp, fingerprint, number in found:
        day = f'{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}' if isinstance(stamp, str) else None
        try:
            if (day, fingerprint) in sent:
                out.setdefault(day, {})[int(number)] = sent[(day, fingerprint)]
        except (TypeError, ValueError):
            continue
    return out


def rows(root, account_key):
    """[{time, symbol, side, qty, price, order_no}] of one live account, oldest first; [] when nothing was recorded.
    A fill stored without a clock (T00:00:00, NH gives none) takes its order's submission time when the executors
    recorded it."""
    path = Path(root) / NAME
    if not path.exists():
        return []
    try:
        with ro_connect(path, 5) as db:
            found = db.execute('SELECT time,symbol,side,quantity,price,order_no FROM fills WHERE account=? ORDER BY time, order_no',
                               (account_key,)).fetchall()
    except sqlite3.Error:
        return []
    times = days_order_times(root, account_key, {t[:10] for t, *_ in found if 'T00:00:00' in t})
    out = [{'time': times.get(t[:10], {}).get(n, t) if 'T00:00:00' in t else t, 'symbol': s, 'side': side, 'qty': q,
            'price': p, 'order_no': n} for t, s, side, q, p, n in found]
    return sorted(out, key=lambda r: (r['time'][:10], r['order_no']))  # order numbers rise through the day


BALANCE_MINUTES = 5
BALANCE_MAX_AGE = BALANCE_MINUTES * 60
BALANCE_MANUAL_INTERVAL = 15
BALANCE_RETRY_INTERVAL = 60
REJECTED = 'balance-rejected.jsonl'


def plausible(row):
    """Whether a balance record can be true: a number for the total, and no zero total while the account has cash,
    holdings or an evaluation (11-23: the zero totals of a paged balance's first page). Writers and readers share it."""
    total = row.get('total_assets') if isinstance(row, dict) else None
    if type(total) not in (int, float) or not 0 <= total < float('inf'):
        return False
    return total > 0 or not any((row.get(k) or 0) for k in ('cash', 'invested', 'evaluation'))


def balance_file(root, account_key):
    return Path(root) / f'live-balance-{account_key}.jsonl'


def balance_snapshots(path, today):
    """Return the most recent valid observation and the first of today."""
    try:
        stat = path.stat()
    except OSError:
        return None, None
    return _balance_snapshots(path, today, stat.st_ino, stat.st_size, stat.st_mtime_ns)


def balance_rows(path):
    """Yield validated balance records with their observation time in KST."""
    try:
        with path.open('rb') as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    stamp = datetime.fromisoformat(row['time'])
                    if stamp.tzinfo is not None and plausible(row):
                        yield stamp.astimezone(KST), row
                except (TypeError, KeyError, ValueError, OverflowError):
                    continue
    except OSError:
        return


@lru_cache(maxsize=64)
def _balance_snapshots(path, today, inode, size, mtime_ns):
    latest = first = None
    for stamp, row in balance_rows(path):
        if latest is None or stamp > latest[0]:
            latest = stamp, row
        if stamp.date().isoformat() == today and (first is None or stamp < first[0]):
            first = stamp, row
    return (latest[1] if latest else None), (first[1] if first else None)


def balance_is_fresh(stamp, now, seconds=BALANCE_MAX_AGE):
    try:
        age = (now - datetime.fromisoformat(stamp)).total_seconds()
    except (TypeError, ValueError):
        return False
    return 0 <= age < seconds


def refresh_balance(root, key, fetch, now, *, force=False, publish=None, raise_on=()):
    """Refresh a display balance once per account across concurrent dashboard sessions."""
    from src import file_lock

    path = balance_file(root, key)
    day = now.date().isoformat()

    def already_fresh():
        latest, _ = balance_snapshots(path, day)
        return latest is not None and balance_is_fresh(latest['time'], now)

    if not force and already_fresh():
        return None
    try:
        with path.with_suffix('.refresh').open('a+', encoding='utf-8') as attempt:
            file_lock.lock(attempt, blocking=False)
            if not force and already_fresh():
                return None
            attempt.seek(0)
            state, _, stamp = attempt.read().strip().rpartition(' ')
            if state == 'manual':
                if force and already_fresh() and balance_is_fresh(stamp, now, BALANCE_MANUAL_INTERVAL):
                    return None
            elif balance_is_fresh(stamp, now, BALANCE_RETRY_INTERVAL):
                return '잠시 후 다시 조회할 수 있습니다'

            def save_attempt(value):
                attempt.seek(0)
                attempt.truncate()
                attempt.write(value)

            started = time.monotonic()
            failure = None
            try:
                balance, observed = fetch()
                saved = publish(balance, observed) if publish else record_balance(root, key, balance, observed, every=0)
            except Exception as exc:
                failure = exc
                problem = '잔고 조회 실패'
            else:
                latest, _ = balance_snapshots(path, day)
                if saved or (latest and datetime.fromisoformat(latest['time']) >= observed):
                    if force:
                        save_attempt(f'manual {observed.isoformat()}')
                    elif state != 'manual':
                        save_attempt('')
                    return None
                problem = '잔고 합계를 저장하지 못했습니다'
            finished = now + timedelta(seconds=time.monotonic() - started)
            save_attempt(f'failed {finished.isoformat()}')
            if isinstance(failure, raise_on):
                raise failure
            return problem
    except BlockingIOError:
        return '다른 화면에서 잔고 갱신 중'
    except OSError:
        return '잔고 갱신 기록에 접근할 수 없습니다'


def record_balance(root, account_key, balance, now, every=BALANCE_MINUTES):
    """Append the account totals (cash, total assets, invested, evaluation) to live-balance-<key>.jsonl: the first read
    of the day, then every `every` minutes. Keyed by the accounts.json key, never the number. Total assets falls back
    to cash + evaluation when the broker leaves it out; a page without either is skipped rather than recorded wrong.
    Never raises: a logging failure must not stop the order cycle."""
    def num(value):  # 0 is a real balance here (all cash, or nothing held)
        try:
            out = float(str(value).replace(',', ''))
        except (TypeError, ValueError):
            return None
        return out if 0 <= out < float('inf') else None
    try:
        if now.tzinfo is None:
            return False
        now = now.astimezone(KST)
        from nh_live_broker import orderable_cash
        summary = (balance or {}).get('Output_0') or {}
        if isinstance(summary, list):
            summary = summary[0] if summary else {}
        row = {'time': now.isoformat(), 'cash': num(orderable_cash(summary)), 'total_assets': num(summary.get('tot_aet_amt')),
               'invested': num(summary.get('tot_byn_amt')), 'evaluation': num(summary.get('tot_eal_amt'))}
        if row['total_assets'] is None and row['cash'] is not None and row['evaluation'] is not None:
            row['total_assets'] = row['cash'] + row['evaluation']
        if row['total_assets'] is None:
            return False
        held = any(isinstance(r, dict) and type(r.get('rsdl_qty')) is int and r['rsdl_qty'] > 0 for r in (balance.get('Output_1') or []))
        reason = ('보유 종목이 있는데 총매수 0원' if held and not row['invested'] else
                  '주문가능금액·보유가 있는데 총자산 0원' if not plausible(row) else None)
        if reason:  # kept apart for the audit, never in the account's record
            with (Path(root) / REJECTED).open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({**row, 'account': account_key, 'reason': reason}, ensure_ascii=False) + '\n')
            (Path(root) / REJECTED).chmod(0o600)
            return False
        from src import file_lock

        path = balance_file(root, account_key)
        with path.with_suffix('.write').open('a', encoding='utf-8') as writer:
            file_lock.lock(writer)
            last, _ = balance_snapshots(path, now.date().isoformat())
            if last:
                previous = datetime.fromisoformat(last['time'])
                if previous >= now or (previous.date() == now.date() and balance_is_fresh(last['time'], now, every * 60)):
                    return False
            with path.open('ab+') as stream:
                stream.seek(0, 2)
                prefix = b''
                if stream.tell():
                    stream.seek(-1, 2)
                    if stream.read(1) != b'\n':
                        prefix = b'\n'
                stream.write(prefix + (json.dumps(row) + '\n').encode('utf-8'))
            path.chmod(0o600)
        return True
    except Exception:
        return False


def balances(root, account_key, day):
    """Today's balance snapshots of one live account, oldest first ([] when none)."""
    found = [(stamp, row) for stamp, row in balance_rows(balance_file(root, account_key))
             if stamp.date().isoformat() == day]
    return [row for _, row in sorted(found, key=lambda entry: entry[0])]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--account', required=True, help='accounts.json key, e.g. live-1')
    args = parser.parse_args()
    from src.config.paths import get_runtime_root
    print(json.dumps(rows(get_runtime_root() / 'nhplug', args.account), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
