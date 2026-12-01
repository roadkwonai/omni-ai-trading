"""Order-revision lifecycle stored beside the original and child broker intents."""
from dataclasses import dataclass
import sqlite3


@dataclass(frozen=True)
class Revision:
    original: str
    symbol: str
    side: str
    number: int
    quantity: int
    price: int


def register(db, original, quantity, price):
    if registered(db, original):
        return
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS order_revisions (
            original TEXT PRIMARY KEY, quantity INTEGER NOT NULL, price INTEGER NOT NULL,
            state TEXT NOT NULL, child TEXT UNIQUE)""")
        db.execute("""INSERT OR IGNORE INTO order_revisions (original, quantity, price, state)
                      VALUES (?, ?, ?, 'pending')""", (original, quantity, price))


def registered(db, original):
    try:
        return db.execute('SELECT 1 FROM order_revisions WHERE original=?', (original,)).fetchone() is not None
    except sqlite3.OperationalError as exc:
        if str(exc) == 'no such table: order_revisions':
            return False
        raise


def select(db, kind, day, scope=None):
    if kind == 'paper':
        source = """JOIN intents AS o ON o.id=r.original
            LEFT JOIN fills AS f ON f.order_id=o.id
            WHERE o.status='terminal' AND o.day=?"""
        quantity, side, args = 'COALESCE(f.quantity, 0)', 'o.side', (day,)
        superseded = "SELECT 1 FROM intents AS newer WHERE newer.symbol=o.symbol AND newer.rowid>o.rowid"
    elif kind == 'live' and scope is not None:
        source = """JOIN live_intents AS o ON o.fingerprint=r.original
            WHERE o.state='terminal' AND o.day=? AND o.scope=?
            AND o.operation IN ('krstockOrderCashBuy', 'krstockOrderCashSell')"""
        quantity, side, args = 'o.filled', "CASE WHEN o.operation='krstockOrderCashBuy' THEN 'BUY' ELSE 'SELL' END", (day, scope)
        superseded = """SELECT 1 FROM live_intents AS newer WHERE newer.scope=o.scope AND newer.symbol=o.symbol
                        AND newer.rowid>o.rowid AND newer.operation IN ('krstockOrderCashBuy','krstockOrderCashSell')"""
    else:
        raise ValueError('invalid revision ledger')
    try:
        row = db.execute(f"""SELECT r.original, o.symbol, {side}, o.order_number,
            CASE WHEN EXISTS ({superseded}) THEN 0 ELSE MIN(r.quantity, o.qty - {quantity}) END, r.price
            FROM order_revisions AS r {source}
            AND r.state='pending' AND o.order_number > 0 ORDER BY o.rowid LIMIT 1""", args).fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc) == 'no such table: order_revisions':
            return None
        raise
    return Revision(*row) if row else None


def claim(db, original):
    with db:
        return db.execute("""UPDATE order_revisions SET state='attempted'
                          WHERE original=? AND state='pending'""", (original,)).rowcount == 1


def link(db, original, child):
    if db.execute("""UPDATE order_revisions SET child=?
                  WHERE original=? AND state='attempted' AND child IS NULL""",
                  (child, original)).rowcount != 1:
        raise ValueError('revision already linked or not claimed')


def close_without_order(db, original):
    with db:
        db.execute("""UPDATE order_revisions SET state='no_order'
                      WHERE original=? AND state='attempted' AND child IS NULL""", (original,))


def report(db, kind, day, scope=None):
    if kind == 'paper':
        source = """JOIN intents AS o ON o.id=r.original LEFT JOIN intents AS n ON n.id=r.child
                        WHERE o.day=?"""
        child_status = 'n.status'
        args = (day,)
    elif kind == 'live' and scope is not None:
        source = """JOIN live_intents AS o ON o.fingerprint=r.original
                        LEFT JOIN live_intents AS n ON n.fingerprint=r.child AND n.scope=o.scope
                        WHERE o.day=? AND o.scope=?"""
        child_status = 'n.state'
        args = (day, scope)
    else:
        raise ValueError('invalid revision ledger')
    try:
        return db.execute(f"""SELECT o.symbol, o.order_number, n.order_number,
            CASE WHEN {child_status}='terminal' AND n.order_number IS NULL THEN 'no_order' ELSE r.state END,
            r.quantity, r.price
            FROM order_revisions AS r {source} ORDER BY o.rowid DESC LIMIT 20""", args).fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc) == 'no such table: order_revisions':
            return []
        raise
