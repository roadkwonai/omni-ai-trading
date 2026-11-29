"""Discord conversation routing. Models can describe an intent, never approve it."""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime
import re
import time

from .channel_reads import CHANNEL_READS
from .chat_providers import PROVIDERS, ProviderError, ask
from .output import KST, OmniError, clean

SYSTEM = (
    '당신은 한국어 트레이딩 대화 도우미입니다. 계좌 데이터가 없으면 꾸며내지 마세요. '
    '사용자의 명시적 매수·매도 요청만 plan으로 분류하세요. 조언·조건부 질문은 answer입니다. '
    '종목코드와 수량 또는 원화 금액이 필요합니다. 애매하면 answer로 물으세요. '
    '금액 단위 만 원은 원으로 변환하세요. 매도 전량은 all_shares=true입니다. '
    '잔고·보유·상태·Jev·리포트 조회는 read와 topic, 최근 계획 상태 확인은 status입니다. 종목별 Jev 조회는 symbol도 지정하세요. '
    '계획 승인과 실행 권한은 없습니다. 확인되지 않은 주문을 접수·체결됐다고 답하지 마세요. '
    '응답은 reply,intent,topic,symbol,side,qty,amount_krw,all_shares JSON 객체 하나입니다. '
    'intent는 answer/read/plan/status, side는 buy/sell이며 사용하지 않는 값은 null, all_shares는 false입니다.'
)
CODE = re.compile(r'[0-9A-Z]{6}\Z')
LIVE_WORDS = re.compile(r'실계좌|실주문|실거래|\blive-\d+\b', re.I)
SENSITIVE = re.compile(r'(?:\d{3}-\d{2}-\d{6}|[A-Za-z0-9_-]{22,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{15,}|\b(?:sk|ghp)[-_][A-Za-z0-9_-]{16,})')
DIRECT_READS = {'잔고': 'balance', '보유종목': 'positions', '보유': 'positions', '상태': 'status',
                'jev': 'jev', '리포트': 'report'}
APPROVE_WORDS = {'승인', '승인해줘', '그계획승인하고싶어', '그계획승인해줘'}
ORDER_STATUS = {'체결확인', '체결됐어', '아까주문체결됐어', '주문상태'}
PUBLIC_HELP = {'도움말', '사용법', '안녕', '안녕하세요', '트레이딩가능해', '트레이딩가능해요'}
PLAN_STATUS = re.compile(r'계획\s+([a-f0-9]{32})\s+상태')


@dataclass(frozen=True)
class ChatReply:
    text: str
    plan_id: str | None = None
    private: bool = True


@dataclass
class Dialogue:
    provider: str
    history: deque = field(default_factory=lambda: deque(maxlen=6))
    plan_id: str | None = None
    symbol: str | None = None
    next_turn: float = float('-inf')


def order_fields(result):
    symbol, side = result.get('symbol'), result.get('side')
    qty, amount, full = result.get('qty'), result.get('amount_krw'), result.get('all_shares', False)
    if (not isinstance(symbol, str) or not CODE.fullmatch(symbol) or side not in ('buy', 'sell')
            or type(full) is not bool or sum((qty is not None, amount is not None, full)) != 1
            or (full and side != 'sell')
            or any(type(value) is not int or not 0 < value <= cap for value, cap in
                   ((qty, 100_000), (amount, 100_000_000)) if value is not None)):
        return None
    return {'symbol': symbol, 'side': side.upper(), 'qty': qty, 'amount_krw': amount, 'all_shares': full}


class Conversation:
    def __init__(self, paper=None, *, read=None, provider='codex', invoke=ask, clock=time.monotonic):
        if provider not in PROVIDERS:
            raise ValueError('지원하지 않는 에이전트입니다.')
        self.paper = paper
        self.read = read
        self.provider = provider
        self.invoke = invoke
        self.clock = clock
        self.dialogues = OrderedDict()
        self.replies = OrderedDict()
        self.active = set()
        self.local_active = set()
        self.cooldown = {}

    def dialogue(self, actor):
        state = self.dialogues.get(actor)
        if state is None:
            state = self.dialogues[actor] = Dialogue(self.provider)
        self.dialogues.move_to_end(actor)
        if len(self.dialogues) > 128:
            self.dialogues.popitem(last=False)
        return state

    def select(self, actor, provider):
        state = self.dialogue(actor)
        if provider not in PROVIDERS:
            return f'현재 에이전트 {PROVIDERS[state.provider]} · 선택 가능 Codex, Claude, Antigravity'
        if actor in self.active:
            return '현재 응답이 끝난 뒤 에이전트를 변경하세요.'
        state.provider = provider
        return f'이 대화의 에이전트를 {PROVIDERS[provider]}로 설정했습니다.'

    async def handle(self, actor, request_id, text):
        key = (actor, request_id)
        if key in self.replies:
            return self.replies[key]
        text = text.strip()
        if not text or len(text) > 1200:
            return ChatReply('질문을 1~1,200자로 입력해 주세요.', private=True)
        if SENSITIVE.search(text) or clean(text) != text:
            return ChatReply('계좌번호나 인증값 없이 다시 질문해 주세요.', private=True)
        words = re.sub(r'[\s?!.,]+', '', text).lower()
        local = words in PUBLIC_HELP or words in APPROVE_WORDS or words in ORDER_STATUS or words in DIRECT_READS or bool(PLAN_STATUS.fullmatch(text))
        running = len(self.local_active) if local else len(self.active) - len(self.local_active)
        if actor in self.active or running >= 2:
            return ChatReply('다른 질문을 처리 중입니다. 잠시 뒤 다시 보내 주세요.', private=True)
        state = self.dialogue(actor)
        now = self.clock()
        if state.next_turn > now:
            return ChatReply('질문 간격이 짧습니다. 잠시 뒤 다시 보내 주세요.', private=True)
        state.next_turn = now + 2
        self.active.add(actor)
        if local:
            self.local_active.add(actor)
        task = asyncio.create_task(self._finish(actor, request_id, text, words, state, key))
        return await asyncio.shield(task)

    async def _finish(self, actor, request_id, text, words, state, key):
        try:
            reply = await self._turn(actor, request_id, text, words, state)
            self.replies[key] = reply
            if len(self.replies) > 256:
                self.replies.popitem(last=False)
            return reply
        finally:
            self.active.remove(actor)
            self.local_active.discard(actor)

    async def _turn(self, actor, request_id, text, words, state):
        if words in PUBLIC_HELP:
            help_text = '안녕하세요. `@트레이딩봇` 뒤에 질문을 적으면 바로 대화할 수 있어요. 예를 들어 `@트레이딩봇 잔고`라고 입력해 보세요.'
            if self.paper is not None:
                help_text += ' 이 채널에서는 격리 모의계좌의 매매 계획도 만들 수 있어요.'
            return ChatReply(help_text, private=False)
        if words in APPROVE_WORDS:
            return (ChatReply('표시된 모의 계획의 상세를 확인하고 승인 버튼을 눌러 주세요.', state.plan_id, True)
                    if state.plan_id else ChatReply('이 대화에 승인할 모의 계획이 없습니다.', private=True))
        if words in ORDER_STATUS:
            return await self.status(actor, state.plan_id)
        if match := PLAN_STATUS.fullmatch(text):
            return await self.status(actor, match[1])
        if topic := DIRECT_READS.get(words):
            return await self._read(actor, topic)
        provider = state.provider
        if self.cooldown.get(provider, 0) > self.clock():
            return ChatReply(f'{PROVIDERS[provider]} 호출 제한 대기 중입니다. 로컬 조회는 사용할 수 있습니다.', private=True)
        payload = {'task': SYSTEM, 'history': list(state.history),
                   'context': {'has_plan': bool(state.plan_id), 'last_symbol': state.symbol}, 'message': text}
        try:
            result = await asyncio.to_thread(self.invoke, provider, payload)
        except ProviderError as exc:
            if getattr(exc, 'retryable', False) or getattr(exc, 'retry_after', None):
                self.cooldown[provider] = self.clock() + max(15, getattr(exc, 'retry_after', None) or 60)
            return ChatReply(str(exc), private=True)
        if not isinstance(result, dict):
            return ChatReply('에이전트 답변을 해석하지 못했습니다.', private=True)
        intent = result.get('intent')
        topic = result.get('topic')
        if intent == 'read' and isinstance(topic, str) and topic in CHANNEL_READS:
            symbol = result.get('symbol')
            symbol = symbol if topic == 'jev' and isinstance(symbol, str) and CODE.fullmatch(symbol) else None
            if symbol:
                state.symbol = symbol
            return await self._read(actor, topic, symbol)
        if intent == 'status':
            return await self.status(actor, state.plan_id)
        if intent == 'plan':
            if self.paper is None:
                return ChatReply('이 환경은 대화와 조회를 지원합니다. 매매 계획은 격리 모의 환경에서 지원합니다.', private=True)
            if LIVE_WORDS.search(text):
                return ChatReply('격리 모의계좌만 지원합니다. 모의 요청이라면 계좌를 명시해 다시 말씀해 주세요.', private=True)
            fields = order_fields(result)
            if fields is None:
                prompt = '종목코드와 수량·금액·전량 중 하나를 명확히 알려주세요.'
                remember(state, text, prompt)
                return ChatReply(prompt, private=True)
            try:
                plan = await asyncio.to_thread(self.paper.plan, actor, request_id, **fields)
            except (ValueError, OmniError) as exc:
                return ChatReply(str(exc), private=True)
            state.plan_id = plan['plan_id']
            state.symbol = plan['symbol']
            return self._plan_reply(plan)
        message = result.get('reply')
        if intent != 'answer' or not isinstance(message, str) or not message.strip():
            return ChatReply('에이전트 답변 형식이 올바르지 않습니다.', private=True)
        message = clean(SENSITIVE.sub('[가림]', message.strip()))[:1300]
        remember(state, text, message)
        return ChatReply(message, private=True)

    async def _read(self, actor, topic, symbol=None):
        if self.paper is not None:
            if topic not in ('status', 'balance', 'positions'):
                return ChatReply('격리 모의 환경에는 해당 운영 자료가 연결되어 있지 않습니다.', private=True)
            return ChatReply(await asyncio.to_thread(paper_read, self.paper, actor, topic), private=True)
        if self.read is None:
            return ChatReply('조회 자료를 연결하지 못했습니다.', private=True)
        return ChatReply(await self.read(actor, topic, symbol), private=True)

    async def approve(self, actor, plan_id):
        if self.paper is None or not plan_id:
            return ChatReply('승인할 격리 모의 계획이 없습니다.', private=True)
        return await self._book(self.paper.approve, actor, plan_id)

    async def status(self, actor, plan_id):
        if self.paper is None or not plan_id:
            return ChatReply('이 대화에 조회할 격리 모의 계획이 없습니다.', private=True)
        return await self._book(self.paper.status, actor, plan_id)

    async def _book(self, action, actor, plan_id):
        try:
            return self._plan_reply(await asyncio.to_thread(action, actor, plan_id))
        except (ValueError, OmniError) as exc:
            return ChatReply(str(exc), private=True)

    @staticmethod
    def _plan_reply(plan):
        status = {'planned': '승인 대기', 'filled': '모의 체결', 'expired': '만료'}.get(plan['status'], plan['status'])
        side = '매수' if plan['side'] == 'BUY' else '매도'
        expire = datetime.fromtimestamp(plan['expires_at'], KST).strftime('%m/%d %H:%M:%S KST')
        lines = ['격리 모의 · 실계좌 미러 없음', f"계획 {plan['plan_id']} · {status}",
                 f"{plan['symbol']} {side} {plan['qty']:,}주 · 기준 호가 {plan['price']:,}원 · 합계 {plan['qty'] * plan['price']:,}원"]
        if plan.get('amount_krw') is not None:
            lines.append(f"요청 금액 {plan['amount_krw']:,}원")
        if plan['status'] == 'planned':
            lines.append(f'유효기간 {expire}')
        if fill := plan['fill']:
            at = datetime.fromtimestamp(fill['time'], KST).strftime('%m/%d %H:%M:%S KST')
            lines.append(f"모의 체결 {fill['qty']:,}주 · {fill['price']:,}원 · {at} · 비용 미반영")
        return ChatReply('\n'.join(lines), plan['plan_id'] if plan['status'] == 'planned' else None, True)


def remember(state, question, answer):
    state.history.extend(({'role': 'user', 'content': question}, {'role': 'assistant', 'content': answer}))


def paper_read(paper, actor, topic):
    if topic not in ('status', 'balance', 'positions'):
        return '격리 모의 환경에는 해당 운영 자료가 연결되어 있지 않습니다.'
    data = paper.snapshot(actor)
    rows = ['격리 모의 · 실계좌 미러 없음', f"현금 {data['cash']:,}원"]
    rows += [f'{code} {qty:,}주' for code, qty in list(data['holdings'].items())[:15]]
    return '\n'.join(rows)
