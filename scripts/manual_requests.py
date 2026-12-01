"""Serialize read-modify-write and claim operations for a manual request file."""
from contextlib import contextmanager
import os
from pathlib import Path

from src import file_lock


@contextmanager
def locked(path):
    path = Path(path)
    folder = path.parent / '.manual-locks'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = folder / (path.name + '.lock')
    fd = os.open(lock_path, os.O_CREAT | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as stream:
        file_lock.lock(stream)
        try:
            yield
        finally:
            file_lock.unlock(stream)


@contextmanager
def live_locked(root, key, *, expected=None):
    """Queue only for the selected, still-connected broker account."""
    import accounts

    registry = Path(root) / 'accounts.json'

    def identity():
        record = accounts.load(registry).get(key)
        if not record or record.get('kind') != 'live' or record.get('invalid') or not record.get('hash'):
            return None
        return record['hash'], record.get('connected_at')

    binding = identity()
    if binding is None or (expected is not None and binding != expected):
        raise ValueError('계좌 연결이 변경되었습니다. 대상 계좌를 다시 확인하세요.')
    with accounts.order_lock(registry, binding[0], blocking=False):
        if identity() != binding:
            raise ValueError('계좌 연결이 변경되었습니다. 대상 계좌를 다시 확인하세요.')
        yield
