"""An explicitly initialized, isolated simulated trading ledger."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .output import Refused

APPLICATION_ID = 0x4F4D5042
VERSION = 1
PLAN_SECONDS = 600
MAX_VALUE = 1_000_000_000_000
SYMBOL = re.compile(r'[0-9A-Z]{6}\Z')


class PaperBook:
    """Only databases created by ``create`` are accepted; no broker is called."""

    def __init__(self, path, *, clock=time.time):
        self.path = Path(path).expanduser().absolute()
        self.clock = clock
        with self._connection():
            pass

    @classmethod
    def create(cls, path, *, cash, quotes, holdings=None, clock=time.time):
        path = Path(path).expanduser().absolute()
        holdings = {} if holdings is None else holdings
        cls._whole(cash, allow_zero=True)
        if not isinstance(quotes, dict) or not isinstance(holdings, dict):
            raise Refused('모의 호가 또는 보유 수량이 올바르지 않습니다.', code=2)
        for symbol, quote in quotes.items():
            cls._symbol(symbol)
            if not isinstance(quote, dict) or set(quote) != {'bid', 'ask'}:
                raise Refused('모의 호가는 매수호가와 매도호가가 필요합니다.', code=2)
            cls._whole(quote['bid'])
            cls._whole(quote['ask'])
            if quote['bid'] > quote['ask']:
                raise Refused('매수호가는 매도호가보다 높을 수 없습니다.', code=2)
        for symbol, qty in holdings.items():
            cls._symbol(symbol)
            cls._whole(qty, allow_zero=True)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise Refused('모의 장부가 이미 있습니다. 기존 파일은 변경하지 않았습니다.') from None
        os.close(fd)
        try:
            db = sqlite3.connect(path)
            try:
                db.executescript('''
                    CREATE TABLE account (id INTEGER PRIMARY KEY CHECK(id=1), cash INTEGER NOT NULL CHECK(cash>=0));
                    CREATE TABLE quotes (symbol TEXT PRIMARY KEY, bid INTEGER NOT NULL, ask INTEGER NOT NULL);
                    CREATE TABLE holdings (symbol TEXT PRIMARY KEY, qty INTEGER NOT NULL CHECK(qty>=0));
                    CREATE TABLE plans (id TEXT PRIMARY KEY, actor TEXT NOT NULL, request_id TEXT NOT NULL,
                        request TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL, qty INTEGER NOT NULL,
                        price INTEGER NOT NULL, cash INTEGER NOT NULL, held INTEGER NOT NULL, expires REAL NOT NULL,
                        state TEXT NOT NULL, UNIQUE(actor,request_id));
                    CREATE TABLE fills (plan_id TEXT PRIMARY KEY REFERENCES plans(id), symbol TEXT NOT NULL,
                        side TEXT NOT NULL, qty INTEGER NOT NULL, price INTEGER NOT NULL, time REAL NOT NULL);
                ''')
                with db:
                    db.execute(f'PRAGMA application_id={APPLICATION_ID}')
                    db.execute(f'PRAGMA user_version={VERSION}')
                    db.execute('INSERT INTO account VALUES (1,?)', (cash,))
                    db.executemany('INSERT INTO quotes VALUES (?,?,?)',
                                   [(symbol, quote['bid'], quote['ask']) for symbol, quote in quotes.items()])
                    db.executemany('INSERT INTO holdings VALUES (?,?)', list(holdings.items()))
            finally:
                db.close()
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return cls(path, clock=clock)

    @staticmethod
    def _whole(value, *, allow_zero=False):
        if type(value) is not int or not (0 if allow_zero else 1) <= value <= MAX_VALUE:
            raise Refused('원화 금액과 수량은 유효한 정수여야 합니다.', code=2)

    @staticmethod
    def _symbol(symbol):
        if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
            raise Refused('종목코드는 영문 대문자와 숫자 6자리입니다.', code=2)

    @staticmethod
    def _identity(value):
        if not isinstance(value, str) or not value.strip() or len(value) > 128:
            raise Refused('요청자 또는 요청 ID가 올바르지 않습니다.', code=2)

    @contextmanager
    def _connection(self, *, write=False):
        try:
            db = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=5, isolation_level=None)
        except sqlite3.Error:
            raise Refused('격리 모의 장부를 열 수 없습니다.', code=6) from None
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            app_id = db.execute('PRAGMA application_id').fetchone()[0]
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if app_id != APPLICATION_ID or version != VERSION:
                raise Refused('격리 모의 장부가 아니거나 지원하지 않는 버전입니다.', code=6)
            yield db
            db.commit()
        except sqlite3.Error:
            if db.in_transaction:
                db.rollback()
            raise Refused('격리 모의 장부를 읽거나 저장하지 못했습니다.', code=6) from None
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def _snapshot(self, db, symbol, side):
        quote = db.execute('SELECT bid,ask FROM quotes WHERE symbol=?', (symbol,)).fetchone()
        if quote is None:
            raise Refused('격리 모의 장부에 이 종목의 호가가 없습니다.', code=5)
        cash_row = db.execute('SELECT cash FROM account WHERE id=1').fetchone()
        held_row = db.execute('SELECT qty FROM holdings WHERE symbol=?', (symbol,)).fetchone()
        if cash_row is None:
            raise Refused('격리 모의 장부의 현금을 확인할 수 없습니다.', code=6)
        return cash_row['cash'], held_row['qty'] if held_row else 0, quote['ask' if side == 'BUY' else 'bid']

    def plan(self, actor, request_id, *, symbol, side, qty=None, amount_krw=None, all_shares=False):
        self._identity(actor)
        self._identity(request_id)
        self._symbol(symbol)
        if side not in ('BUY', 'SELL') or type(all_shares) is not bool:
            raise Refused('매수·매도 구분이 올바르지 않습니다.', code=2)
        if sum((qty is not None, amount_krw is not None, all_shares)) != 1 or (all_shares and side != 'SELL'):
            raise Refused('수량, 금액 또는 전량 중 하나를 지정하세요.', code=2)
        if qty is not None:
            self._whole(qty)
        if amount_krw is not None:
            self._whole(amount_krw)
        request = json.dumps({'symbol': symbol, 'side': side, 'qty': qty, 'amount_krw': amount_krw,
                              'all_shares': all_shares}, sort_keys=True)
        with self._connection(write=True) as db:
            prior = db.execute('SELECT * FROM plans WHERE actor=? AND request_id=?', (actor, request_id)).fetchone()
            if prior:
                if prior['request'] != request:
                    raise Refused('이미 사용한 요청 ID입니다.')
                return self._result(db, prior)
            cash, held, price = self._snapshot(db, symbol, side)
            count = held if all_shares else qty if qty is not None else amount_krw // price
            if side == 'SELL' and amount_krw is not None:
                count = min(count, held)
            if count < 1:
                raise Refused('모의 주문 수량이 1주 미만입니다.')
            if side == 'BUY' and count * price > cash:
                raise Refused('모의 현금이 부족합니다.')
            if side == 'SELL' and count > held:
                raise Refused('모의 보유 수량이 부족합니다.')
            plan_id = uuid.uuid4().hex
            db.execute('INSERT INTO plans VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                       (plan_id, actor, request_id, request, symbol, side, count, price, cash, held,
                        self.clock() + PLAN_SECONDS, 'planned'))
            return self._result(db, db.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone())

    def approve(self, actor, plan_id):
        self._identity(actor)
        self._identity(plan_id)
        with self._connection(write=True) as db:
            row = db.execute('SELECT * FROM plans WHERE id=? AND actor=?', (plan_id, actor)).fetchone()
            if row is None:
                raise Refused('해당 모의 계획을 찾을 수 없습니다.', code=5)
            if row['state'] == 'filled':
                return self._result(db, row)
            if row['state'] != 'planned':
                raise Refused('승인할 수 없는 모의 계획 상태입니다.', code=5)
            if self.clock() >= row['expires']:
                raise Refused('모의 계획이 만료됐습니다.', code=5)
            cash, held, price = self._snapshot(db, row['symbol'], row['side'])
            if (cash, held, price) != (row['cash'], row['held'], row['price']):
                raise Refused('모의 잔고 또는 호가가 바뀌어 다시 계획해야 합니다.', code=5)
            amount = row['qty'] * price
            cash_after = cash - amount if row['side'] == 'BUY' else cash + amount
            held_after = held + row['qty'] if row['side'] == 'BUY' else held - row['qty']
            if not 0 <= cash_after <= MAX_VALUE or not 0 <= held_after <= MAX_VALUE:
                raise Refused('모의 잔고 범위를 초과합니다.')
            db.execute('UPDATE account SET cash=? WHERE id=1', (cash_after,))
            db.execute('INSERT INTO holdings VALUES (?,?) ON CONFLICT(symbol) DO UPDATE SET qty=excluded.qty',
                       (row['symbol'], held_after))
            db.execute('INSERT INTO fills VALUES (?,?,?,?,?,?)',
                       (plan_id, row['symbol'], row['side'], row['qty'], price, self.clock()))
            db.execute("UPDATE plans SET state='filled' WHERE id=?", (plan_id,))
            return self._result(db, db.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone())

    def status(self, actor, plan_id):
        self._identity(actor)
        self._identity(plan_id)
        with self._connection() as db:
            row = db.execute('SELECT * FROM plans WHERE id=? AND actor=?', (plan_id, actor)).fetchone()
            if row is None:
                raise Refused('해당 모의 계획을 찾을 수 없습니다.', code=5)
            return self._result(db, row)

    def snapshot(self, actor):
        self._identity(actor)
        with self._connection() as db:
            cash = db.execute('SELECT cash FROM account WHERE id=1').fetchone()
            if cash is None:
                raise Refused('격리 모의 장부의 현금을 확인할 수 없습니다.', code=6)
            holdings = {row['symbol']: row['qty'] for row in db.execute('SELECT symbol,qty FROM holdings WHERE qty>0')}
            quotes = {row['symbol']: {'bid': row['bid'], 'ask': row['ask']}
                      for row in db.execute('SELECT symbol,bid,ask FROM quotes')}
            return {'mode': 'isolated_simulation', 'cash': cash['cash'], 'holdings': holdings, 'quotes': quotes}

    def _result(self, db, row):
        fill = db.execute('SELECT symbol,side,qty,price,time FROM fills WHERE plan_id=?', (row['id'],)).fetchone()
        if (row['state'] == 'filled') != (fill is not None) or (
                fill is not None and any(fill[key] != row[key] for key in ('symbol', 'side', 'qty', 'price'))):
            raise Refused('모의 계획과 체결 원장이 일치하지 않습니다.', code=6)
        state = 'expired' if row['state'] == 'planned' and self.clock() >= row['expires'] else row['state']
        return {'mode': 'isolated_simulation', 'plan_id': row['id'], 'status': state, 'symbol': row['symbol'],
                'side': row['side'], 'qty': row['qty'], 'price': row['price'], 'expires_at': row['expires'],
                'amount_krw': json.loads(row['request'])['amount_krw'],
                'fill': dict(fill) if fill else None, 'fees_included': False}
