"""One calculation for the daily journal's dashboard table and publishable summary."""
from __future__ import annotations

from dataclasses import dataclass
import math
import re

from journal_template import DAY
from report_figures import table_rows

VERSION = 1
VERSION_FIELD = '_journal_trade_summary_version'
PUBLIC_BOOKS = {'paper': '모의 (Jev)', 'longterm': '장기투자 (가상)', 'vibe': 'vibe (가상)'}
TITLE = '### 종목별 체결 요약 · 모의·가상'
HEADER = ('종목', '장부', '매수 / 매도', '매수 평균', '매도 평균', '실현손익', '손익 미확인')
NOTE = '_수량 가중 평균가 · 실현손익은 확인된 매도 체결 · 수수료·세금 미반영. 계좌 잔고와 실계좌 결과는 대시보드 일지에서 확인합니다._'
BEGIN = '<!-- journal-trades:v1 -->'
END = '<!-- /journal-trades -->'
_BLOCK = re.compile(rf'^{re.escape(BEGIN)}[ \t]*\n(.*?)^{re.escape(END)}[ \t]*$(?:\n)?', re.M | re.S)
_SECTION = re.compile(rf'^## {re.escape(dict(DAY)["charts"])}[ \t]*$', re.M)
_CODE = re.compile(r'[A-Z0-9][A-Z0-9._-]{0,15}')
_WON = re.compile(r'[+\-]\d{1,3}(?:,\d{3})*원')


@dataclass(frozen=True, slots=True)
class TradeRow:
    book: str
    label: str
    symbol: str
    buys: int
    sells: int
    buy_price: float | None
    sell_price: float | None
    realized: int | None
    missing: int


def _numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def _average(fills):
    relevant = [f for f in fills if _numeric(f.get('qty')) and f['qty'] > 0 and _numeric(f.get('price'))]
    quantity = sum(f['qty'] for f in relevant)
    return sum(f['qty'] * f['price'] for f in relevant) / quantity if quantity else None


def trade_rows(record, *, public=False):
    grouped = {}
    books = record.get('books') or {}
    for book, entry in books.items():
        if public and book not in PUBLIC_BOOKS:
            continue
        for fill in entry.get('fills') or ():
            if fill.get('side') not in {'BUY', 'SELL'}:
                continue
            symbol = str(fill.get('symbol') or '')
            if not symbol or (public and not _CODE.fullmatch(symbol)):
                continue
            grouped.setdefault(symbol, {}).setdefault(book, []).append(fill)
    rows = []
    for symbol, members in grouped.items():
        for book, fills in members.items():
            buys, sells = ([fill for fill in fills if fill['side'] == side] for side in ('BUY', 'SELL'))
            known = [fill['pnl'] for fill in sells if _numeric(fill.get('pnl'))]
            label = PUBLIC_BOOKS[book] if public else books[book].get('label') or book
            rows.append(TradeRow(book, label, symbol, len(buys), len(sells), _average(buys), _average(sells),
                                 round(sum(known)) if known else None, len(sells) - len(known)))
    return tuple(rows)


def total(rows):
    rows = tuple(rows)
    known = [row.realized for row in rows if row.realized is not None]
    missing = sum(row.missing for row in rows)
    return (sum(known) if known or not missing else None), missing


def totals(record):
    return totals_for_rows(trade_rows(record))


def totals_for_rows(rows):
    return (total(rows), total(row for row in rows if row.book.startswith('live-')),
            total(row for row in rows if not row.book.startswith('live-')))


def _money(value, signed=False):
    return '—' if value is None else f"{value:{'+' if signed else ''},.0f}원"


def _total_line(amount, missing):
    return f"**모의·가상 실현손익 합계** {_money(amount, signed=True)}" + (f' · 손익 미확인 {missing}건 제외' if missing else '')


def _markdown_row(cells):
    return '| ' + ' | '.join(cells) + ' |'


def _body(rows):
    lines = [TITLE, '']
    if rows:
        lines += [_markdown_row(HEADER), _markdown_row(['---'] * len(HEADER))]
        lines += [_markdown_row([r.symbol, r.label, f'{r.buys} / {r.sells}', _money(r.buy_price), _money(r.sell_price),
                                 _money(r.realized, signed=True), str(r.missing)]) for r in rows]
    else:
        lines.append('_이날 공개 범위에 해당하는 모의·가상 체결 기록이 없습니다._')
    return '\n'.join([*lines, '', _total_line(*total(rows)), '', NOTE, ''])


def install(text, record):
    """Replace any prior machine block with the checked snapshot from the saved day's record."""
    plain = without_table(text)
    heading = _SECTION.search(plain)
    if heading is None:
        return text
    block = f'{BEGIN}\n{_body(trade_rows(record, public=True))}{END}\n'
    return plain[:heading.end()] + '\n\n' + block + '\n' + plain[heading.end():].lstrip('\n')


def without_table(text):
    return _BLOCK.sub('', text)


def without_markers(text):
    return re.sub(rf'(?m)^(?:{re.escape(BEGIN)}|{re.escape(END)})[ \t]*\n?', '', text)


def check(text, *, required=False):
    blocks = tuple(_BLOCK.finditer(text))
    if not required and BEGIN not in text and END not in text:
        return []
    if len(blocks) != 1 or text.count(BEGIN) != 1 or text.count(END) != 1:
        return ['종목별 체결 요약 블록이 없거나 중복됐습니다.']
    if required and '총 실현손익 (표 전체)' in text:
        return ['실계좌가 섞인 표 전체 합계는 공개용 매매일지에 넣을 수 없습니다.']
    block = blocks[0]
    heading = _SECTION.search(text)
    if heading is None or block.start() <= heading.start() or re.search(r'^## ', text[heading.end():block.start()], re.M):
        return ['체결 요약은 종목별 차트로 본 매매 절에 있어야 합니다.']
    body = block[1]
    tables = tuple(table_rows(body))
    if not tables:
        return [] if body == _body(()) else ['빈 체결 요약 형식이 템플릿과 다릅니다.']
    if len(tables) != 1 or tuple(tables[0][0]) != HEADER:
        return ['종목별 체결 요약 표의 열이 템플릿과 다릅니다.']
    amounts, missing = [], 0
    for symbol, book, counts, buy, sell, profit, unavailable in tables[0][1]:
        if (not _CODE.fullmatch(symbol) or book not in PUBLIC_BOOKS.values() or not re.fullmatch(r'\d+ / \d+', counts)
                or not all(value == '—' or re.fullmatch(r'\d{1,3}(?:,\d{3})*원', value) for value in (buy, sell))
                or (profit != '—' and not _WON.fullmatch(profit)) or not unavailable.isdecimal()):
            return ['체결 요약의 종목·장부·수치가 공개용 템플릿과 다릅니다.']
        if profit != '—':
            amounts.append(int(profit[:-1].replace(',', '')))
        missing += int(unavailable)
    expected = _total_line(sum(amounts) if amounts or not missing else None, missing)
    if expected not in body.splitlines():
        return ['모의·가상 실현손익 합계가 종목별 표와 일치하지 않습니다.']
    expected_body = '\n'.join([TITLE, '', _markdown_row(HEADER), _markdown_row(['---'] * len(HEADER)),
                               *(_markdown_row(row) for row in tables[0][1]), '', expected, '', NOTE, ''])
    return [] if body == expected_body else ['체결 요약 블록에 템플릿 밖의 내용이 있습니다.']
