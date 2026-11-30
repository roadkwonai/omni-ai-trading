"""Nonblocking, process-wide Jev HTTP request exclusion."""
from __future__ import annotations

from contextlib import contextmanager
from email.utils import parsedate_to_datetime
import math
from pathlib import Path
import random
import time
from urllib.error import HTTPError

from src import file_lock

LOCK = Path.home() / '.vibe-trading/nhplug/jev-regular-request.lock'


class JevRequestBusy(ValueError):
    """The current model judgment is unavailable while another request holds the lock."""


class JevProviderCooldown(JevRequestBusy):
    """No HTTP request was sent during the provider's backoff window."""


def _provider_window(path, error=None):
    with path.with_name('jev-provider-window.lock').open('a+b') as state:
        file_lock.lock(state, blocking=False)
        state.seek(0)
        raw = state.read(128).split()
        try:
            until, streak = float(raw[0]), int(raw[1])
            if not math.isfinite(until) or not 0 <= streak <= 6:
                raise ValueError
        except (IndexError, ValueError):
            until, streak = 0.0, 0
        now = time.time()
        if error is None:
            if now < until:
                raise JevProviderCooldown('Jev provider cooldown')
            return
        streak = min(streak + 1, 6) if now < until + 60 else 1
        retry = (error.headers or {}).get('Retry-After', '')
        try:
            delay = float(retry)
        except (TypeError, ValueError):
            try:
                stamp = parsedate_to_datetime(retry)
                delay = stamp.timestamp() - now if stamp.tzinfo else 0
            except (AttributeError, TypeError, ValueError, OverflowError):
                delay = 0
        if not math.isfinite(delay) or delay <= 0:
            delay = min(60, 2 ** streak) + random.random()
        state.seek(0)
        state.truncate()
        state.write(f'{max(until, now + delay)} {streak}'.encode('ascii'))


@contextmanager
def regular_request(path=None):
    """Hold an exclusive lock for one complete HTTP request, or fail closed immediately."""
    handle = None
    try:
        path = Path(path or LOCK)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = path.open('a', encoding='utf-8')
        file_lock.lock(handle, blocking=False)
    except OSError as exc:
        if handle is not None:
            handle.close()
        raise JevRequestBusy('Jev request busy or lock unavailable') from exc
    try:
        try:
            _provider_window(path)
        except OSError as exc:
            raise JevRequestBusy('Jev provider window unavailable') from exc
        try:
            yield
        except HTTPError as exc:
            if exc.code in (429, 529):
                # Retry the local write only. Never retry the HTTP request here.
                for wait in (0.005, 0.010, 0):
                    try:
                        _provider_window(path, exc)
                        break
                    except BlockingIOError:
                        if wait:
                            time.sleep(wait)
                    except OSError:
                        break
            raise
    finally:
        try:
            file_lock.unlock(handle)
        finally:
            handle.close()


def regular_request_busy(path=None):
    """Return True if any cooperating Jev request is active or its state is unknown."""
    try:
        path = Path(path or LOCK)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with path.open('a', encoding='utf-8') as handle:
            file_lock.lock(handle, blocking=False)
            file_lock.unlock(handle)
        return False
    except OSError:
        return True
