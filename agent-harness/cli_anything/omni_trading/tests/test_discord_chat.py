import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

discord = pytest.importorskip('discord')

from cli_anything.omni_trading.discord_bot import Access, make_client


def setup_chat(service=None):
    callbacks = {}
    original = discord.app_commands.CommandTree.add_command

    def add(tree, group, **options):
        callbacks.update({command.name: command.callback for command in group.commands})
        return original(tree, group, **options)

    service = service if service is not None else SimpleNamespace(select=Mock(return_value='Codex 선택됨'),
                              handle=AsyncMock(return_value=SimpleNamespace(text='모의 매수 1주', plan_id='plan-1', private=True)),
                              approve=AsyncMock(return_value=SimpleNamespace(text='모의 체결 완료', plan_id='plan-1', private=True)),
                              status=AsyncMock(return_value=SimpleNamespace(text='모의 체결 확인', plan_id='plan-1', private=True)))
    with patch.object(discord.app_commands.CommandTree, 'add_command', add):
        client = make_client(Access(4, 1, frozenset({2}), frozenset({3})), chat=service)
    client._connection.user = SimpleNamespace(id=4)
    return client, callbacks, service


def interaction(user=3, channel=2):
    return SimpleNamespace(guild_id=1, channel_id=channel, user=SimpleNamespace(id=user, bot=False), id=99,
                           response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                           edit_original_response=AsyncMock())


def test_mention_reply_and_plan_actions_are_private_and_scoped():
    async def scenario():
        client, _, service = setup_chat()
        message = SimpleNamespace(guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=2),
                                  author=SimpleNamespace(id=3, bot=False), mentions=[SimpleNamespace(id=4)],
                                  content='<@4> 삼성전자 1주 매수', id=17, reply=AsyncMock())
        await client.on_message(message)
        await client.on_message(message)
        service.handle.assert_awaited_once_with('1:2:3', '17', '삼성전자 1주 매수')
        message.reply.assert_awaited_once()
        assert '삼성전자' not in message.reply.call_args.args[0]
        reveal = message.reply.call_args.kwargs['view']
        rejected = interaction(user=5)
        await reveal.children[0].callback(rejected)
        assert rejected.response.send_message.call_args.kwargs['ephemeral'] is True
        assert '모의 매수' not in rejected.response.send_message.call_args.args[0]
        accepted = interaction()
        await reveal.children[0].callback(accepted)
        sent = accepted.response.send_message.call_args
        assert sent.kwargs['ephemeral'] is True and sent.args[0] == '모의 매수 1주'
        plan = sent.kwargs['view']
        assert await plan.interaction_check(rejected) is False
        assert await plan.interaction_check(accepted) is True
        await plan.children[0].callback(accepted)
        service.approve.assert_awaited_once_with('1:2:3', 'plan-1')
        await plan.children[1].callback(accepted)
        service.status.assert_awaited_once_with('1:2:3', 'plan-1')
        assert client.intents.guilds and client.intents.guild_messages and not client.intents.message_content

    asyncio.run(scenario())


def test_discord_mention_approval_and_fill_share_one_isolated_ledger(tmp_path):
    from cli_anything.omni_trading.core.chat import Conversation
    from cli_anything.omni_trading.core.chat_paper import PaperBook

    async def scenario():
        paper = PaperBook.create(tmp_path / 'paper.sqlite3', cash=100_000,
                                 quotes={'005930': {'bid': 19_900, 'ask': 20_000}})
        service = Conversation(paper, invoke=lambda *args: {
            'intent': 'plan', 'symbol': '005930', 'side': 'buy', 'qty': 2,
        })
        client, _, _ = setup_chat(service)
        message = SimpleNamespace(guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=2),
                                  author=SimpleNamespace(id=3, bot=False), mentions=[SimpleNamespace(id=4)],
                                  content='<@4> 모의계좌에서 삼성전자 2주 매수 계획', id=17, reply=AsyncMock())
        await client.on_message(message)
        reveal = message.reply.call_args.kwargs['view']
        opened = interaction()
        await reveal.children[0].callback(opened)
        assert '승인 대기' in opened.response.send_message.call_args.args[0]
        plan = opened.response.send_message.call_args.kwargs['view']
        assert paper.snapshot('1:2:3')['holdings'] == {}
        approval = interaction()
        assert await plan.interaction_check(approval)
        await plan.children[0].callback(approval)
        assert '모의 체결 2주' in approval.edit_original_response.call_args.kwargs['content']
        confirmation = interaction()
        await plan.children[1].callback(confirmation)
        assert '모의 체결 2주' in confirmation.edit_original_response.call_args.kwargs['content']
        assert paper.snapshot('1:2:3')['holdings'] == {'005930': 2}
        assert paper.snapshot('1:2:3')['cash'] == 60_000

    asyncio.run(scenario())


def test_mention_uses_same_ask_path_and_replies_directly_for_public_help():
    from cli_anything.omni_trading.core.chat import Conversation

    async def scenario():
        def no_model(*args):
            pytest.fail('Local help should not call a provider')

        service = Conversation(invoke=no_model)
        client, _, _ = setup_chat(service)
        message = SimpleNamespace(guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=2),
                                  author=SimpleNamespace(id=3, bot=False), mentions=[SimpleNamespace(id=4)],
                                  content='<@4>', id=17, reply=AsyncMock())
        await client.on_message(message)
        message.reply.assert_awaited_once()
        assert '@트레이딩봇' in message.reply.call_args.args[0]
        assert 'view' not in message.reply.call_args.kwargs
        assert message.reply.call_args.kwargs['mention_author'] is False

    asyncio.run(scenario())


def test_private_read_reply_omits_view_when_there_is_no_plan():
    async def scenario():
        client, _, service = setup_chat()
        service.handle.return_value = SimpleNamespace(text='격리 모의 잔고', plan_id=None, private=True)
        message = SimpleNamespace(guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=2),
                                  author=SimpleNamespace(id=3, bot=False), mentions=[SimpleNamespace(id=4)],
                                  content='<@4> 잔고', id=18, reply=AsyncMock())
        await client.on_message(message)
        view = message.reply.call_args.kwargs['view']
        opened = interaction()
        await view.children[0].callback(opened)
        sent = opened.response.send_message.call_args
        assert sent.args == ('격리 모의 잔고',) and sent.kwargs['ephemeral'] is True
        assert 'view' not in sent.kwargs

    asyncio.run(scenario())


def test_simulated_slash_holdings_reflect_approval_on_next_read(tmp_path):
    from cli_anything.omni_trading.core.chat_paper import PaperBook
    from cli_anything.omni_trading.discord_bot import configure_chat

    async def scenario():
        path = tmp_path / 'paper.sqlite3'
        book = PaperBook.create(path, cash=100_000, quotes={'005930': {'bid': 19_900, 'ask': 20_000}})
        reads, chat = configure_chat({'OMNI_DISCORD_CHAT_MODE': 'simulation', 'OMNI_DISCORD_CHAT_SIM_DB': str(path)})
        now = [100.0]
        reads.clock = lambda: now[0]
        first = await reads.request('positions', 3)
        assert '005930' not in first
        plan = book.plan('1:2:3', 'test', symbol='005930', side='BUY', qty=2)
        assert '모의 체결 2주' in (await chat.approve('1:2:3', plan['plan_id'])).text
        now[0] += 3
        latest = reads.request('positions', 3)
        result = latest if isinstance(latest, str) else await latest
        assert '005930 2주' in result and '60,000원' in result

    asyncio.run(scenario())


def test_wrong_context_and_bot_messages_do_not_reach_agent():
    async def scenario():
        client, _, service = setup_chat()
        message = SimpleNamespace(guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=8),
                                  author=SimpleNamespace(id=3, bot=False), mentions=[SimpleNamespace(id=4)],
                                  content='<@4> 질문', id=17, reply=AsyncMock())
        await client.on_message(message)
        message.channel.id = 2
        message.author.bot = True
        await client.on_message(message)
        message.author.bot = False
        message.mentions = []
        await client.on_message(message)
        service.handle.assert_not_awaited()
        message.reply.assert_not_awaited()

    asyncio.run(scenario())


def test_slash_model_and_ask_use_same_actor_with_private_results():
    async def scenario():
        _, commands, service = setup_chat()
        owner = interaction()
        await commands['model'](owner, SimpleNamespace(value='antigravity'))
        service.select.assert_called_once_with('1:2:3', 'antigravity')
        assert owner.response.send_message.call_args.kwargs['ephemeral'] is True
        owner = interaction()
        await commands['ask'](owner, '모의 매수 1주')
        service.handle.assert_awaited_once_with('1:2:3', '99', '모의 매수 1주')
        assert owner.response.defer.call_args.kwargs['ephemeral'] is True
        assert owner.edit_original_response.call_args.kwargs['view'] is not None
        other = interaction(user=5)
        await commands['ask'](other, '모의 매수 1주')
        assert other.response.send_message.call_args.kwargs['ephemeral'] is True
        assert service.handle.await_count == 1

    asyncio.run(scenario())
