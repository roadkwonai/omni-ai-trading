"""Operator pause for new KODEX 인버스 purchases; existing positions can still exit."""
from src.config.paths import get_runtime_root

KODEX_INVERSE = '114800'


def pause_path():
    return get_runtime_root() / 'nhplug' / 'PAUSE_BUY_114800'


def buy_paused(symbol):
    return symbol == KODEX_INVERSE and pause_path().exists()
