"""Bound output and resident memory while an AI CLI runs."""
from __future__ import annotations

import os
import selectors
import signal
import subprocess
import tempfile
import time

POLL_SECONDS = 0.1
CHUNK_BYTES = 8192
PS_TIMEOUT = 1.0


class ProcessLimit(Exception):
    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def group_rss(group, timeout=PS_TIMEOUT):
    """Return the process group's resident bytes, or fail if sampling is unavailable."""
    try:
        result = subprocess.run(['/bin/ps', '-axo', 'pgid=,rss='], capture_output=True,
                                timeout=timeout, check=True, encoding='ascii')
        total = 0
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) != 2:
                raise ValueError('unexpected ps output')
            pgid, rss = map(int, fields)
            if pgid == group:
                total += rss * 1024
        return total
    except (OSError, subprocess.SubprocessError, ValueError, UnicodeError):
        raise ProcessLimit('monitor') from None


def run_cli(args, *, input_text, cwd, env, timeout, max_output, max_rss):
    """Capture bounded output and sample group RSS until every output pipe closes."""
    if os.name != 'posix' or timeout <= 0 or max_output <= 0 or max_rss <= 0:
        raise ProcessLimit('monitor')
    with tempfile.TemporaryFile() as input_file:
        input_file.write(input_text.encode('utf-8'))
        input_file.seek(0)
        proc = subprocess.Popen(args, stdin=input_file, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=cwd, env=env, start_new_session=True)
        output = {'stdout': bytearray(), 'stderr': bytearray()}
        deadline = time.monotonic() + timeout
        sampled = False
        try:
            with selectors.DefaultSelector() as selector:
                for name in output:
                    stream = getattr(proc, name)
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)
                next_sample = 0.0
                while selector.get_map() or proc.poll() is None:
                    now = time.monotonic()
                    if now >= deadline:
                        raise subprocess.TimeoutExpired(args, timeout)
                    if now >= next_sample:
                        try:
                            resident = group_rss(proc.pid, min(PS_TIMEOUT, max(0.01, deadline - now)))
                        except ProcessLimit:
                            if time.monotonic() >= deadline:
                                raise subprocess.TimeoutExpired(args, timeout) from None
                            raise
                        sampled = sampled or resident > 0
                        if resident > max_rss:
                            raise ProcessLimit('memory')
                        if not resident and proc.poll() is None:
                            raise ProcessLimit('monitor')
                        next_sample = time.monotonic() + POLL_SECONDS
                    for event, _ in selector.select(min(POLL_SECONDS, max(0, deadline - time.monotonic()))):
                        chunk = os.read(event.fileobj.fileno(), CHUNK_BYTES)
                        if not chunk:
                            selector.unregister(event.fileobj)
                            event.fileobj.close()
                            continue
                        if sum(map(len, output.values())) + len(chunk) > max_output:
                            raise ProcessLimit('output')
                        output[event.data].extend(chunk)
                if not sampled:
                    raise ProcessLimit('monitor')
                return subprocess.CompletedProcess(args, proc.wait(),
                                                   output['stdout'].decode('utf-8', errors='replace'),
                                                   output['stderr'].decode('utf-8', errors='replace'))
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            for name in output:
                stream = getattr(proc, name)
                if not stream.closed:
                    stream.close()
