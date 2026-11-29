import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

discord = pytest.importorskip('discord')

from cli_anything.omni_trading.core.chat_live_request import parse_live
from cli_anything.omni_trading.discord_bot import Access, LiveDesk, configure_live, make_client
from .test_discord_chat import interaction


@pytest.mark.parametrize(('text', 'expected'), [
    ('실계좌 1 잔고·보유 조회해줘', ('live-1', None, None)),
    ('live-1 005930 매수 1주 계획', ('live-1', 1, None)),
    ('live-2 005930 매도 10만 원 계획 만들어줘.', ('live-2', None, 100_000)),
])
def test_explicit_live_requests(text, expected):
    got = parse_live(text)
    assert (got.account, got.qty, got.amount_krw) == expected


@pytest.mark.parametrize('text', ['실계좌 잔고', 'live-1 005930 매수 1주 즉시 주문', 'live-1 005930 매수 전량 계획',
                                  'live-1 005930 매수 1.5주 계획'])
def test_ambiguous_live_request_does_not_infer_order(text):
    with pytest.raises(ValueError):
        parse_live(text)


def test_live_authorization_is_explicit_and_narrow():
    access = Access(4, 1, frozenset({2}), frozenset({3}))
    assert configure_live({}, access) is None
    for config in ({'OMNI_DISCORD_LIVE_ACCOUNTS': '20201999999', 'OMNI_DISCORD_LIVE_USER_IDS': '3'},
                   {'OMNI_DISCORD_LIVE_ACCOUNTS': 'live-1'},
                   {'OMNI_DISCORD_LIVE_ACCOUNTS': 'live-1', 'OMNI_DISCORD_LIVE_USER_IDS': '9'}):
        with pytest.raises(ValueError):
            configure_live(config, access)


def test_live_mention_plan_is_private_and_has_no_apply_or_approval_button():
    async def scenario():
        reader = Mock(return_value='전용 실계좌 조회')
        planner = SimpleNamespace(plan=Mock(return_value={'plan_id': '19abcdef', 'status': 'open', 'text': '실계좌 계획'}))
        desk = LiveDesk(frozenset({'live-1'}), frozenset({3}), planner, reader)
        chat = SimpleNamespace(handle=AsyncMock(), approve=AsyncMock())
        client = make_client(Access(4, 1, frozenset({2}), frozenset({3})), chat=chat, live=desk)
        client._connection.user = SimpleNamespace(id=4)
        message = SimpleNamespace(guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=2),
                                  author=SimpleNamespace(id=3, bot=False), mentions=[SimpleNamespace(id=4)],
                                  content='<@4> live-1 005930 매도 1주 계획', id=17, reply=AsyncMock())
        await client.on_message(message)
        planner.plan.assert_called_once_with('1:2:3', '17', 'live-1', '005930', 'sell', qty=1,
                                             amount_krw=None, all_shares=False)
        assert '19abcdef' not in message.reply.call_args.args[0]
        reveal = message.reply.call_args.kwargs['view']
        other = interaction(user=9)
        await reveal.children[0].callback(other)
        assert '19abcdef' not in other.response.send_message.call_args.args[0]
        owner = interaction()
        await reveal.children[0].callback(owner)
        assert 'omni plan show 19abcdef' in owner.response.send_message.call_args.args[0]
        assert owner.response.send_message.call_args.kwargs['ephemeral'] is True
        assert 'view' not in owner.response.send_message.call_args.kwargs
        message.id += 1
        message.content = '<@4> 승인 코드 ABCD2345'
        await client.on_message(message)
        code_view = message.reply.call_args.kwargs['view']
        private = interaction()
        await code_view.children[0].callback(private)
        assert '별도 CLI' in private.response.send_message.call_args.args[0]
        assert 'ABCD2345' not in private.response.send_message.call_args.args[0]
        chat.handle.assert_not_awaited()
        chat.approve.assert_not_awaited()
        denied = await desk.request('1:2:9', '18', parse_live('live-1 잔고'))
        assert '허용된' in denied
        reader.assert_not_called()

    asyncio.run(scenario())
