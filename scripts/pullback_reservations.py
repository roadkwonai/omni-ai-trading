"""Transactional, account-scoped reservations for isolated split-plan experiments.

The caller supplies fresh cash and risk available before these plan reservations.
Filled orders remain reserved until the caller verifies that a fresh account
snapshot includes the fill and acknowledges it. This module does not contact
a broker and is not an execution guard.
"""
from contextlib import contextmanager
from sqlite3 import IntegrityError


SQLITE_MAX_INTEGER = 2**63 - 1


class ReservationError(ValueError):
    pass


@contextmanager
def transaction(db):
    if db.in_transaction:
        raise ReservationError('caller transaction already open')
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def initialize(db):
    with transaction(db):
        db.execute('''CREATE TABLE IF NOT EXISTS pullback_plans (
            id TEXT PRIMARY KEY, account TEXT NOT NULL, symbol TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('open','exiting','closed')))''')
        db.execute('''CREATE TABLE IF NOT EXISTS pullback_stages (
            plan TEXT NOT NULL, stage INTEGER NOT NULL, cash INTEGER NOT NULL, risk INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('ready','pending','done','closed')),
            PRIMARY KEY(plan, stage), FOREIGN KEY(plan) REFERENCES pullback_plans(id))''')
        db.execute('''CREATE TABLE IF NOT EXISTS pullback_attempts (
            intent TEXT PRIMARY KEY, plan TEXT NOT NULL, stage INTEGER NOT NULL, signal TEXT NOT NULL,
            qty INTEGER NOT NULL, limit_price INTEGER NOT NULL, status TEXT NOT NULL,
            filled_qty INTEGER, filled_cash INTEGER, cancelled_qty INTEGER,
            UNIQUE(plan, signal))''')
        db.execute('''CREATE TABLE IF NOT EXISTS pullback_settlements (
            intent TEXT PRIMARY KEY, plan TEXT NOT NULL, cash INTEGER NOT NULL,
            risk INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('unconfirmed','confirmed')))''')
        try:
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS pullback_attempts_pending_plan "
                       "ON pullback_attempts(plan) WHERE status='pending'")
        except IntegrityError as exc:
            raise ReservationError('duplicate pending attempts require reconciliation') from exc
        invalid_pending = db.execute("""SELECT 1 FROM pullback_attempts a
            LEFT JOIN pullback_stages s ON s.plan=a.plan AND s.stage=a.stage
            LEFT JOIN pullback_plans p ON p.id=a.plan
            WHERE a.status='pending' AND (s.state IS NOT 'pending' OR p.id IS NULL OR p.state='closed')
            UNION ALL
            SELECT 1 FROM pullback_stages s WHERE s.state='pending' AND NOT EXISTS (
                SELECT 1 FROM pullback_attempts a WHERE a.plan=s.plan AND a.stage=s.stage AND a.status='pending')
            LIMIT 1""").fetchone()
        if invalid_pending:
            raise ReservationError('pending reservation history requires reconciliation')
        invalid = db.execute("""SELECT 1 FROM pullback_attempts a
            LEFT JOIN pullback_stages s ON s.plan=a.plan AND s.stage=a.stage
            LEFT JOIN pullback_plans p ON p.id=a.plan
            WHERE p.id IS NULL OR s.plan IS NULL
               OR a.status NOT IN ('pending','terminal')
               OR (a.status='terminal' AND (
                   typeof(a.filled_qty)!='integer' OR typeof(a.filled_cash)!='integer'
                   OR typeof(a.cancelled_qty)!='integer' OR a.filled_qty<0 OR a.filled_cash<0
                   OR a.cancelled_qty<0 OR a.filled_qty+a.cancelled_qty!=a.qty
                   OR (a.filled_qty=0 AND a.filled_cash!=0)
                   OR (a.filled_qty>0 AND (s.state!='done' OR a.filled_cash<a.filled_qty
                       OR a.filled_cash>a.filled_qty*a.limit_price))))
            LIMIT 1""").fetchone()
        if invalid:
            raise ReservationError('legacy reservation history requires reconciliation')
        # A legacy terminal fill may predate its first visible account snapshot.
        db.execute('''INSERT OR IGNORE INTO pullback_settlements
            SELECT a.intent,a.plan,a.filled_cash,s.risk,'unconfirmed'
            FROM pullback_attempts a
            JOIN pullback_stages s ON s.plan=a.plan AND s.stage=a.stage
            WHERE a.status='terminal' AND a.filled_qty>0 AND a.filled_cash>0''')
        invalid_settlement = db.execute("""SELECT 1 FROM pullback_settlements f
            LEFT JOIN pullback_attempts a ON a.intent=f.intent
            LEFT JOIN pullback_stages s ON s.plan=a.plan AND s.stage=a.stage
            WHERE a.intent IS NULL OR s.plan IS NULL OR f.plan!=a.plan
               OR a.status!='terminal' OR a.filled_qty<=0 OR f.cash!=a.filled_cash
               OR f.risk!=s.risk
            LIMIT 1""").fetchone()
        if invalid_settlement:
            raise ReservationError('settlement history requires reconciliation')
        db.execute('CREATE INDEX IF NOT EXISTS pullback_plans_account ON pullback_plans(account, state)')
        db.execute('CREATE INDEX IF NOT EXISTS pullback_settlements_plan_state ON pullback_settlements(plan, state)')
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS pullback_plans_active_symbol "
                   "ON pullback_plans(account, symbol) WHERE state!='closed'")


def _positive(value):
    return type(value) is int and 0 < value <= SQLITE_MAX_INTEGER


def totals(db, account):
    rows = db.execute('''SELECT s.cash,s.risk
        FROM pullback_stages s JOIN pullback_plans p ON p.id=s.plan
        WHERE p.account=? AND s.state IN ('ready','pending')
        UNION ALL
        SELECT f.cash,f.risk FROM pullback_settlements f
        JOIN pullback_plans p ON p.id=f.plan
        WHERE p.account=? AND f.state='unconfirmed' ''', (account, account))
    cash = risk = 0
    for row_cash, row_risk in rows:
        if type(row_cash) is not int or type(row_risk) is not int or row_cash < 0 or row_risk < 0:
            raise ReservationError('invalid reservation ledger')
        cash += row_cash
        risk += row_risk
    return cash, risk


def reserve_plan(db, account, plan_id, symbol, stages, *, available_cash, available_risk):
    if (not all(isinstance(v, str) and v for v in (account, plan_id, symbol))
            or not isinstance(stages, (list, tuple)) or not stages
            or not _positive(available_cash) or not _positive(available_risk)):
        raise ReservationError('invalid plan')
    if any(not isinstance(row, (tuple, list)) or len(row) != 2
           or not all(_positive(v) for v in row) for row in stages):
        raise ReservationError('invalid stage')
    stages = [tuple(row) for row in stages]
    with transaction(db):
        prior = db.execute('SELECT account,symbol FROM pullback_plans WHERE id=?', (plan_id,)).fetchone()
        if prior:
            stored = db.execute('SELECT cash,risk FROM pullback_stages WHERE plan=? ORDER BY stage', (plan_id,)).fetchall()
            if prior != (account, symbol) or stored != stages:
                raise ReservationError('conflicting plan retry')
            return False
        if db.execute("SELECT 1 FROM pullback_plans WHERE account=? AND symbol=? AND state!='closed'", (account, symbol)).fetchone():
            raise ReservationError('active plan exists for account and symbol')
        cash, risk = totals(db, account)
        if cash + sum(x for x, _ in stages) > available_cash or risk + sum(y for _, y in stages) > available_risk:
            raise ReservationError('insufficient available cash or risk')
        db.execute('INSERT INTO pullback_plans VALUES (?,?,?,?)', (plan_id, account, symbol, 'open'))
        db.executemany('INSERT INTO pullback_stages VALUES (?,?,?,?,?)',
                       [(plan_id, i, cash, risk, 'ready') for i, (cash, risk) in enumerate(stages, 1)])
    return True


def begin_attempt(db, plan_id, stage, signal, intent, *, qty, limit_price):
    if not all(isinstance(v, str) and v for v in (plan_id, signal, intent)) or not all(
            _positive(v) for v in (stage, qty, limit_price)):
        raise ReservationError('invalid attempt')
    with transaction(db):
        existing = db.execute('SELECT plan,stage,signal,qty,limit_price FROM pullback_attempts WHERE intent=?',
                              (intent,)).fetchone()
        if existing:
            if existing != (plan_id, stage, signal, qty, limit_price):
                raise ReservationError('conflicting intent retry')
            return False
        plan = db.execute('SELECT state FROM pullback_plans WHERE id=?', (plan_id,)).fetchone()
        if not plan or plan[0] != 'open':
            raise ReservationError('plan locked or unavailable')
        row = db.execute('SELECT cash,state FROM pullback_stages WHERE plan=? AND stage=?', (plan_id, stage)).fetchone()
        if not row or row[1] != 'ready':
            raise ReservationError('stage unavailable')
        earlier = db.execute("SELECT 1 FROM pullback_stages WHERE plan=? AND stage<? AND state!='done'",
                             (plan_id, stage)).fetchone()
        pending = db.execute("SELECT 1 FROM pullback_stages WHERE plan=? AND state='pending'", (plan_id,)).fetchone()
        if earlier or pending or qty * limit_price > row[0]:
            raise ReservationError('stage out of sequence or exceeds allocation')
        if db.execute('SELECT 1 FROM pullback_attempts WHERE plan=? AND signal=?',
                      (plan_id, signal)).fetchone():
            raise ReservationError('signal already used')
        db.execute('INSERT INTO pullback_attempts VALUES (?,?,?,?,?,?,?,?,?,?)',
                   (intent, plan_id, stage, signal, qty, limit_price, 'pending', None, None, None))
        db.execute("UPDATE pullback_stages SET state='pending' WHERE plan=? AND stage=?", (plan_id, stage))
    return True


def finish_attempt(db, intent, *, filled_qty, filled_cash, cancelled_qty):
    if (not isinstance(intent, str) or not intent or any(type(v) is not int or v < 0
            for v in (filled_qty, filled_cash, cancelled_qty))
            or any(v > SQLITE_MAX_INTEGER for v in (filled_qty, filled_cash, cancelled_qty))):
        raise ReservationError('invalid terminal counts')
    with transaction(db):
        row = db.execute('''SELECT plan,stage,qty,limit_price,status,filled_qty,filled_cash,cancelled_qty
                            FROM pullback_attempts WHERE intent=?''', (intent,)).fetchone()
        if not row:
            raise ReservationError('unknown intent')
        plan, stage, qty, limit_price, status, old_qty, old_cash, old_cancelled = row
        if status == 'terminal':
            if (old_qty, old_cash, old_cancelled) != (filled_qty, filled_cash, cancelled_qty):
                raise ReservationError('conflicting terminal retry')
            return False
        if (filled_qty + cancelled_qty != qty or (filled_qty == 0) != (filled_cash == 0)
                or filled_cash < filled_qty or filled_cash > filled_qty * limit_price):
            raise ReservationError('terminal reconciliation mismatch')
        state = db.execute('SELECT state FROM pullback_plans WHERE id=?', (plan,)).fetchone()[0]
        stage_state = 'done' if filled_qty else ('ready' if state == 'open' else 'closed')
        if filled_qty:
            risk = db.execute('SELECT risk FROM pullback_stages WHERE plan=? AND stage=?', (plan, stage)).fetchone()[0]
            db.execute('INSERT INTO pullback_settlements VALUES (?,?,?,?,?)',
                       (intent, plan, filled_cash, risk, 'unconfirmed'))
        db.execute('UPDATE pullback_attempts SET status=?,filled_qty=?,filled_cash=?,cancelled_qty=? WHERE intent=?',
                   ('terminal', filled_qty, filled_cash, cancelled_qty, intent))
        db.execute('UPDATE pullback_stages SET state=? WHERE plan=? AND stage=?', (stage_state, plan, stage))
    return True


def confirm_snapshot(db, intent, *, account, includes_fill):
    """Release only after the caller verifies an account snapshot contains this fill.

    This check is an explicit assertion by the integration boundary. It does not
    query the broker; the caller must compare fill identity and snapshot time.
    """
    if includes_fill is not True or not isinstance(account, str) or not account:
        raise ReservationError('verified account snapshot required')
    with transaction(db):
        row = db.execute('''SELECT f.state,p.account FROM pullback_settlements f
                             JOIN pullback_plans p ON p.id=f.plan WHERE f.intent=?''', (intent,)).fetchone()
        if not row or row[1] != account:
            raise ReservationError('settlement account or intent mismatch')
        if row[0] == 'confirmed':
            return False
        db.execute("UPDATE pullback_settlements SET state='confirmed' WHERE intent=?", (intent,))
    return True


def lock_exit(db, plan_id):
    with transaction(db):
        row = db.execute('SELECT state FROM pullback_plans WHERE id=?', (plan_id,)).fetchone()
        if not row:
            raise ReservationError('unknown plan')
        if row[0] == 'closed':
            return
        db.execute("UPDATE pullback_plans SET state='exiting' WHERE id=?", (plan_id,))
        db.execute("UPDATE pullback_stages SET state='closed' WHERE plan=? AND state='ready'", (plan_id,))


def close_plan(db, plan_id, *, confirmed_flat):
    if confirmed_flat is not True:
        raise ReservationError('flat position confirmation required')
    with transaction(db):
        row = db.execute('SELECT state FROM pullback_plans WHERE id=?', (plan_id,)).fetchone()
        if not row:
            raise ReservationError('unknown plan')
        if db.execute("SELECT 1 FROM pullback_stages WHERE plan=? AND state='pending'", (plan_id,)).fetchone():
            raise ReservationError('pending order requires reconciliation')
        if row[0] != 'exiting' and row[0] != 'closed':
            raise ReservationError('exit lock required')
        db.execute("UPDATE pullback_stages SET state='closed' WHERE plan=? AND state='ready'", (plan_id,))
        db.execute("UPDATE pullback_plans SET state='closed' WHERE id=?", (plan_id,))
