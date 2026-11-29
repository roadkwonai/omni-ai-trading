"""Parse explicit Discord live-account requests without exposing them to a model."""
from dataclasses import dataclass
import re


ACCOUNT = re.compile(r'live-[1-9][0-9]{0,2}\Z')
LIVE_MENTION = re.compile(r'실\s*(?:계좌|주문|거래)|\blive\s*-\s*[0-9]+\b', re.I)
_ACCOUNT = r'(?:live-|실계좌\s*)([1-9][0-9]{0,2})'
_READ = re.compile(rf'{_ACCOUNT}\s+(?:잔고(?:[·/ ]+보유)?|보유(?:\s*종목)?)(?:\s*(?:조회(?:해\s*줘)?|보여\s*줘|확인(?:해\s*줘)?))?', re.I)
_PLAN = re.compile(
    rf'{_ACCOUNT}\s+(?:종목코드\s*)?([A-Z0-9]{{6}})\s+(추가\s*매수|매수|매도)\s+(.+?)\s+계획(?:\s*(?:잡아\s*줘|만들어\s*줘|생성(?:해\s*줘)?))?', re.I,
)
_SIZE = re.compile(r'(\d{1,10}|\d{1,3}(?:,\d{3}){1,3})\s*(주|만\s*원|원)\Z')
HELP = ('실계좌 별칭을 명시하세요. `live-1 잔고` 또는 `live-1 005930 매수 1주 계획`으로 요청할 수 있습니다. '
        '승인 코드 입력과 요청 적용은 별도 CLI 절차를 사용합니다.')


@dataclass(frozen=True)
class LiveRequest:
    account: str
    symbol: str | None = None
    side: str | None = None
    qty: int | None = None
    amount_krw: int | None = None
    all_shares: bool = False


def trade_request(account, symbol, side, size):
    account, symbol = account.strip().lower(), symbol.strip().upper()
    if not ACCOUNT.fullmatch(account) or not re.fullmatch(r'[A-Z0-9]{6}', symbol) or side not in ('BUY', 'SELL'):
        raise ValueError(HELP)
    size = size.strip()
    if size == '전량' and side == 'SELL':
        return LiveRequest(account, symbol, side, all_shares=True)
    match = _SIZE.fullmatch(size)
    if not match:
        raise ValueError('`1주`, `10만원`, `100,000원`, 매도 `전량`처럼 단위를 명시하세요.')
    value = int(match[1].replace(',', ''))
    unit = match[2]
    if value < 1:
        raise ValueError('수량 또는 금액은 1 이상이어야 합니다.')
    if unit == '주':
        return LiveRequest(account, symbol, side, qty=value)
    return LiveRequest(account, symbol, side, amount_krw=value * (10_000 if unit.startswith('만') else 1))


def parse_live(text):
    text = text.strip().rstrip('.?!').rstrip()
    if match := _READ.fullmatch(text):
        return LiveRequest(f'live-{match[1]}')
    if match := _PLAN.fullmatch(text):
        return trade_request(f'live-{match[1]}', match[2], 'SELL' if match[3] == '매도' else 'BUY', match[4])
    raise ValueError(HELP)
