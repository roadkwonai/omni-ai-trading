import asyncio
import json
import subprocess
from threading import Event

import pytest
from click.testing import CliRunner

from cli_anything.omni_trading import discord_bot as bot
from cli_anything.omni_trading.omni_trading_cli import cli


def test_access_requires_server_and_channel_and_user():
    env = dict(OMNI_DISCORD_APPLICATION_ID='4', OMNI_DISCORD_GUILD_ID='1',
               OMNI_DISCORD_CHANNEL_IDS='2', OMNI_DISCORD_USER_IDS='3, 7')
    access = bot.Access.from_env(env)
    assert access.permits(1, 2, 3, False)
    for request in ((None, 2, 3, False), (9, 2, 3, False), (1, 9, 3, False), (1, 2, 9, False), (1, 2, 3, True)):
        assert not access.permits(*request)
    with pytest.raises(ValueError, match='USER_IDS'):
        bot.Access.from_env({**env, 'OMNI_DISCORD_USER_IDS': ''})


def test_read_uses_fixed_args_and_drops_credentials(monkeypatch):
    monkeypatch.setenv('OMNI_DISCORD_TOKEN', 'discard')
    monkeypatch.setenv('JEV_API_KEY', 'discard')

    def run(args, **opts):
        assert args[-6:] == ['jev', 'events', '--event', 'v2_entry_gate', '--limit', '5']
        assert not ({'OMNI_DISCORD_TOKEN', 'JEV_API_KEY'} & opts['env'].keys())
        assert opts['timeout'] == 12
        data = {'ok': True, 'data': {'events': [{'time': '2026-11-27T13:00:00+09:00', 'symbol': '005930',
                                                  'permitted': False, 'reason': '시장 차단'}], 'raw': 'discard'}}
        return subprocess.CompletedProcess(args, 0, json.dumps(data).encode())

    monkeypatch.setattr(bot.subprocess, 'run', run)
    output = bot.cli_read('jev')
    assert '005930' in output and '시장 차단' in output and 'discard' not in output


def test_reads_share_running_work_cache_and_throttle():
    async def scenario():
        release = Event()
        calls = []
        now = [100.0]

        def read(name):
            calls.append(name)
            assert release.wait(2)
            return name

        service = bot.Reads(read, lambda: now[0])
        one = service.request('balance', 1)
        two = service.request('balance', 2)
        assert '잦습니다' in service.request('balance', 1)
        release.set()
        assert await asyncio.gather(one, two) == ['balance', 'balance']
        assert service.request('balance', 3) == 'balance'
        assert calls == ['balance']
        now[0] += bot.CACHE_SECONDS + 1
        assert await service.request('balance', 1) == 'balance'
        assert calls == ['balance', 'balance']

    asyncio.run(scenario())


def test_third_distinct_read_gets_busy_without_queuing():
    async def scenario():
        release = Event()
        calls = []

        def read(name):
            calls.append(name)
            assert release.wait(2)
            return name

        service = bot.Reads(read)
        tasks = [service.request(name, user) for user, name in enumerate(('status', 'balance'))]
        try:
            assert '처리 중' in service.request('jev', 3)
        finally:
            release.set()
        assert await asyncio.gather(*tasks) == ['status', 'balance']
        assert set(calls) == {'status', 'balance'}

    asyncio.run(scenario())


def test_discord_registers_only_the_catalog_in_the_configured_guild():
    discord = pytest.importorskip('discord')
    from unittest.mock import patch

    registered = []
    original = discord.app_commands.CommandTree.add_command

    def add(tree, group, **options):
        if isinstance(group, discord.app_commands.Group):
            registered.append((options['guild'].id, group.name, {cmd.name for cmd in group.commands}))
        return original(tree, group, **options)

    with patch.object(discord.app_commands.CommandTree, 'add_command', add):
        client = bot.make_client(bot.Access(4, 1, frozenset({2}), frozenset({3})))
    assert not client.intents.message_content
    assert registered == [(1, 'omni', set(bot.CHANNEL_READS))]


def test_burst_answers_once_and_never_starts_another_read():
    discord = pytest.importorskip('discord')
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    callbacks = {}
    original = discord.app_commands.CommandTree.add_command

    def add(tree, group, **options):
        callbacks.update({cmd.name: cmd.callback for cmd in group.commands})
        return original(tree, group, **options)

    def interaction(user):
        return SimpleNamespace(guild_id=1, channel_id=2, user=SimpleNamespace(id=user, bot=False),
                               response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                               edit_original_response=AsyncMock())

    calls = []

    def read(name):
        calls.append(name)
        return 'result'

    async def scenario():
        with patch.object(discord.app_commands.CommandTree, 'add_command', add):
            bot.make_client(bot.Access(4, 1, frozenset({2}), frozenset({3})), bot.Reads(read, lambda: 100.0))
        accepted, limited, denied = (interaction(user) for user in (3, 3, 9))
        for item in (accepted, limited, denied):
            await callbacks['status'](item)
        assert accepted.response.defer.await_count == accepted.edit_original_response.await_count == 1
        for item in (limited, denied):
            assert item.response.send_message.await_count == 1
            assert item.response.send_message.call_args.kwargs['ephemeral'] is True
            assert item.response.defer.await_count == item.edit_original_response.await_count == 0
        assert calls == ['status']

    asyncio.run(scenario())


def test_balance_dates_keep_day_precision_and_offsets_render_in_seoul():
    rows = [{'account_type': 'paper', 'account_key': 'longterm-virtual', '구분': '가상',
             '총자산': 1, 'observed_at': '2026-11-27'},
            {'account_type': 'live', 'account_key': 'live-1', '구분': '실계좌',
             '총자산': 2, 'observed_at': '2026-11-27T01:05:00+00:00'}]
    body = bot.format_read('balance', {'balances': rows})
    assert '2026-11-27 00:00' not in body
    assert '2026-11-27 10:05+09:00' in body


def test_cli_discovery_and_local_doctor(home):
    result = CliRunner().invoke(cli, ['--json', 'capabilities'])
    catalog = json.loads(result.output)['data']
    assert result.exit_code == 0 and catalog['schema_version'] == 1
    assert set(catalog['channel_reads']) == set(bot.CHANNEL_READS)
    assert all('trade' not in spec['argv'] for spec in catalog['channel_reads'].values())
    result = CliRunner().invoke(cli, ['--json', 'doctor'])
    data = json.loads(result.output)['data']
    assert result.exit_code == 0 and data['records']['accounts.json']
    assert str(home) not in result.output
