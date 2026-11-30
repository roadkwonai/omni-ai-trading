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
