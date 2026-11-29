"""Guild-scoped Discord adapter for Omni records and isolated paper chat."""
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime

from .core.channel_reads import CHANNEL_READS
from .core.chat_live_request import ACCOUNT as LIVE_ACCOUNT, LIVE_MENTION, LiveRequest, parse_live, trade_request
from .core.output import KST, OmniError, clean

LOG = logging.getLogger('discord.omni')
CACHE_SECONDS = 15
USER_INTERVAL = 2
MAX_READS = 2
FAILURE = '저장 기록을 읽지 못했습니다.'
SAFE_ENV = ('HOME', 'USERPROFILE', 'PATH', 'SYSTEMROOT', 'OMNI_REPO', 'VIBE_TRADING_HOME', 'PYTHONPATH')


@dataclass(frozen=True)
class Access:
    application: int
    guild: int
    channels: frozenset[int]
    users: frozenset[int]

    @classmethod
    def from_env(cls, env):
        def ids(name, single=False):
            values = [item.strip() for item in (env.get(name) or '').split(',')]
            if any(not v.isascii() or not v.isdecimal() or len(v) > 20 or not 0 < int(v) < 2**64 for v in values):
                raise ValueError(f'{name}에 Discord ID를 지정하세요.')
            if single and len(values) != 1:
                raise ValueError(f'{name}에는 Discord ID 한 개가 필요합니다.')
            return int(values[0]) if single else frozenset(map(int, values))

        return cls(ids('OMNI_DISCORD_APPLICATION_ID', True), ids('OMNI_DISCORD_GUILD_ID', True),
                   ids('OMNI_DISCORD_CHANNEL_IDS'), ids('OMNI_DISCORD_USER_IDS'))

    def permits(self, guild, channel, user, bot):
        return not bot and guild == self.guild and channel in self.channels and user in self.users


def cli_read(name, symbol=None):
    args = CHANNEL_READS[name].argv
    if name == 'jev' and symbol is not None:
        if not re.fullmatch(r'[0-9A-Z]{6}', symbol):
            return '종목코드는 6자리입니다.'
        args = ('jev', 'explain', '--symbol', symbol, '--limit', '3')
    env = {key: os.environ[key] for key in SAFE_ENV if key in os.environ}
    env.update(PYTHONUTF8='1', VIBE_TRADING_ENV_FILE=os.devnull)
    try:
        proc = subprocess.run([sys.executable, '-m', 'cli_anything.omni_trading', '--json', *args],
                              stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=12, check=False)
        answer = json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        LOG.warning('Omni %s 조회 실패 (%s)', name, type(exc).__name__)
        return FAILURE
    if not isinstance(answer, dict) or proc.returncode or answer.get('ok') is not True:
        if isinstance(answer, dict) and answer.get('code') == 5:
            return '저장된 기록이 없거나 유효 시간이 지났습니다.'
        return FAILURE
    data = answer.get('data')
    return format_read(name, data) if isinstance(data, dict) else FAILURE


def format_read(name, data):
    def won(value):
        return f'{value:,.0f}원' if type(value) in (int, float) else '기록 없음'

    def stamp(value):
        if isinstance(value, str):
            try:
                if len(value) == 10:
                    return date.fromisoformat(value).isoformat()
                observed = datetime.fromisoformat(value)
                if observed.tzinfo is not None:
                    return observed.astimezone(KST).isoformat(sep=' ', timespec='minutes')
                return observed.isoformat(sep=' ', timespec='minutes') + ' (시간대 미기록)'
            except ValueError:
                pass
        return '시각 미기록'

    if name == 'status':
        lines = [f'{engine} · {"켜짐" if enabled else "꺼짐"}' for engine, enabled in (data.get('engines') or {}).items()
                 if engine in ('jev', 'vibe') and type(enabled) is bool]
        lines.extend(f'{label} · {"예" if data[key] else "아니요"}' for key, label in
                     [('halt', 'HALT'), ('buy_paused', '신규 매수 중단')] if type(data.get(key)) is bool)
    elif name == 'balance':
        lines = [f"{row.get('account_key')} · {row.get('구분')} · {won(row.get('총자산'))} · {stamp(row.get('observed_at'))}"
                 for row in data.get('balances', [])[:10] if row.get('account_type') in ('paper', 'live')]
    elif name == 'positions':
        lines = [f"{code} · {row.get('rsdl_qty', '미확인')}주" for code, row in list((data.get('holdings') or {}).items())[:10]]
        lines.append(f"모의 현금 · {won(data.get('cash'))} · {stamp(data.get('time'))}")
        if not data.get('holdings'):
            lines.append('저장 기록에 보유 종목이 없습니다.')
    elif name == 'jev':
        lines = [f"{stamp(row.get('time'))} · {row.get('symbol') or row.get('choice') or '종목 미기록'} · "
                 f"{row.get('reason') or ('통과' if row.get('permitted') is True else '판단 기록')}"
                 for row in data.get('events', [])[:5]]
        if 'decisions' in data:
            lines = [f"{data.get('symbol')} · {data.get('day')} 저장 판단 {data.get('count', 0)}건"]
            for decision in data['decisions'][:3]:
                events = [event for cycle in decision.get('cycles', []) for event in cycle.get('events', [])]
                reasons = list(dict.fromkeys(event['reason'] for event in events if isinstance(event.get('reason'), str)))
                note = ' · '.join(reasons[:3]) or '차단 사유 미기록'
                if not decision.get('cycles'):
                    note = '회차 연결 기록 없음'
                lines.append(f"{stamp(decision.get('time'))} · {note}")
    else:
        lines = [f"{row.get('kind', '리포트')} · {row.get('key', '')}" for row in data.get('reports', [])[:10]]
    body = '\n'.join(str(line).replace('`', 'ˋ')[:160] for line in lines) or '표시할 저장 기록이 없습니다.'
    return f'**{CHANNEL_READS[name].label}**\n```\n{body[:1800]}\n```'


class Reads:
    def __init__(self, read=cli_read, clock=time.monotonic, *, cache_seconds=CACHE_SECONDS):
        self.read = read
        self.clock = clock
        self.cache_seconds = cache_seconds
        self.cache = {}
        self.pending = {}
        self.last_by_user = {}

    def request(self, name, user, symbol=None):
        now = self.clock()
        if now - self.last_by_user.get(user, -USER_INTERVAL) < USER_INTERVAL:
            return '조회가 너무 잦습니다. 잠시 뒤 다시 요청하세요.'
        self.last_by_user[user] = now
        key = (name, symbol) if self.cache_seconds else object()
        if key in self.cache and self.cache[key][0] > now:
            return self.cache[key][1]
        if key not in self.pending:
            if len(self.pending) >= MAX_READS:
                return '다른 조회를 처리 중입니다. 잠시 뒤 다시 요청하세요.'
            self.pending[key] = asyncio.create_task(self._fetch(key, name, symbol))
        return asyncio.shield(self.pending[key])

    async def _fetch(self, key, name, symbol):
        try:
            result = await asyncio.to_thread(self.read, name, symbol) if symbol else await asyncio.to_thread(self.read, name)
            if self.cache_seconds:
                self.cache.pop(key, None)
                self.cache[key] = (self.clock() + self.cache_seconds, result)
                if len(self.cache) > 32:
                    self.cache.pop(next(iter(self.cache)))
            return result
        finally:
            self.pending.pop(key, None)


class LiveDesk:
    def __init__(self, accounts, users, planner, reader, clock=time.monotonic):
        self.accounts = accounts
        self.users = users
        self.planner = planner
        def read(_, account):
            try:
                return reader(account)
            except (ValueError, OmniError) as exc:
                return clean(str(exc))

        self.reads = Reads(read=read, clock=clock)
        self.clock = clock
        self.plan_task = None
        self.next_plan = float('-inf')
        self.last_plan = {}

    async def request(self, actor, request_id, order):
        user = int(actor.rsplit(':', 1)[-1])
        if user not in self.users or order.account not in self.accounts:
            return '이 사용자에게 허용된 실계좌가 아닙니다.'
        if order.side is None:
            result = self.reads.request('live-balance', user, order.account)
            return result if isinstance(result, str) else await result
        if self.plan_task is not None or self.clock() < self.next_plan:
            return '다른 실계좌 계획을 확인 중입니다. 잠시 뒤 다시 요청하세요.'
        self.next_plan = self.clock() + 2
        self.plan_task = asyncio.create_task(self._plan(actor, request_id, order))
        return await asyncio.shield(self.plan_task)

    async def _plan(self, actor, request_id, order):
        try:
            result = await asyncio.to_thread(self.planner.plan, actor, request_id, order.account, order.symbol,
                                             order.side.lower(), qty=order.qty, amount_krw=order.amount_krw,
                                             all_shares=order.all_shares)
            plan_id = result['plan_id']
            self.last_plan[actor] = plan_id
            return result['text'] + f'\n별도 터미널에서 `omni plan show {plan_id}`로 확인하세요.'
        finally:
            self.plan_task = None


def make_client(access, reads=None, chat=None, live=None):
    import discord
    from discord import app_commands

    reads = Reads() if reads is None else reads
    guild = discord.Object(id=access.guild)
    mentions = discord.AllowedMentions.none()
    handled = {}

    class Client(discord.Client):
        async def setup_hook(self):
            if self.application_id != access.application:
                raise RuntimeError('봇 토큰과 지정한 애플리케이션이 다릅니다.')
            synced = await tree.sync(guild=guild)
            LOG.info('지정 서버에 Discord 명령 %d개 그룹 등록', len(synced))

        async def on_ready(self):
            LOG.info('트레이딩봇 연결 완료')

        async def on_message(self, message):
            if chat is None or self.user is None or not message.guild or not access.permits(
                    message.guild.id, message.channel.id, message.author.id, message.author.bot):
                return
            if not any(user.id == self.user.id for user in message.mentions):
                return
            text = message.content.replace(f'<@{self.user.id}>', '').replace(f'<@!{self.user.id}>', '').strip()
            if message.id in handled:
                return
            handled[message.id] = None
            if len(handled) > 256:
                handled.pop(next(iter(handled)))
            owner = actor(message.guild.id, message.channel.id, message.author.id)
            result = await run_chat(owner, str(message.id), text or '도움말')
            if result is None or (not result.private and not result.plan_id):
                await message.reply(message_text(result), mention_author=False, allowed_mentions=mentions)
                return
            await message.reply('답변은 요청자만 확인할 수 있습니다.', view=Reveal(owner, result),
                                mention_author=False, allowed_mentions=mentions)

    intents = discord.Intents.none()
    if chat is not None:
        intents.guilds = True
        intents.guild_messages = True
    client = Client(intents=intents, allowed_mentions=mentions)
    tree = app_commands.CommandTree(client)
    group = app_commands.Group(name='omni', description='트레이딩봇 저장 기록 조회')

    def actor(guild_id, channel_id, user_id):
        return f'{guild_id}:{channel_id}:{user_id}'

    def allowed(interaction, owner=None):
        return (access.permits(interaction.guild_id, interaction.channel_id, interaction.user.id, interaction.user.bot)
                and (owner is None or actor(interaction.guild_id, interaction.channel_id, interaction.user.id) == owner))

    def message_text(result):
        return (result.text if result is not None else '대화를 처리하지 못했습니다. 잠시 뒤 다시 시도하세요.')[:1900]

    async def run_chat(owner, request_id, text):
        try:
            if live is not None:
                from .core.approval import ALPHABET
                from .core.chat import ChatReply, APPROVE_WORDS
                approval_code = text.strip()
                if (re.search(r'승인\s*코드|--code\b', text, re.I)
                        or (len(approval_code) == 8 and all(char in ALPHABET for char in approval_code.upper())
                            and (approval_code.isupper() or owner in live.last_plan))):
                    return ChatReply('승인 코드는 Discord에 입력하지 말고 별도 CLI 절차에서 사용하세요.')
                if LIVE_MENTION.search(text):
                    try:
                        request = parse_live(text)
                    except ValueError as exc:
                        return ChatReply(str(exc))
                    return ChatReply(await run_live(owner, request_id, request))
                if owner in live.last_plan and re.sub(r'[\s?!.,]+', '', text) in APPROVE_WORDS:
                    return ChatReply(f'실계좌 계획 `{live.last_plan[owner]}`은 기존 별도 CLI 승인 절차를 사용합니다.')
            response = await chat.handle(owner, request_id, text)
            if live is not None and response.plan_id:
                live.last_plan.pop(owner, None)
            return response
        except Exception as exc:
            LOG.warning('대화 처리 실패 (%s)', type(exc).__name__)
            return None

    async def run_live(owner, request_id, order):
        try:
            return await live.request(owner, request_id, order)
        except (ValueError, OmniError) as exc:
            return clean(str(exc))
        except Exception as exc:
            LOG.warning('실계좌 조회 또는 계획 실패 (%s)', type(exc).__name__)
            return '실계좌 조회 또는 계획을 확인하지 못했습니다.'

    class PlanView(discord.ui.View):
        def __init__(self, owner, plan_id):
            super().__init__(timeout=600)
            self.owner, self.plan_id = owner, plan_id

        async def interaction_check(self, interaction):
            if allowed(interaction, self.owner):
                return True
            await interaction.response.send_message('이 계획을 요청한 사용자만 사용할 수 있습니다.', ephemeral=True)
            return False

        @discord.ui.button(label='모의 계획 승인', style=discord.ButtonStyle.primary)
        async def approve_plan(self, interaction, button):
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                result = await chat.approve(self.owner, self.plan_id)
                text = message_text(result)
            except Exception as exc:
                LOG.warning('모의 계획 승인 실패 (%s)', type(exc).__name__)
                text = '모의 계획을 승인하지 못했습니다. 상태를 확인하세요.'
            await interaction.edit_original_response(content=text, view=self, allowed_mentions=mentions)

        @discord.ui.button(label='모의 체결 확인', style=discord.ButtonStyle.secondary)
        async def check_plan(self, interaction, button):
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                result = await chat.status(self.owner, self.plan_id)
                text = message_text(result)
            except Exception as exc:
                LOG.warning('모의 체결 확인 실패 (%s)', type(exc).__name__)
                text = '모의 체결 상태를 확인하지 못했습니다.'
            await interaction.edit_original_response(content=text, view=self, allowed_mentions=mentions)

    def plan_view(owner, result):
        return PlanView(owner, result.plan_id) if result is not None and result.plan_id else None

    class Reveal(discord.ui.View):
        def __init__(self, owner, result):
            super().__init__(timeout=600)
            self.owner, self.result = owner, result

        @discord.ui.button(label='답변 확인', style=discord.ButtonStyle.secondary)
        async def reveal(self, interaction, button):
            if not allowed(interaction, self.owner):
                await interaction.response.send_message('요청자만 답변을 확인할 수 있습니다.', ephemeral=True)
                return
            view = plan_view(self.owner, self.result)
            options = {'view': view} if view is not None else {}
            await interaction.response.send_message(message_text(self.result), ephemeral=True,
                                                    allowed_mentions=mentions, **options)

    if chat is not None:
        @group.command(name='model', description='대화에 사용할 AI 에이전트를 선택합니다')
        @app_commands.choices(provider=[
            app_commands.Choice(name='Codex', value='codex'),
            app_commands.Choice(name='Claude', value='claude'),
            app_commands.Choice(name='Antigravity', value='antigravity'),
        ])
        async def select_model(interaction: discord.Interaction, provider: app_commands.Choice[str]):
            if not allowed(interaction):
                await interaction.response.send_message('허용된 채널과 사용자만 사용할 수 있습니다.', ephemeral=True)
                return
            try:
                text = chat.select(actor(interaction.guild_id, interaction.channel_id, interaction.user.id), provider.value)
            except Exception as exc:
                LOG.warning('AI 선택 실패 (%s)', type(exc).__name__)
                text = 'AI 에이전트를 선택하지 못했습니다.'
            await interaction.response.send_message(text[:1900], ephemeral=True, allowed_mentions=mentions)

        @group.command(name='ask', description='트레이딩봇에게 질문하거나 모의 매매를 요청합니다')
        async def ask(interaction: discord.Interaction, question: str):
            if not allowed(interaction):
                await interaction.response.send_message('허용된 채널과 사용자만 사용할 수 있습니다.', ephemeral=True)
                return
            owner = actor(interaction.guild_id, interaction.channel_id, interaction.user.id)
            await interaction.response.defer(ephemeral=True, thinking=True)
            result = await run_chat(owner, str(interaction.id), question)
            await interaction.edit_original_response(content=message_text(result), view=plan_view(owner, result),
                                                     allowed_mentions=mentions)

    if live is not None:
        async def live_command(interaction, order):
            if not allowed(interaction):
                await interaction.response.send_message('허용된 채널과 사용자만 사용할 수 있습니다.', ephemeral=True)
                return
            owner = actor(interaction.guild_id, interaction.channel_id, interaction.user.id)
            await interaction.response.defer(ephemeral=True, thinking=True)
            text = await run_live(owner, str(interaction.id), order)
            await interaction.edit_original_response(content=text[:1900], allowed_mentions=mentions)

        @group.command(name='live-balance', description='허용된 NH 실계좌 잔고 및 보유 조회')
        async def live_balance(interaction: discord.Interaction, account: str):
            await live_command(interaction, LiveRequest(account.strip().lower()))

        @group.command(name='live-plan', description='실계좌 매매 계획 생성, 별도 승인 필요')
        @app_commands.choices(side=[app_commands.Choice(name='매수', value='BUY'), app_commands.Choice(name='매도', value='SELL')])
        async def live_plan(interaction: discord.Interaction, account: str, symbol: str, side: app_commands.Choice[str], size: str):
            try:
                order = trade_request(account, symbol, side.value, size)
            except ValueError as exc:
                await interaction.response.send_message(str(exc), ephemeral=True, allowed_mentions=mentions)
                return
            await live_command(interaction, order)

    def handler(name):
        async def invoke(interaction: discord.Interaction):
            if not access.permits(interaction.guild_id, interaction.channel_id, interaction.user.id, interaction.user.bot):
                await interaction.response.send_message('허용된 채널과 사용자만 사용할 수 있습니다.', ephemeral=True)
                return
            request = reads.request(name, interaction.user.id)
            if isinstance(request, str):
                await interaction.response.send_message(request, ephemeral=True, allowed_mentions=mentions)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                result = await request
            except Exception as exc:
                LOG.warning('Omni %s 응답 실패 (%s)', name, type(exc).__name__)
                result = FAILURE
            await interaction.edit_original_response(content=result, allowed_mentions=mentions)

        return invoke

    for name, spec in CHANNEL_READS.items():
        group.add_command(app_commands.Command(name=name, description=spec.label, callback=handler(name)))
    tree.add_command(group, guild=guild)
    return client


def configure_chat(config):
    mode = config.get('OMNI_DISCORD_CHAT_MODE') or 'off'
    if mode == 'off':
        return Reads(), None
    if mode not in ('read', 'simulation'):
        raise ValueError('OMNI_DISCORD_CHAT_MODE는 off, read, simulation 중 하나입니다.')
    from functools import partial
    from .core.chat import Conversation, paper_read
    from .core.chat_paper import PaperBook

    paper = None
    if mode == 'simulation':
        path = config.get('OMNI_DISCORD_CHAT_SIM_DB')
        if not path:
            raise ValueError('격리 모의 SQLite 경로를 OMNI_DISCORD_CHAT_SIM_DB에 설정하세요.')
        paper = PaperBook(path)
    reads = Reads(read=partial(paper_read, paper, 'slash-read'), cache_seconds=0) if paper is not None else Reads()

    async def read(actor, topic, symbol=None):
        result = reads.request(topic, int(actor.rsplit(':', 1)[-1]), symbol)
        return result if isinstance(result, str) else await result

    return reads, Conversation(paper=paper, read=read, provider=config.get('OMNI_DISCORD_CHAT_PROVIDER') or 'codex')


def configure_live(config, access):
    raw = (config.get('OMNI_DISCORD_LIVE_ACCOUNTS') or '').strip()
    if not raw:
        return None
    accounts = frozenset(key.strip() for key in raw.split(','))
    if not all(LIVE_ACCOUNT.fullmatch(key) for key in accounts):
        raise ValueError('OMNI_DISCORD_LIVE_ACCOUNTS에는 계좌 별칭만 입력하세요.')
    users = frozenset(int(user.strip()) for user in (config.get('OMNI_DISCORD_LIVE_USER_IDS') or '').split(',')
                      if user.strip())
    if not users or not users <= access.users:
        raise ValueError('OMNI_DISCORD_LIVE_USER_IDS는 Discord 사용 허용 목록의 일부여야 합니다.')
    from .core.chat_live import LiveAccess
    from .core.chat_live_read import read_live

    return LiveDesk(accounts, users, LiveAccess(accounts), read_live)


def main():
    try:
        from dotenv import dotenv_values
        from .utils import omni_backend

        omni_backend.load()
        from local_env import ENV

        config = {**dotenv_values(ENV, interpolate=False), **os.environ}
        access = Access.from_env(config)
        token = (config.get('OMNI_DISCORD_TOKEN') or '').strip()
        if not token:
            raise ValueError('.env에 OMNI_DISCORD_TOKEN을 설정하세요.')
        reads, chat = configure_chat(config)
        client = make_client(access, reads, chat, configure_live(config, access))
    except (ValueError, OSError, ModuleNotFoundError, OmniError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    client.run(token)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
