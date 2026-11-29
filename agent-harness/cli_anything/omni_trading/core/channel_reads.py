"""Stored-record commands available to chat adapters."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ChannelRead:
    argv: tuple[str, ...]
    label: str


CHANNEL_READS = {
    'status': ChannelRead(('status', 'all'), '실행기와 계좌 상태'),
    'balance': ChannelRead(('status', 'balance'), '계좌별 저장 잔고'),
    'positions': ChannelRead(('jev', 'positions'), 'Jev 모의 보유'),
    'jev': ChannelRead(('jev', 'events', '--event', 'v2_entry_gate', '--limit', '5'), '최근 Jev 진입 판단'),
    'report': ChannelRead(('report', 'list', '--limit', '10'), '저장된 리포트 목록'),
}
