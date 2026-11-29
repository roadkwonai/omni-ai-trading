import asyncio
import sqlite3
import threading

import pytest

from cli_anything.omni_trading.core.chat import Conversation, ProviderError
from cli_anything.omni_trading.core.chat_paper import PaperBook
from cli_anything.omni_trading.discord_bot import configure_chat


def test_conversation_uses_selected_model_and_explicit_approval(tmp_path):
    async def scenario():
        path = tmp_path / 'isolated.sqlite3'
        paper = PaperBook.create(path, cash=1_000_000, quotes={'005930': {'bid': 69_900, 'ask': 70_000}})
        config = {'OMNI_DISCORD_CHAT_MODE': 'simulation', 'OMNI_DISCORD_CHAT_SIM_DB': str(path)}
        reads, chat = configure_chat(config)
        now, calls = [100.0], []
        chat.clock = lambda: now[0]

        def provider(name, payload):
            calls.append((name, payload))
            return {'intent': 'plan', 'symbol': '005930', 'side': 'buy', 'qty': None, 'amount_krw': 140_000}

        chat.invoke = provider
        owner = '1:2:3'
        assert 'Claude' in chat.select(owner, 'claude')
        draft = await chat.handle(owner, '17', '모의계좌에서 삼성전자 14만 원 매수 계획 잡아줘')
        assert draft.plan_id and draft.private and '승인 대기' in draft.text and '2주' in draft.text
        assert paper.snapshot(owner)['holdings'] == {}
        assert (await chat.handle(owner, '17', '같은 이벤트')).plan_id == draft.plan_id
        assert [name for name, _ in calls] == ['claude']
        assert '찾을 수 없' in (await chat.approve('1:2:4', draft.plan_id)).text
        now[0] += 3
        assert (await chat.handle(owner, '18', '승인해줘')).plan_id == draft.plan_id
        assert paper.snapshot(owner)['holdings'] == {}
        approvals = await asyncio.gather(chat.approve(owner, draft.plan_id), chat.approve(owner, draft.plan_id))
        assert all('모의 체결 2주' in item.text for item in approvals)
        now[0] += 3
        assert '모의 체결 2주' in (await chat.handle(owner, '19', '아까 주문 체결됐어?')).text
        assert '격리 모의' in await reads.request('positions', 3)
        assert paper.snapshot(owner)['cash'] == 860_000
        assert paper.snapshot(owner)['holdings'] == {'005930': 2}
        with sqlite3.connect(path) as db:
            assert db.execute('SELECT COUNT(*) FROM plans').fetchone()[0] == 1
            assert db.execute('SELECT COUNT(*) FROM fills').fetchone()[0] == 1
        assert list(tmp_path.iterdir()) == [path]

    asyncio.run(scenario())


def test_cooldown_is_per_provider_and_local_reads_continue():
    async def scenario():
        calls, now = [], [10.0]

        def ask(provider, payload):
            calls.append(provider)
            if provider == 'codex':
                raise ProviderError('제공처 호출 제한', retryable=True)
            return {'intent': 'answer', 'reply': '안녕하세요'}

        async def read(actor, topic, symbol):
            return '저장된 잔고'

        service = Conversation(invoke=ask, clock=lambda: now[0], read=read)
        assert '호출 제한' in (await service.handle('a', '1', '질문')).text
        now[0] += 2
        assert '대기 중' in (await service.handle('a', '2', '질문')).text
        now[0] += 2
        assert '저장된 잔고' in (await service.handle('a', '3', '잔고')).text
        assert 'Antigravity' in service.select('a', 'antigravity')
        now[0] += 2
        assert '안녕하세요' in (await service.handle('a', '4', '질문')).text
        assert calls == ['codex', 'antigravity']

    asyncio.run(scenario())


def test_invalid_model_output_and_live_request_cannot_create_plan(tmp_path):
    async def scenario():
        paper = PaperBook.create(tmp_path / 'paper.sqlite3', cash=10_000, quotes={'005930': {'bid': 900, 'ask': 1_000}})
        now = [10.0]
        service = Conversation(paper, clock=lambda: now[0], invoke=lambda *args: {
            'intent': 'plan', 'symbol': '005930', 'side': 'buy', 'qty': 1})
        assert (await service.handle('1', 'a', '실계좌에서 삼성전자 1주 매수')).plan_id is None
        service.invoke = lambda *args: {'intent': 'approve', 'plan_id': 'anything'}
        now[0] += 2
        assert '형식' in (await service.handle('1', 'b', '무엇이 보이니')).text
        assert paper.snapshot('1')['holdings'] == {}

    asyncio.run(scenario())


@pytest.mark.parametrize('prefix', ['답변에 ', '가' * 1280])
def test_configured_secrets_do_not_reach_or_leave_the_provider(monkeypatch, prefix):
    from cli_anything.omni_trading.core import output

    async def scenario():
        secret = 'configured-private-key-123456789'
        monkeypatch.setattr(output, 'secrets', lambda: (secret,))
        calls = []
        now = [10.0]

        def provider(name, payload):
            calls.append(payload)
            return {'intent': 'answer', 'reply': f'{prefix}{secret} 포함'}

        service = Conversation(invoke=provider, clock=lambda: now[0])
        rejected = await service.handle('actor', '1', f'이 인증값 {secret} 확인해줘')
        assert '인증' in rejected.text and not calls
        now[0] += 2
        answer = await service.handle('actor', '2', '안부를 알려줘')
        assert 'configured-private' not in answer.text
        assert 'configured-private' not in repr(service.dialogue('actor').history)

    asyncio.run(scenario())


def test_cancelled_discord_request_keeps_provider_slot_until_worker_finishes():
    async def scenario():
        started, release = threading.Event(), threading.Event()
        calls = []
        now = [10.0]

        def provider(name, payload):
            calls.append(payload['message'])
            started.set()
            assert release.wait(5)
            return {'intent': 'answer', 'reply': '완료'}

        service = Conversation(invoke=provider, clock=lambda: now[0])
        request = asyncio.create_task(service.handle('actor', '1', '첫 질문'))
        assert await asyncio.to_thread(started.wait, 2)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        now[0] += 3
        try:
            blocked = await service.handle('actor', '2', '두 번째 질문')
            assert '처리 중' in blocked.text
            assert calls == ['첫 질문']
        finally:
            release.set()
        for _ in range(100):
            if 'actor' not in service.active:
                break
            await asyncio.sleep(0.01)
        assert 'actor' not in service.active
        assert (await service.handle('actor', '1', '첫 질문')).text == '완료'
        assert calls == ['첫 질문']

    asyncio.run(scenario())


def test_provider_concurrency_does_not_block_other_users_local_reads():
    async def scenario():
        release = threading.Event()
        started = threading.Barrier(3)

        def provider(name, payload):
            started.wait(3)
            assert release.wait(3)
            return {'intent': 'answer', 'reply': '완료'}

        async def read(actor, topic, symbol):
            return '저장된 잔고'

        service = Conversation(invoke=provider, read=read)
        tasks = [asyncio.create_task(service.handle(actor, '1', '자연어 질문')) for actor in ('a', 'b')]
        try:
            await asyncio.to_thread(started.wait, 3)
            local = await service.handle('c', '2', '잔고')
            assert local.text == '저장된 잔고'
            busy = await service.handle('d', '3', '세 번째 질문')
            assert '처리 중' in busy.text
        finally:
            release.set()
            await asyncio.gather(*tasks)

    asyncio.run(scenario())
