"""Queue a request for the owner of an acknowledged NH order to cancel its remainder."""
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from config_store import write_json
from sqlite_ro import ro_connect


def _marker(root, intent, day, symbol, number):
    if (not isinstance(intent, str) or not re.fullmatch(r'[0-9a-f]{32}|[0-9a-f]{64}', intent)
            or not isinstance(day, str) or not re.fullmatch(r'[0-9]{8}', day)
            or not isinstance(symbol, str) or not re.fullmatch(r'[0-9][0-9A-Z]{5}', symbol)
            or type(number) is not int or number <= 0):
        raise ValueError('주문 식별 정보를 확인할 수 없습니다.')
    return Path(root) / 'order-cancel-requests' / day / f'{intent}.json', [symbol, number]


def _terms(quantity, price):
    return all(type(value) is int and 0 < value < 2**31 for value in (quantity, price))


def _action(root, intent, day, symbol, number):
    try:
        path, identity = _marker(root, intent, day, symbol, number)
        action = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if (isinstance(action, list) and len(action) in (2, 4)
            and type(action[1]) is int and action[:2] == identity
            and (len(action) == 2 or _terms(*action[2:]))):
        return action
    return None


def requested(root, intent, day, symbol, number):
    return read_request(root, intent, day, symbol, number) == 'cancel'


def read_request(root, intent, day, symbol, number):
    action = _action(root, intent, day, symbol, number)
    if action:
        return tuple(action[2:]) if len(action) == 4 else 'cancel'
    return None


def request_type(root, intent, day, symbol, number):
    action = read_request(root, intent, day, symbol, number)
    return 'revision' if isinstance(action, tuple) else action


def revision(root, intent, day, symbol, number):
    action = read_request(root, intent, day, symbol, number)
    return action if isinstance(action, tuple) else None


def managed(root, kind, account, day):
    """Expose only a current-day original order whose own runner can reconcile and cancel it."""
    if not isinstance(account, str) or not re.fullmatch(r'[0-9]{11}', account):
        return {}
    root = Path(root)
    try:
        if kind == 'paper':
            with ro_connect(root / 'orders.sqlite3', timeout=.1) as db:
                db.execute('BEGIN')
                owner = db.execute("SELECT value FROM meta WHERE name='account_sha256'").fetchone()
                if owner != (hashlib.sha256(account.encode('ascii')).hexdigest(),):
                    return {}
                rows = db.execute(
                    "SELECT id, day, symbol, order_number, status, side FROM intents WHERE status!='terminal' LIMIT 2"
                ).fetchall()
                if len(rows) == 1 and db.execute('SELECT 1 FROM cancels WHERE order_id=?', (rows[0][0],)).fetchone():
                    return {}
            eligible = {'BUY', 'SELL'}
        elif kind == 'live':
            from src.tools.nhplug_live_guard import LiveOrderGuard
            scope = LiveOrderGuard(account, root).scope
            with ro_connect(root / 'live-orders.sqlite3', timeout=.1) as db:
                rows = db.execute(
                    "SELECT fingerprint, day, symbol, order_number, state, operation FROM live_intents "
                    "WHERE scope=? AND state!='terminal' LIMIT 2", (scope,)
                ).fetchall()
            eligible = {'krstockOrderCashBuy', 'krstockOrderCashSell'}
        else:
            return {}
        if len(rows) != 1:
            return {}
        intent, order_day, symbol, number, state, operation = rows[0]
        if order_day == day and state == 'acknowledged' and operation in eligible:
            _marker(root, intent, day, symbol, number)
            return {(symbol, number): intent}
    except (OSError, ValueError, sqlite3.Error):
        return {}
    return {}


def queue(root, kind, account, day, symbol, number, intent, *, quantity=None, price=None):
    from manual_requests import locked

    path, identity = _marker(root, intent, day, symbol, number)
    if quantity is not None or price is not None:
        if not _terms(quantity, price):
            raise ValueError('정정 수량과 가격은 양의 정수로 입력하세요.')
        identity += [quantity, price]
    with locked(path):
        if managed(root, kind, account, day).get((symbol, number)) != intent:
            raise ValueError('실행기가 관리하는 미체결 주문을 다시 확인하세요.')
        if path.exists():
            if _action(root, intent, day, symbol, number) != identity:
                raise ValueError('이미 해당 주문에 다른 요청이 있습니다.')
            return
        write_json(path, identity)


def revision_history(root, kind, account, day):
    from order_revision import report

    if not isinstance(account, str) or not re.fullmatch(r'[0-9]{11}', account):
        return None
    root = Path(root)
    if kind not in ('paper', 'live'):
        return None
    path = root / ('orders.sqlite3' if kind == 'paper' else 'live-orders.sqlite3')
    if not path.exists():
        return []
    try:
        if kind == 'paper':
            with ro_connect(root / 'orders.sqlite3', timeout=.1) as db:
                db.execute('BEGIN')
                owner = db.execute("SELECT value FROM meta WHERE name='account_sha256'").fetchone()
                if owner == (hashlib.sha256(account.encode('ascii')).hexdigest(),):
                    return report(db, kind, day)
                return None
        elif kind == 'live':
            from src.tools.nhplug_live_guard import LiveOrderGuard
            scope = LiveOrderGuard(account, root).scope
            with ro_connect(root / 'live-orders.sqlite3', timeout=.1) as db:
                return report(db, kind, day, scope)
    except (OSError, ValueError, sqlite3.Error):
        return None
    return None
