"""Persist the most recent non-secret AI provider connection observations."""
from __future__ import annotations

import math
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from ai_search_options import EFFORTS
from sqlite_ro import ro_connect
from src.tools.private_db import private_file

PROVIDERS = frozenset({'codex', 'claude', 'antigravity'})
STATES = frozenset({'connected', 'required', 'unavailable'})
TIMEOUT = 1.0
PROOF_REASONS = frozenset({'verified', 'no_search', 'no_sources', 'rate_limited', 'failed'})
MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}\Z')
BINDING = re.compile(r'[a-f0-9]{64}\Z')
MAX_PROOFS = 64
MAX_TTL = 86400


@dataclass(frozen=True)
class Proof:
    binding: str
    checked_at: float
    ttl: int
    ready: bool
    reason: str


def _valid_proof(provider: str, model: str, proof: Proof, effort: str = '') -> bool:
    return (provider in PROVIDERS and isinstance(model, str) and (not model or bool(MODEL.fullmatch(model)))
            and isinstance(effort, str) and effort in EFFORTS[provider]
            and isinstance(proof, Proof) and isinstance(proof.binding, str) and bool(BINDING.fullmatch(proof.binding))
            and _valid_checked_at(proof.checked_at)
            and isinstance(proof.ttl, int) and not isinstance(proof.ttl, bool) and 0 < proof.ttl <= MAX_TTL
            and isinstance(proof.ready, bool) and proof.reason in PROOF_REASONS
            and (proof.reason == 'verified') == proof.ready)


def _valid_checked_at(stamp: object) -> bool:
    return isinstance(stamp, (int, float)) and not isinstance(stamp, bool) and math.isfinite(stamp) and stamp >= 0


def _read_connections(db: sqlite3.Connection) -> dict[str, tuple[str, float]]:
    rows = db.execute('SELECT provider, state, checked_at FROM connections').fetchall()
    return {provider: (state, stamp) for provider, state, stamp in rows
            if provider in PROVIDERS and state in STATES and _valid_checked_at(stamp)}


def _read_proofs(db: sqlite3.Connection) -> dict[tuple[str, str, str], Proof]:
    columns = {column[1] for column in db.execute('PRAGMA table_info(search_proofs)')}
    effort_column = 'effort' if 'effort' in columns else "''"
    rows = db.execute(f'SELECT provider, model, {effort_column}, binding, checked_at, ttl, ready, reason FROM search_proofs').fetchall()
    proofs = {}
    for provider, model, effort, binding, checked_at, ttl, ready, reason in rows:
        if type(ready) is not int or ready not in (0, 1):
            continue
        proof = Proof(binding, checked_at, ttl, bool(ready), reason)
        if _valid_proof(provider, model, proof, effort):
            proofs[provider, model, effort] = proof
    return proofs


def load_snapshot(path: Path) -> tuple[dict[str, tuple[str, float]], dict[tuple[str, str, str], Proof]]:
    path = Path(path)
    if not path.is_file():
        return {}, {}
    with ro_connect(path, timeout=TIMEOUT) as db:
        db.execute('BEGIN')
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('connections', 'search_proofs')"
        )}
        connections = _read_connections(db) if 'connections' in tables else {}
        proofs = _read_proofs(db) if 'search_proofs' in tables else {}
        return connections, proofs


def load(path: Path) -> dict[str, tuple[str, float]]:
    path = Path(path)
    if not path.is_file():
        return {}
    with ro_connect(path, timeout=TIMEOUT) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='connections'").fetchone():
            return {}
        return _read_connections(db)


def save(path: Path, provider: str, state: str, checked_at: float) -> None:
    if provider not in PROVIDERS or state not in STATES:
        raise ValueError('지원하지 않는 연결 상태입니다.')
    if not _valid_checked_at(checked_at):
        raise ValueError('연결 확인 시각이 올바르지 않습니다.')

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(private_file(path), timeout=TIMEOUT)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS connections (
                provider TEXT PRIMARY KEY CHECK (provider IN ('codex', 'claude', 'antigravity')),
                state TEXT NOT NULL CHECK (state IN ('connected', 'required', 'unavailable')),
                checked_at REAL NOT NULL CHECK (checked_at >= 0)
            )
        """)
        db.execute("""
            INSERT INTO connections (provider, state, checked_at) VALUES (?, ?, ?)
            ON CONFLICT(provider) DO UPDATE SET state = excluded.state, checked_at = excluded.checked_at
            WHERE excluded.checked_at >= connections.checked_at
        """, (provider, state, checked_at))


def load_proofs(path: Path) -> dict[tuple[str, str, str], Proof]:
    path = Path(path)
    if not path.is_file():
        return {}
    with ro_connect(path, timeout=TIMEOUT) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='search_proofs'").fetchone():
            return {}
        return _read_proofs(db)


def save_proof(path: Path, provider: str, model: str, proof: Proof, *, effort: str = '') -> None:
    if not _valid_proof(provider, model, proof, effort):
        raise ValueError('검색 검증 상태가 올바르지 않습니다.')

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(private_file(path), timeout=TIMEOUT)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        columns = {column[1] for column in db.execute('PRAGMA table_info(search_proofs)')}
        if columns and 'effort' not in columns:
            db.execute('ALTER TABLE search_proofs RENAME TO search_proofs_legacy')
        db.execute("""
            CREATE TABLE IF NOT EXISTS search_proofs (
                provider TEXT NOT NULL, model TEXT NOT NULL, effort TEXT NOT NULL, binding TEXT NOT NULL,
                checked_at REAL NOT NULL, ttl INTEGER NOT NULL, ready INTEGER NOT NULL, reason TEXT NOT NULL,
                PRIMARY KEY (provider, model, effort)
            )
        """)
        if columns and 'effort' not in columns:
            db.execute("""
                INSERT INTO search_proofs (provider, model, effort, binding, checked_at, ttl, ready, reason)
                SELECT provider, model, '', binding, checked_at, ttl, ready, reason FROM search_proofs_legacy
            """)
            db.execute('DROP TABLE search_proofs_legacy')
        db.execute("""
            INSERT INTO search_proofs (provider, model, effort, binding, checked_at, ttl, ready, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(provider, model, effort) DO UPDATE SET
                binding = excluded.binding, checked_at = excluded.checked_at, ttl = excluded.ttl,
                ready = excluded.ready, reason = excluded.reason
            WHERE excluded.checked_at >= search_proofs.checked_at
        """, (provider, model, effort, proof.binding, proof.checked_at, proof.ttl, int(proof.ready), proof.reason))
        db.execute("""
            DELETE FROM search_proofs WHERE (provider, model, effort) IN (
                SELECT provider, model, effort FROM search_proofs ORDER BY checked_at DESC, provider, model, effort LIMIT -1 OFFSET ?
            )
        """, (MAX_PROOFS,))
