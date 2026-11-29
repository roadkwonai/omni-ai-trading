"""On-demand Liner web search for public research queries."""
from __future__ import annotations

import ipaddress
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import requests
from dotenv import dotenv_values

import local_env

ENDPOINT = 'https://platform.liner.com/api/v1/tools/search/web'
ANALYSIS_ENDPOINT = 'https://platform.liner.com/api/v1/agents/search'
# https://liner.com/ko/developers/docs/rate-limits
REFUSED = {401: 'LINER_API_KEY를 확인하세요.', 402: 'Liner 크레딧이 부족합니다. 충전한 뒤 다시 요청하세요.',
           403: 'Liner 계정 상태를 확인하세요.', 429: 'Liner 호출 한도에 걸렸습니다. 잠시 뒤 다시 요청하세요.'}
KeyVersion = tuple[Path, tuple[int, int, int]]


class LinerError(ValueError):
    def __init__(self, status: int, message: str, retry_after: int = 30):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _retry_after(value) -> int:
    try:
        return max(1, int(value))
    except (ValueError, TypeError):
        try:
            return max(1, int((parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()) + 1)
        except (ValueError, TypeError, OverflowError):
            return 30


@lru_cache(maxsize=1)
def _read_key(version: KeyVersion) -> str:
    return (dotenv_values(version[0], interpolate=False).get('LINER_API_KEY') or '').strip()


def _key_settings() -> tuple[KeyVersion | None, str]:
    try:
        file = Path(local_env.ENV)
        stat = file.stat()
        version = (file, (stat.st_ino, stat.st_mtime_ns, stat.st_size))
        key = _read_key(version)
    except (OSError, UnicodeError, TypeError):
        return None, ''
    return (version if key else None), key


def key_version() -> KeyVersion | None:
    return _key_settings()[0]


def _request_json(endpoint: str, body: dict, timeout: int) -> dict:
    _, key = _key_settings()
    if not key:
        raise ValueError('LINER_API_KEY가 미설정 상태입니다.')
    try:
        response = requests.post(
            endpoint, headers={'x-api-key': key}, json=body, timeout=timeout, allow_redirects=False,
        )
    except requests.Timeout:
        raise ValueError(f'Liner가 {timeout}초 시간 안에 응답하지 않았습니다. 잠시 뒤 다시 요청하세요.') from None
    except requests.RequestException:
        raise ValueError('Liner에 연결하지 못했습니다.') from None
    if response.status_code != 200:
        advice = REFUSED.get(response.status_code, 'Liner 서버 오류입니다. 잠시 뒤 다시 요청하세요.' if response.status_code >= 500 else '')
        wait = _retry_after(response.headers.get('Retry-After')) if response.status_code == 429 else 30
        raise LinerError(response.status_code, f'Liner 요청에 실패했습니다(HTTP {response.status_code}). {advice}'.rstrip(), wait)
    try:
        payload = response.json()
    except ValueError:
        raise ValueError('Liner 응답 형식을 읽을 수 없습니다.') from None
    if not isinstance(payload, dict):
        raise ValueError('Liner 응답 형식을 읽을 수 없습니다.')
    return payload


def public_host(url: str) -> str | None:
    if not isinstance(url, str) or '\\' in url or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        parts = urlsplit(url)
        host = (parts.hostname or '').rstrip('.').lower()
        if parts.scheme not in ('https', 'http') or not host or parts.username is not None:
            return None
    except ValueError:
        return None
    try:
        return host if ipaddress.ip_address(host).is_global else None
    except ValueError:
        last = host.rsplit('.', 1)[-1]
        numeric = last.isdecimal() or (last.startswith('0x') and all(c in '0123456789abcdef' for c in last[2:]))
        if '.' not in host or numeric or host.endswith(('.local', '.localhost', '.internal', '.home.arpa')):
            return None
        return host


def source_rows(items: list) -> list[dict[str, str]]:
    results = []
    for result in items:
        if not isinstance(result, dict):
            continue
        title, url = result.get('title'), result.get('url')
        if not (host := public_host(url)):
            continue
        description, date = result.get('description'), result.get('date')
        results.append({'제목': title.strip() if isinstance(title, str) and title.strip() else host,
                        '발행일': date if isinstance(date, str) else '',
                        '요약': description if isinstance(description, str) else '', '원문 링크': url})
    return results


def search(query: str) -> list[dict[str, str]]:
    query = query.strip()
    if not query:
        raise ValueError('검색어를 입력하세요.')
    payload = _request_json(ENDPOINT, {
        'query': query, 'country_code': 'kr', 'lang': 'ko', 'max_results': 10, 'include_knowledge': False,
    }, 10)
    items = payload.get('results')
    if not isinstance(items, list):
        raise ValueError('Liner 응답에 검색 결과 목록이 없습니다.')
    return source_rows(items[:10])


def analyze(messages: list[dict[str, str]]) -> tuple[str, list[dict[str, str]]]:
    payload = _request_json(ANALYSIS_ENDPOINT, {
        'messages': messages, 'lang': 'ko', 'mode': 'general', 'stream': False,
    }, 310)
    answer = payload.get('answer')
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError('Liner가 분석 답변을 반환하지 않았습니다. 다시 요청할 수 있습니다.')
    references = payload.get('references')
    return answer.strip(), source_rows(references) if isinstance(references, list) else []
