"""Read-only access for dashboards and reports: `with ro_connect(path) as db:` opens a SQLite file without write access
and closes it afterwards (a plain `with sqlite3.connect(...)` only ends the transaction and leaves the file open), and
`day_rows` reads one day's lines of a JSON-lines log."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path


def ro_connect(path, timeout=5.0):
    # as_uri() escapes '?' and '#' in the path, which a hand-written 'file:{path}?mode=ro' would misread
    return closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=timeout))


def database_revision(path):
    """Identity of the main file and WAL for read-only caches."""
    def identity(file):
        try:
            stat = file.stat()
            return (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        except FileNotFoundError:
            return None

    return identity(Path(path)), identity(Path(f'{path}-wal'))


def day_rows(path, day):
    """(rows whose own "time" falls on `day` (YYYY-MM-DD), lines of that day that did not parse); (None, 0) when the file
    cannot be read. A line that only mentions the day (a daily bar, a news date) is not that day's row."""
    rows, bad = [], 0
    marker = f'"{day}T'.encode('utf-8')
    try:
        with Path(path).open('rb') as stream:
            for line in stream:
                if marker not in line:
                    continue
                try:
                    row = json.loads(line.decode('utf-8'))
                except ValueError:
                    bad += 1
                    continue
                if isinstance(row, dict) and str(row.get('time', '')).startswith(day):
                    rows.append(row)
    except OSError:
        return None, 0
    return rows, bad
