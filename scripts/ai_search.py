"""The selected AI search backend and its process-local readiness."""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import sleep, time as wall_time

import config_store
import ai_search_connection_store
from ai_search_options import effort_options, validate_effort
import liner_search
from liner_search import KeyVersion
from src.config.paths import get_runtime_root

PROVIDERS = {'liner': 'Liner API', 'claude': 'Claude', 'codex': 'Codex', 'antigravity': 'Antigravity'}
MODEL = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,119}')
PROOF_SECONDS = 12 * 60 * 60
ACCOUNT_SECONDS = 60
ACCOUNT_DB_SECONDS = 5 * 60
FAILED_PROOF_SECONDS = 5 * 60
VERIFY_INTERVAL = 15
PROBE = 'Use live web search to find the official Python documentation home page. Return the source with its URL.'
MISSING_KEY = '프로젝트 .env에 LINER_API_KEY를 설정하세요.'
FileVersion = tuple[int, int, int]
logger = logging.getLogger(__name__)
_PROOF_MESSAGES = {
    'verified': '웹 검색과 원문 출처 확인됨',
    'no_search': '선택한 모델이 웹 검색 실행 기록을 반환하지 않았습니다.',
    'no_sources': '웹 검색 결과에서 확인할 수 있는 원문 출처가 없습니다.',
    'rate_limited': '호출 한도에 도달했습니다. 잠시 뒤 다시 시도하세요.',
    'failed': '웹 검색 검증 요청이 실패했습니다.',
}
# Bump when the provider execution or source-verification contract changes.
_PROOF_VERSION = 'web-proof-v1'
_PERSISTED_PROVIDERS = frozenset({'codex', 'claude', 'antigravity'})


@dataclass(frozen=True)
class Selection:
    provider: str = 'liner'
    model: str = ''
    effort: str = ''

    def __post_init__(self):
        if self.provider not in PROVIDERS or not isinstance(self.model, str) or (
            self.model and (self.provider == 'liner' or not MODEL.fullmatch(self.model))
        ):
            raise ValueError('AI 검색 제공자 또는 모델 설정을 확인하세요.')
        validate_effort(self.provider, self.effort)
        if self.effort not in effort_options(self.provider, self.model):
            raise ValueError('선택한 모델에서 지원하는 추론 강도를 선택하세요.')


@dataclass(frozen=True)
class Status:
    ready: bool
    message: str
    reason: str = ''


@dataclass(frozen=True)
class AccountStatus:
    state: str
    message: str
    identity: str | None = None
    expires: float = 0.0


@dataclass(frozen=True)
class Result:
    answer: str
    sources: list[dict[str, str]]
    model: str | None = None


class Unavailable(ValueError):
    def __init__(self, message: str, reason: str = 'failed'):
        super().__init__(message)
        self.reason = reason


@dataclass
class Connection:
    status: Status
    identity: str | KeyVersion | None = None
    verified_until: float = 0.0

    def matches(self, identity: str | KeyVersion | None, now: float) -> bool:
        return identity is not None and self.identity == identity and now < self.verified_until


_lock = Lock()
_binding_lock = Lock()
_connections: dict[Selection, Connection] = {}
_in_flight: set[str] = set()
_blocked_until: dict[str, float] = {}
_verify_until: dict[str, float] = {}
_budget: dict[str, tuple[float, float]] = {}
_accounts: dict[str, AccountStatus] = {}
_account_observations: dict[str, tuple[str, float]] = {}
_auto_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix='ai-search-connection')
_auto_pending: dict[str, Future] = {}


def connection_path() -> Path:
    return path().with_name('ai-search-connections.sqlite3')


def _binding(configured: Selection, identity: str, *, create: bool = False) -> str | None:
    if configured.provider not in _PERSISTED_PROVIDERS:
        return None
    if configured.provider == 'antigravity' and not identity.startswith('agy-account-v1:'):
        return None
    secret = connection_path().with_name('ai-search-proof.key')
    try:
        if create:
            secret.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with _binding_lock:
                if not secret.exists():
                    fd, temporary = tempfile.mkstemp(dir=secret.parent, prefix='.ai-search-proof-')
                    try:
                        with os.fdopen(fd, 'wb') as stream:
                            stream.write(secrets.token_bytes(32))
                            stream.flush()
                            os.fsync(stream.fileno())
                        try:
                            os.link(temporary, secret)
                        except FileExistsError:
                            pass
                    finally:
                        os.unlink(temporary)
        if secret.is_symlink():
            return None
        key = secret.read_bytes()
    except OSError:
        return None
    if len(key) != 32:
        return None
    parts = (_PROOF_VERSION, configured.provider, configured.model, identity)
    if configured.effort:
        parts += (configured.effort,)
    return hmac.digest(key, '\0'.join(parts).encode(), 'sha256').hex()


@lru_cache(maxsize=8)
def _stored_snapshot(file: Path, version: FileVersion | None) -> tuple[dict, dict]:
    if version is None:
        return {}, {}
    try:
        return ai_search_connection_store.load_snapshot(file)
    except (OSError, sqlite3.Error):
        return {}, {}


def _cached_proof(configured: Selection | None):
    if configured is None or configured.provider not in _PERSISTED_PROVIDERS:
        return None
    file = connection_path()
    try:
        _, proofs = _stored_snapshot(file, _version(file))
        proof = proofs.get((configured.provider, configured.model, configured.effort))
    except OSError:
        return None
    if proof and 0 <= wall_time() - proof.checked_at < proof.ttl:
        return proof
    return None


def _proof_status(reason: str) -> Status:
    return Status(reason == 'verified', _PROOF_MESSAGES[reason], reason)


def _failed_search(exc: ValueError) -> Status:
    reason = getattr(exc, 'reason', 'failed')
    if reason not in _PROOF_MESSAGES or reason == 'verified':
        reason = 'failed'
    return Status(False, str(exc), reason)


def recent_search_status(configured: Selection | None) -> Status | None:
    proof = _cached_proof(configured)
    if configured is None or proof is None:
        return None
    with _lock:
        account = _accounts.get(configured.provider)
    if account is not None:
        binding = _binding(configured, account.identity) if account.identity else None
        if not binding or not hmac.compare_digest(proof.binding, binding):
            return None
    return _proof_status(proof.reason)


def _restore_search(configured: Selection, identity: str) -> bool:
    proof = _cached_proof(configured)
    binding = _binding(configured, identity) if proof else None
    if not binding or not hmac.compare_digest(proof.binding, binding):
        return False
    remaining = proof.checked_at + proof.ttl - wall_time()
    if remaining <= 0:
        return False
    expires = time.monotonic() + remaining
    with _lock:
        account = _accounts.get(configured.provider)
        if account is None or account.state != 'connected' or account.identity != identity:
            return False
        existing = _connections.get(configured)
        if existing and existing.matches(identity, time.monotonic()):
            return True
        _connections[configured] = Connection(_proof_status(proof.reason), identity, expires)
        if proof.reason == 'rate_limited':
            _blocked_until[configured.provider] = max(expires, _blocked_until.get(configured.provider, 0))
    return True


def _remember_search(configured: Selection, identity: str | KeyVersion | None, outcome: Status, ttl: int) -> None:
    with _lock:
        _connections[configured] = Connection(outcome, identity, time.monotonic() + ttl)
    binding = _binding(configured, identity, create=True) if isinstance(identity, str) else None
    if not binding or outcome.reason not in _PROOF_MESSAGES:
        return
    try:
        ai_search_connection_store.save_proof(
            connection_path(), configured.provider, configured.model,
            ai_search_connection_store.Proof(binding, wall_time(), ttl, outcome.ready, outcome.reason),
            effort=configured.effort,
        )
    except (OSError, sqlite3.Error) as exc:
        logger.warning('AI 검색 검증 상태 저장 오류 · %s', type(exc).__name__)


def _remember_account(provider: str, account: AccountStatus) -> None:
    stamp = wall_time()
    with _lock:
        _accounts[provider] = account
        previous, saved_at = _account_observations.get(provider, ('', 0))
        if previous == account.state and 0 <= stamp - saved_at < ACCOUNT_DB_SECONDS:
            return
        _account_observations[provider] = (account.state, stamp)
    try:
        ai_search_connection_store.save(connection_path(), provider, account.state, stamp)
    except (OSError, sqlite3.Error) as exc:
        with _lock:
            if _account_observations.get(provider) == (account.state, stamp):
                _account_observations.pop(provider, None)
        logger.warning('AI 검색 연결 상태 저장 오류 · %s', type(exc).__name__)


def account_status(configured: Selection | None) -> AccountStatus:
    if configured is None:
        return AccountStatus('unavailable', '설정 확인 필요')
    provider = configured.provider
    if provider == 'liner':
        return (AccountStatus('connected', 'API 키 설정됨') if liner_search.key_version() else
                AccountStatus('required', 'API 키 필요'))
    with _lock:
        current = _accounts.get(provider)
    if current is not None:
        return current
    file = connection_path()
    try:
        accounts, _ = _stored_snapshot(file, _version(file))
        previous = accounts.get(provider)
    except OSError:
        previous = None
    if previous and previous[0] == 'connected' and 0 <= wall_time() - previous[1] < 15 * 60:
        return AccountStatus('checking', '최근 연결 기록 · 확인 중')
    return AccountStatus('checking', '로그인 확인 중')


def _check_login(provider: str) -> str:
    import ai_search_providers as native

    try:
        identity = native.login(provider)
    except ValueError as exc:
        state = 'required' if isinstance(exc, native.LoginRequired) else 'unavailable'
        _remember_account(provider, AccountStatus(state, str(exc), expires=time.monotonic() + ACCOUNT_SECONDS))
        raise
    _remember_account(provider, AccountStatus('connected', '연결됨', identity, time.monotonic() + ACCOUNT_SECONDS))
    return identity


def _auto_check(configured: Selection, scheduled_version: FileVersion | None) -> None:
    provider = configured.provider
    with _lock:
        account = _accounts.get(provider)
    try:
        identity = (account.identity if account and account.expires > time.monotonic()
                    else _check_login(provider))
        if not identity:
            return
        with _lock:
            proof = _connections.get(configured)
            if proof and proof.matches(identity, time.monotonic()):
                return
            if time.monotonic() < _blocked_until.get(provider, 0):
                return
            delay = _verify_until.get(provider, 0) - time.monotonic()
        if _restore_search(configured, identity):
            return
        if delay > 0:
            sleep(delay)
        if (delay > 0 or _version(path()) != scheduled_version) and selection() != configured:
            return
        verify(configured, identity=identity)
    except ValueError:
        # Authentication and server errors are reflected in the account, proof, or backoff.
        pass
    except Exception as exc:
        logger.warning('AI 검색 자동 확인 오류 · %s · %s', provider, type(exc).__name__)
        _remember_account(provider, AccountStatus(
            'unavailable', '연결 상태를 확인할 수 없습니다.', expires=time.monotonic() + ACCOUNT_SECONDS,
        ))


def ensure_connection(configured: Selection | None) -> Future | None:
    """Share one background check between searches, both windows, and browser sessions."""
    from ai_search_providers import NATIVE

    if configured is None or configured.provider not in NATIVE:
        return None
    provider = configured.provider
    now = time.monotonic()
    with _lock:
        account = _accounts.get(provider)
        proof = _connections.get(configured)
        if account and now < account.expires:
            if account.state != 'connected' or (proof and proof.matches(account.identity, now)):
                return None
    # A previously verified model can be restored while another model is checking.
    if account and account.identity and now < account.expires and _restore_search(configured, account.identity):
        return None
    with _lock:
        pending = _auto_pending.get(provider)
        if pending is not None and not pending.done():
            return pending
        if provider in _in_flight:
            return None
        account = _accounts.get(provider)
        if account and now < account.expires:
            if account.state != 'connected':
                return None
            proof = _connections.get(configured)
            if proof and proof.matches(account.identity, now):
                return None
            if now < _blocked_until.get(provider, 0):
                return None
        try:
            scheduled_version = _version(path())
        except OSError:
            return None
        _auto_pending[provider] = _auto_pool.submit(_auto_check, configured, scheduled_version)
        return _auto_pending[provider]


def path() -> Path:
    return get_runtime_root() / 'nhplug' / 'ai-search.json'


def _version(file: Path) -> FileVersion | None:
    try:
        meta = file.stat()
    except FileNotFoundError:
        return None
    return meta.st_ino, meta.st_mtime_ns, meta.st_size


@lru_cache(maxsize=8)
def _read(file: Path, version) -> tuple[Selection, dict[str, Selection]]:
    if version is None:
        return Selection(), {}
    try:
        data = json.loads(file.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError
        saved = data.pop('preferences', {})
        current = Selection(**data)
    except (TypeError, ValueError, OSError) as exc:
        raise Unavailable('AI 검색 설정을 읽을 수 없습니다. 설정을 다시 저장하세요.') from exc
    preferences = {}
    if isinstance(saved, dict):
        for provider, values in saved.items():
            try:
                preferences[provider] = Selection(provider=provider, **values)
            except (TypeError, ValueError):
                continue
    preferences[current.provider] = current
    return current, preferences


def _preferences() -> tuple[Selection, dict[str, Selection]]:
    try:
        file = path()
        return _read(file, _version(file))
    except OSError as exc:
        raise Unavailable('AI 검색 설정을 읽을 수 없습니다.') from exc


def selection() -> Selection:
    return _preferences()[0]


def provider_selection(provider: str) -> Selection:
    try:
        _, preferences = _preferences()
    except Unavailable:
        preferences = {}
    return preferences.get(provider) or Selection(provider)


def save_selection(configured: Selection) -> None:
    file = path()
    with _lock:
        try:
            before, preferences = _preferences()
        except Unavailable:
            before, preferences = None, {}
        if before == configured:
            return
        saved = {provider: {'model': value.model, 'effort': value.effort}
                 for provider, value in (preferences | {configured.provider: configured}).items()}
        config_store.write_json(file, {**asdict(configured), 'preferences': saved})
        config_store.record('ai-search', asdict(before) if before else {}, asdict(configured), saved=file)


def status(configured: Selection | None) -> Status:
    if configured is None:
        return Status(False, 'AI 검색 설정을 다시 저장하세요.')
    liner = configured.provider == 'liner'
    key = liner_search.key_version() if liner else None
    if liner and key is None:
        return Status(False, MISSING_KEY)
    now = time.monotonic()
    with _lock:
        if now < _blocked_until.get(configured.provider, 0):
            return Status(False, '호출 한도에 도달했습니다. 잠시 뒤 다시 시도하세요.')
        connection = _connections.get(configured)
        account = _accounts.get(configured.provider)
        if account and account.state != 'connected':
            return Status(False, account.message)
        if connection is not None:
            identity = key if liner else account.identity if account else connection.identity
            if connection.matches(identity, now) or (liner and connection.identity == key and not connection.status.ready):
                return connection.status
    if liner:
        return Status(True, '키 설정됨')
    return Status(False, '웹 검색과 출처 확인이 필요합니다.')


@contextmanager
def _reserve(provider: str, *, probe: bool = False):
    from ai_search_providers import SearchRateLimited

    now = time.monotonic()
    with _lock:
        if now < _blocked_until.get(provider, 0):
            raise Unavailable('호출 한도에 도달했습니다. 잠시 뒤 다시 시도하세요.')
        if provider in _in_flight:
            raise Unavailable('이 제공자의 요청을 처리 중입니다. 완료 후 다시 시도하세요.')
        if probe and now < _verify_until.get(provider, 0):
            raise Unavailable('연결을 방금 확인했습니다. 잠시 뒤 다시 시도하세요.')
        capacity = 4 if provider == 'liner' else 2
        tokens, updated = _budget.get(provider, (capacity, now))
        tokens = min(capacity, tokens + max(0, now - updated))
        if tokens < 1:
            raise Unavailable('검색 요청이 연속으로 들어왔습니다. 잠시 뒤 다시 시도하세요.')
        _budget[provider] = (tokens - 1, now)
        _in_flight.add(provider)
        if probe:
            _verify_until[provider] = now + VERIFY_INTERVAL
    try:
        yield
    except liner_search.LinerError as exc:
        with _lock:
            if exc.status == 429:
                _blocked_until[provider] = time.monotonic() + exc.retry_after
        raise
    except SearchRateLimited as exc:
        with _lock:
            _blocked_until[provider] = time.monotonic() + (exc.retry_after or 30)
        raise
    finally:
        with _lock:
            _in_flight.discard(provider)


def _query(configured: Selection, messages: list[dict[str, str]]):
    import ai_search_providers as native

    options = {'effort': configured.effort} if configured.effort else {}
    return native.query(configured.provider, configured.model, messages, **options)


def _verify_reserved(configured: Selection, identity: str | KeyVersion | None) -> Status:
    from ai_search_providers import LoginRequired, SearchRateLimited

    provider = configured.provider
    try:
        if provider == 'liner':
            sources = liner_search.search('Python 공식 문서')
        else:
            identity = identity or _check_login(provider)
            _, sources, _ = _query(configured, [{'role': 'user', 'content': PROBE}])
        if not sources:
            raise Unavailable(_PROOF_MESSAGES['no_sources'], 'no_sources')
        outcome = _proof_status('verified')
    except liner_search.LinerError as exc:
        if exc.status == 429:
            raise
        outcome = _failed_search(exc)
    except SearchRateLimited as exc:
        _remember_search(configured, identity, _proof_status('rate_limited'), min(86400, max(1, exc.retry_after or 30)))
        raise
    except ValueError as exc:
        outcome = _failed_search(exc)
        if isinstance(exc, LoginRequired) and identity:
            _remember_account(provider, AccountStatus('required', str(exc), expires=time.monotonic() + FAILED_PROOF_SECONDS))
    ttl = PROOF_SECONDS if outcome.ready else FAILED_PROOF_SECONDS
    _remember_search(configured, identity, outcome, ttl)
    return outcome


def verify(configured: Selection, *, identity: str | None = None) -> Status:
    key: str | KeyVersion | None = identity
    if configured.provider == 'liner':
        key = liner_search.key_version()
        if not key:
            return Status(False, MISSING_KEY)
    with _reserve(configured.provider, probe=True):
        return _verify_reserved(configured, key)


def connect_oauth(configured: Selection) -> Status:
    from ai_search_providers import NATIVE, connect

    provider = configured.provider
    if provider not in NATIVE:
        raise Unavailable('이 제공자는 API 키를 사용합니다.')
    with _reserve(provider):
        try:
            connect(provider)
        finally:
            with _lock:
                for entry in tuple(_connections):
                    if entry.provider == provider:
                        del _connections[entry]
                _accounts.pop(provider, None)
                _verify_until.pop(provider, None)
        identity = _check_login(provider)
        with _lock:
            _verify_until[provider] = time.monotonic() + VERIFY_INTERVAL
        return _verify_reserved(configured, identity)


def execute(configured: Selection, *, search: str | None = None, messages: list[dict[str, str]] | None = None) -> Result:
    from ai_search_providers import SearchRateLimited

    state = status(configured)
    if not state.ready:
        raise Unavailable(state.message)
    provider = configured.provider
    if (search is None) == (messages is None):
        raise ValueError('검색어 또는 대화 질문을 입력하세요.')
    key = liner_search.key_version() if provider == 'liner' else None
    with _reserve(provider):
        try:
            if provider == 'liner':
                if search is not None:
                    return Result('', liner_search.search(search))
                answer, sources = liner_search.analyze(messages)
                return Result(answer, sources)

            import ai_search_providers as native

            with _lock:
                proof = _connections.get(configured)
            try:
                if not proof or time.monotonic() >= proof.verified_until or _check_login(provider) != proof.identity:
                    raise Unavailable('로그인 계정이 바뀌었거나 웹 검색 확인이 만료됐습니다.')
                if search is not None:
                    messages = [{'role': 'user', 'content': '공개 웹 자료를 실제로 검색해 한국어로 정리하고 원문 출처를 반환하세요. 검색어: ' + search}]
                answer, sources, used = _query(configured, messages)
                if not sources:
                    raise Unavailable(_PROOF_MESSAGES['no_sources'], 'no_sources')
                return Result(answer, sources, used or configured.model or None)
            except SearchRateLimited as exc:
                binding_identity = proof.identity if proof else None
                _remember_search(configured, binding_identity, _proof_status('rate_limited'),
                                 min(86400, max(1, exc.retry_after or 30)))
                raise
            except ValueError as exc:
                with _lock:
                    account = _accounts.get(provider)
                _remember_search(configured, account.identity if account else (proof.identity if proof else None),
                                 _failed_search(exc), FAILED_PROOF_SECONDS)
                if isinstance(exc, native.LoginRequired) and account and account.state == 'connected':
                    _remember_account(provider, AccountStatus('required', str(exc), expires=time.monotonic() + FAILED_PROOF_SECONDS))
                raise
        except liner_search.LinerError as exc:
            if exc.status in (401, 402, 403):
                with _lock:
                    _connections[configured] = Connection(Status(False, str(exc)), key)
            raise
