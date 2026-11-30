"""격리 모의 원장. 주문과 체결은 이 SQLite 파일에서만 처리한다."""
from __future__ import annotations

from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import sqlite3

from profit_fade import EARLY_TRIGGERS
from profit_ladder import Action, Policy, Position, apply_fill, decide

APPLICATION_ID = 0x504C4144


def _encode(value):
    return json.dumps(asdict(value), ensure_ascii=False, allow_nan=False, sort_keys=True)


class PaperBook:
    def __init__(self, path):
        path = Path(path)
        if path.exists():
            with sqlite3.connect(f'{path.absolute().as_uri()}?mode=ro', uri=True) as check:
                if check.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
                    raise ValueError('not an isolated profit ladder ledger')
        else:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        self.db = sqlite3.connect(path, timeout=5, isolation_level=None)
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute(f'PRAGMA application_id={APPLICATION_ID}')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS positions (id TEXT PRIMARY KEY, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY, position_id TEXT NOT NULL REFERENCES positions(id),
                action TEXT NOT NULL, quantity INTEGER NOT NULL,
                filled INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL);
            CREATE UNIQUE INDEX IF NOT EXISTS one_pending_order
                ON orders(position_id) WHERE status='pending';
            CREATE TABLE IF NOT EXISTS fills (
                id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
                quantity INTEGER NOT NULL, price REAL NOT NULL);
        ''')

    def close(self):
        self.db.close()

    def _transaction(self, fn):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            result = fn()
            self.db.execute('COMMIT')
            return result
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def open(self, position_id, position):
        if not position_id:
            raise ValueError('position id required')
        def save():
            self.db.execute('INSERT INTO positions VALUES (?,?)', (position_id, _encode(position)))
        self._transaction(save)

    def position(self, position_id):
        row = self.db.execute('SELECT state FROM positions WHERE id=?', (position_id,)).fetchone()
        if row is None:
            raise KeyError(position_id)
        return Position(**json.loads(row[0]))

    def pending(self, position_id):
        row = self.db.execute(
            "SELECT id, action, quantity-filled FROM orders WHERE position_id=? AND status='pending'",
            (position_id,)).fetchone()
        return {'id': row[0], 'action': Action(**json.loads(row[1])), 'remaining': row[2]} if row else None

    def _evaluate(self, position_id, position, policy, tick, *, pending_early_trim=False):
        snapshot = asdict(policy)
        if position.policy_snapshot is not None and Policy(**position.policy_snapshot) != policy:
            raise ValueError('policy changed for an open position')
        position.policy_snapshot = snapshot
        if not pending_early_trim and position.early_trim_filled == 0:
            position.early_trim_goal = 0
            position.early_trim_reason = None
        action = decide(position, policy, tick)
        if pending_early_trim and action and action.reason in ('stop', 'trailing', 'profit_protection', 'flatten', 'cap'):
            position.terminal_reason = action.reason
        state = _encode(position)
        self.db.execute('UPDATE positions SET state=?1 WHERE id=?2 AND state<>?1', (state, position_id))
        return action

    def _review_pending(self, position_id, position, pending, policy, tick):
        reason = pending['action'].reason
        early = reason in EARLY_TRIGGERS
        if reason == 'cap_trim' or early:
            action = self._evaluate(position_id, position, policy, tick, pending_early_trim=early)
            if (early and position.terminal_reason) or (not early and action and action.reason != 'cap_trim'):
                return {**pending, 'cancel_reason': position.terminal_reason if early else action.reason}
        return pending

    def evaluate(self, position_id, policy, tick):
        def run():
            position = self.position(position_id)
            pending = self.pending(position_id)
            if pending:
                return self._review_pending(position_id, position, pending, policy, tick)['action']
            return self._evaluate(position_id, position, policy, tick)
        return self._transaction(run)

    def _submit(self, position_id, order_id, action):
        if not order_id or action.side not in ('BUY', 'SELL') or type(action.quantity) is not int or action.quantity <= 0:
            raise ValueError('invalid order')
        encoded = _encode(action)
        position = self.position(position_id)
        existing = self.db.execute('SELECT position_id, action FROM orders WHERE id=?', (order_id,)).fetchone()
        if existing:
            if existing != (position_id, encoded):
                raise ValueError('order id conflict')
            return False
        if self.pending(position_id):
            raise ValueError('order already pending')
        if action.side == 'SELL' and action.quantity > position.quantity:
            raise ValueError('sell quantity exceeds holding')
        self.db.execute('INSERT INTO orders(id,position_id,action,quantity,status) VALUES(?,?,?,?,?)',
                        (order_id, position_id, encoded, action.quantity, 'pending'))
        return True

    def submit(self, position_id, order_id, action):
        return self._transaction(lambda: self._submit(position_id, order_id, action))

    def evaluate_and_submit(self, position_id, order_id, policy, tick):
        def run():
            position = self.position(position_id)
            pending = self.pending(position_id)
            if pending:
                return self._review_pending(position_id, position, pending, policy, tick)
            action = self._evaluate(position_id, position, policy, tick)
            if action is None:
                return None
            if not self._submit(position_id, order_id, action):
                raise ValueError('order id already finished')
            return {'id': order_id, 'action': action, 'remaining': action.quantity}
        return self._transaction(run)

    def fill(self, position_id, order_id, fill_id, quantity, price):
        if not fill_id or type(quantity) is not int or quantity <= 0 or type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
            raise ValueError('invalid fill')
        def run():
            previous = self.db.execute('SELECT order_id,quantity,price FROM fills WHERE id=?', (fill_id,)).fetchone()
            if previous:
                if previous != (order_id, quantity, price):
                    raise ValueError('fill id conflict')
                order = self.db.execute('SELECT position_id FROM orders WHERE id=?', (order_id,)).fetchone()
                if not order or order[0] != position_id:
                    raise ValueError('position mismatch')
                return False
            row = self.db.execute('SELECT position_id,action,quantity,filled,status FROM orders WHERE id=?', (order_id,)).fetchone()
            if not row or row[0] != position_id or row[4] != 'pending' or quantity > row[2] - row[3]:
                raise ValueError('order unavailable or overfilled')
            position = self.position(position_id)
            apply_fill(position, Action(**json.loads(row[1])), quantity, price)
            filled = row[3] + quantity
            self.db.execute('INSERT INTO fills VALUES(?,?,?,?)', (fill_id, order_id, quantity, price))
            self.db.execute('UPDATE positions SET state=? WHERE id=?', (_encode(position), position_id))
            self.db.execute('UPDATE orders SET filled=?,status=? WHERE id=?',
                            (filled, 'filled' if filled == row[2] else 'pending', order_id))
            return True
        return self._transaction(run)

    def cancel(self, position_id, order_id):
        def run():
            row = self.db.execute('SELECT position_id,status,action FROM orders WHERE id=?', (order_id,)).fetchone()
            if not row or row[0] != position_id:
                raise ValueError('order not found')
            if row[1] != 'pending':
                return False
            self.db.execute("UPDATE orders SET status='cancelled' WHERE id=?", (order_id,))
            action = Action(**json.loads(row[2]))
            if action.reason in EARLY_TRIGGERS:
                position = self.position(position_id)
                if position.early_trim_filled == 0 and position.early_trim_reason == action.reason:
                    position.early_trim_goal = 0
                    position.early_trim_reason = None
                    self.db.execute('UPDATE positions SET state=? WHERE id=?', (_encode(position), position_id))
            return True
        return self._transaction(run)
