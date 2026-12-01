"""Read-only catalog for the dashboard's local reports and reference documents."""
from __future__ import annotations

import calendar
import re
import sqlite3
import subprocess
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from functools import lru_cache
from pathlib import Path
from unicodedata import normalize
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import streamlit as st

import report_pages
from sqlite_ro import ro_connect

KST = ZoneInfo('Asia/Seoul')
_DAY = r'\d{4}-\d{2}-\d{2}'
_ROUND = re.compile(r'^##[ \t]+((?:[01]\d|2[0-3]):[0-5]\d)[ \t]+[^\n]+$', re.M)
_MD_LINK = re.compile(r'!?\[([^\]\n]+)\]\([^)]*\)')
_AUDIT_FILES = re.compile(
    rf'(?P<name>operations-audit|trading-audit|api-audit|jev-[\w-]+-check|loss-review|strategy-review|v\d+-check|(?:trading-)?close-report)-(?P<day>{_DAY})\.md'
)
_GROUPS = {
    '장전·매매': ('premarket', 'journal', 'journal-period'),
    '전략 개선': ('improvement', 'oversold-weekly'),
    '장기투자': ('longterm-strategy', 'longterm-audit'),
}
_INTERNAL = {'intraday-audit': '장중 매매·차단 감사', 'data-audit': '장중 데이터 감사',
             'close-report': '마감 보고', 'internal-review': 'API·Jev·전략 점검'}
_GUIDES = {'guide-start': '설치·사용법', 'guide-strategy': '전략·설계',
           'guide-ops': '운영·안전', 'guide-review': '검토 기록'}


@dataclass(frozen=True, slots=True)
class Report:
    kind: str
    key: str
    title: str
    start: date | None = None
    end: date | None = None
    summary: str = ''
    source: Path | None = None
    source_stamp: tuple[int, int, int, int] | None = None
    created_at: datetime | None = None
    generated_at: datetime | None = None
    published_at: datetime | None = None
    sent_at: datetime | None = None
    changed_at: date | None = None
    public_url: str | None = None
    publish_status: str | None = None
    send_status: str | None = None
    has_data: bool = False
    data_version: str | None = None
    rounds: tuple[str, ...] = ()
    public_text: str = ''
    journal_db: Path | None = None

    @property
    def id(self):
        return f'{self.kind}:{self.key}'


@dataclass(frozen=True, slots=True)
class Match:
    report: Report
    excerpt: str = ''
    rounds: tuple[str, ...] = ()


def groups():
    labels = {spec['key']: spec['name'] for spec in report_pages.REPORTS}
    result = {name: {kind: labels[kind] for kind in keys if kind in labels} for name, keys in _GROUPS.items()}
    assigned = {key for keys in _GROUPS.values() for key in keys}
    additions = {k: v for k, v in labels.items() if k not in assigned}
    if additions:
        result['기타 리포트'] = additions
    return {**result, '운영 감사': dict(_INTERNAL), '문서·가이드': dict(_GUIDES)}


def period(key):
    """Inclusive calendar coverage, including ISO week-year boundaries."""
    try:
        if re.fullmatch(_DAY, key):
            day = date.fromisoformat(key)
            return day, day
        year = int(key[:4])
        if re.fullmatch(r'\d{4}-W\d{2}', key):
            week = int(key[-2:])
            return date.fromisocalendar(year, week, 1), date.fromisocalendar(year, week, 7)
        if re.fullmatch(r'\d{4}-\d{2}', key):
            first = last = int(key[-2:])
        elif re.fullmatch(r'\d{4}-Q[1-4]', key):
            last = int(key[-1]) * 3
            first = last - 2
        elif re.fullmatch(r'\d{4}-H[12]', key):
            last = int(key[-1]) * 6
            first = last - 5
        elif re.fullmatch(r'\d{4}', key):
            first, last = 1, 12
        else:
            return None, None
        return date(year, first, 1), date(year, last, calendar.monthrange(year, last)[1])
    except (ValueError, OverflowError):
        return None, None


def _timestamp(value):
    if value:
        try:
            parsed = datetime.fromisoformat(value)
            return parsed.astimezone(KST) if parsed.tzinfo else parsed.replace(tzinfo=KST)
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def _public_url(value):
    try:
        url = urlsplit(value or '')
        if url.scheme == 'https' and url.hostname and not (url.username or url.password):
            return value
    except ValueError:
        pass
    return None


def _stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _safe_path(path, root):
    if not path.is_symlink():
        target = path.resolve()
        return target if target.is_relative_to(root) else None
    return None


def _heading(text, fallback):
    return next((line[2:].strip() for line in text.splitlines() if line.startswith('# ') and line[2:].strip()), fallback)


@lru_cache(maxsize=256)
def _markdown(path, stamp):
    return path.read_text(encoding='utf-8')


@lru_cache(maxsize=512)
def _header(path, stamp):
    with path.open(encoding='utf-8') as handle:
        return handle.read(8192)


@lru_cache(maxsize=128)
def _round_sections(path, stamp):
    body = _markdown(path, stamp)
    headers = list(_ROUND.finditer(body))
    return tuple((m[1], body[m.start():headers[i + 1].start() if i + 1 < len(headers) else len(body)].strip())
                 for i, m in enumerate(headers))


def _read_report(runtime, spec, key, path):
    allowed = (runtime / spec['folder']).resolve()
    source = _safe_path(path, allowed) if allowed.is_relative_to(runtime) else None
    if source is None:
        return None
    stamp = _stamp(source)
    start, end = period(key)
    heading = _heading(_header(source, stamp), spec['name'])
    return Report(spec['key'], key, heading, start, end, source=source, source_stamp=stamp)


def _published(runtime, reports, warnings):
    ledger = runtime / 'nhplug' / 'report-pages.sqlite3'
    specs = {spec['key']: spec for spec in report_pages.REPORTS}
    try:
        found = report_pages.sources(runtime)
    except OSError:
        found = ()
        warnings.append('발행 리포트 원본 폴더를 읽지 못했습니다.')
    for kind, key, path in found:
        try:
            if (item := _read_report(runtime, specs[kind], key, path)) is not None:
                reports[item.id] = item
        except (OSError, UnicodeError):
            if '일부 리포트 원본을 읽지 못했습니다.' not in warnings:
                warnings.append('일부 리포트 원본을 읽지 못했습니다.')
    if not ledger.is_file():
        return
    try:
        with ro_connect(ledger, timeout=0.25) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('''SELECT id, kind, key, title, summary, url, publish_status, send_status,
                                 created_at, generated_at, published_at, sent_at FROM reports''').fetchall()
            missing = [row['id'] for row in rows if row['id'] not in reports and row['kind'] in specs
                       and row['publish_status'] == 'ok']
            fallbacks = {}
            for offset in range(0, len(missing), 250):
                keys = missing[offset:offset + 250]
                placeholders = ','.join('?' for _ in keys)
                fallbacks.update((r['id'], r['text']) for r in db.execute(
                    f'SELECT id, text FROM reports WHERE id IN ({placeholders})', keys) if r['text'])
    except sqlite3.Error:
        warnings.append('발행 원장을 읽지 못했습니다. 저장된 원본을 표시합니다.')
        return
    for row in rows:
        kind, key = row['kind'], row['key']
        if kind not in specs or not isinstance(key, str) or not re.fullmatch(r'[0-9A-Za-z-]+', key):
            continue
        start, end = period(key)
        item = reports.get(row['id']) or Report(kind, key, specs[kind]['name'], start, end)
        reports[item.id] = replace(
            item, title=item.title if item.source else row['title'] or item.title, summary=row['summary'] or '',
            publish_status=row['publish_status'], send_status=row['send_status'],
            created_at=_timestamp(row['created_at']), generated_at=_timestamp(row['generated_at']),
            published_at=_timestamp(row['published_at']), sent_at=_timestamp(row['sent_at']),
            public_url=_public_url(row['url']) if row['publish_status'] == 'ok' else None,
            public_text=fallbacks.get(row['id'], ''),
        )


def _journals(runtime, reports, warnings):
    path = runtime / 'nhplug' / 'shared-etf-paper' / 'trading-journal.sqlite3'
    if not path.is_file():
        return
    try:
        with ro_connect(path, timeout=0.25) as db:
            present = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            for kind, table, column in (('journal', 'days', 'day'), ('journal-period', 'periods', 'key')):
                if table not in present:
                    continue
                for key, updated in db.execute(f'SELECT {column}, updated FROM {table}'):
                    start, end = period(key)
                    if start is None:
                        continue
                    report_id = f'{kind}:{key}'
                    label = report_pages.BY_KEY[kind]['name']
                    item = reports.get(report_id) or Report(kind, key, f'{report_pages.period_label(kind, key)} {label}', start, end)
                    reports[report_id] = replace(item, has_data=True, data_version=updated, journal_db=path)
    except sqlite3.Error:
        warnings.append('자동 데이터 일지 원장을 읽지 못했습니다.')


def _audit_paths(runtime, repo):
    yield from ((path, runtime) for path in (runtime / report_pages.REVIEWS).glob('*.md'))
    yield from ((path, repo) for path in (repo / '.scratch').glob('trading-audit-*.md'))


def _audits(runtime, repo, reports, warnings):
    for path, root in _audit_paths(runtime, repo):
        matched = _AUDIT_FILES.fullmatch(path.name)
        if not matched:
            continue
        name, key = matched['name'], matched['day']
        when, _ = period(key)
        if when is None:
            continue
        kind = {'operations-audit': 'intraday-audit', 'trading-audit': 'data-audit', 'close-report': 'close-report',
                'trading-close-report': 'close-report'}.get(name, 'internal-review')
        try:
            source = _safe_path(path, root)
            if source is None:
                continue
            stamp = _stamp(source)
            body = _markdown(source, stamp)
            rounds = (_round_sections(source, stamp) if kind in {'intraday-audit', 'data-audit'} else ())
            item = Report(kind, path.stem, _heading(body, _INTERNAL[kind]), when, when, source=source, source_stamp=stamp,
                          rounds=tuple(dict.fromkeys(label for label, _ in rounds)))
            reports[item.id] = item
        except (OSError, UnicodeError):
            if '일부 내부 감사 파일을 읽지 못했습니다.' not in warnings:
                warnings.append('일부 내부 감사 파일을 읽지 못했습니다.')


@st.cache_data(ttl=300, max_entries=4, show_spinner=False)
def _guide_changes(repo):
    try:
        result = subprocess.run(['git', '-C', str(repo), 'log', '--format=@%cs', '--name-only', '--', 'docs', 'guides'],
                                capture_output=True, text=True, timeout=3, check=True, encoding='utf-8')
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    changes, day = {}, None
    for line in result.stdout.splitlines():
        if line.startswith('@'):
            day, _ = period(line[1:])
        elif day and line.endswith('.md'):
            changes.setdefault(line, day)
    return changes


def _guide_kind(relative, group):
    name = relative.stem
    if 'audit' in relative.parts or re.search(r'review|audit|검토', name, re.I):
        return 'guide-review'
    if re.search(r'operat|automati|safety|guard|diagnostic|configur|integrat|notif|portability|report-pages', name):
        return 'guide-ops'
    if re.search(r'plan|design|strategy|jev|swing|oversold|longterm|premarket|trading', name):
        return 'guide-strategy'
    return {'시작': 'guide-start', '운영': 'guide-ops'}.get(group, 'guide-start')


def _guide_map(repo):
    groups = {}
    index = repo / 'docs' / 'README.md'
    if not index.is_file():
        return groups
    section = ''
    for line in index.read_text(encoding='utf-8').splitlines():
        if line.startswith('## '):
            section = line[3:]
        for ref in re.findall(r'\]\(([^ ()#]+\.md)(?:#[^ )]*)?\)', line):
            if (target := _safe_path(index.parent / ref, repo)) is not None:
                groups.setdefault(target.relative_to(repo), section)
    return groups


def _guides(repo, reports, warnings):
    try:
        guide_map = _guide_map(repo)
    except (OSError, UnicodeError):
        guide_map = {}
        warnings.append('가이드 문서 지도를 읽지 못했습니다.')
    changed = _guide_changes(repo)
    paths = {*(repo / 'docs').glob('*.md'), *(repo / 'docs' / 'audit').glob('*.md'),
             *(repo / 'guides').rglob('*.md'), *(repo / p for p in guide_map if p.parts[0] in {'docs', 'guides'})}
    for path in sorted(paths):
        try:
            relative = path.relative_to(repo)
            source = _safe_path(path, repo)
            if source is None or not source.is_file() or source.relative_to(repo).parts[0] not in {'docs', 'guides'}:
                continue
            kind = _guide_kind(relative, guide_map.get(relative, ''))
            stamp = _stamp(source)
            header = _header(source, stamp)
            # An explicit dated document or a dated filename is meaningful even if it is untracked.
            tagged = re.search(rf'(?m)^(?:작성일\s*[:：]\s*|# .{{0,150}})?({_DAY})(?:\b|$)', header[:700])
            named = re.search(_DAY, path.stem)
            day, _ = period((tagged or named)[1 if tagged else 0]) if tagged or named else (None, None)
            key = relative.with_suffix('').as_posix()
            item = Report(kind, key, _heading(header, path.stem), day, day, source=source, source_stamp=stamp,
                          changed_at=changed.get(relative.as_posix()))
            reports[item.id] = item
        except (OSError, UnicodeError):
            if '일부 가이드 파일을 읽지 못했습니다.' not in warnings:
                warnings.append('일부 가이드 파일을 읽지 못했습니다.')


@st.cache_resource(ttl=30, max_entries=4, show_spinner=False)
def catalog(runtime: Path, repo: Path):
    """Share immutable source metadata across sessions and debounce publisher/file scans."""
    runtime, repo = runtime.resolve(), repo.resolve()
    reports, warnings = {}, []
    _published(runtime, reports, warnings)
    _journals(runtime, reports, warnings)
    _audits(runtime, repo, reports, warnings)
    _guides(repo, reports, warnings)
    return tuple(reports.values()), tuple(warnings)


@lru_cache(maxsize=16)
def _journal_record(path, date_key, version, kind):
    import trading_journal as journal

    load = journal.load if kind == 'journal' else journal.load_period
    if (record := load(date_key, db=path)) is None:
        raise LookupError(date_key)
    return record


def read_journal_record(report):
    """The saved journal snapshot shared by the report and its local account panels."""
    try:
        return _journal_record(report.journal_db, report.key, report.data_version, report.kind)
    except (OSError, sqlite3.Error, TypeError, ValueError, LookupError):
        return None


@lru_cache(maxsize=128)
def _data_journal(path, date_key, version, kind):
    import trading_journal as journal

    record = _journal_record(path, date_key, version, kind)
    render = journal.report_md if kind == 'journal' else journal.period_report_md
    return render(record)


def read_body(report, *, data=False, round_at=None):
    try:
        if report.has_data and (data or not report.source and not report.public_text):
            return _data_journal(report.journal_db, report.key, report.data_version, report.kind)
        if report.source and report.source_stamp:
            if round_at:
                return next((text for slot, text in _round_sections(report.source, report.source_stamp) if slot == round_at), None)
            return _markdown(report.source, report.source_stamp)
        return report.public_text or None
    except (OSError, sqlite3.Error, TypeError, ValueError, LookupError):
        return None


def _normalized(value):
    return normalize('NFKC', value).casefold()


def _excerpt(text, tokens):
    for line in text.splitlines():
        raw = _MD_LINK.sub(r'\1', line).strip(' #>|*')
        folded = _normalized(raw)
        if raw and (positions := [pos for token in tokens if (pos := folded.find(token)) >= 0]):
            start = max(0, min(positions) - 30)
            return ('…' if start else '') + raw[start:start + 150] + ('…' if len(raw) > start + 150 else '')
    return ''


def _contains(text, tokens):
    folded = _normalized(text)
    return all(token in folded for token in tokens)


def _dates(report, basis):
    if basis == 'published':
        day = report.published_at.date() if report.published_at else None
        return day, day
    if basis == 'changed':
        return report.changed_at, report.changed_at
    return report.start, report.end


def _filtered_rounds(rounds, after, before):
    lower = after.strftime('%H:%M') if after else '00:00'
    upper = before.strftime('%H:%M') if before else '23:59'
    return tuple(slot for slot in rounds if lower <= slot <= upper)


def search(reports, *, kinds=(), query='', start=None, end=None, basis='reference', after=None, before=None, oldest=False):
    """Filter metadata first, then read only the bodies that can match a keyword query."""
    return _search(tuple(reports), frozenset(kinds), tuple(_normalized(query).split()), start, end, basis, after, before, oldest)


@lru_cache(maxsize=32)
def _search(reports, kinds, tokens, start, end, basis, after, before, oldest):
    matches = []
    for item in reports:
        if kinds and item.kind not in kinds:
            continue
        first, last = _dates(item, basis)
        if ((start and (last is None or last < start)) or (end and (first is None or first > end))
                or (basis in {'published', 'changed'} and first is None) or (basis == 'round' and not item.rounds)):
            continue
        rounds = item.rounds
        if after or before:
            if basis == 'round':
                rounds = _filtered_rounds(rounds, after, before)
                if not rounds:
                    continue
            elif basis == 'published':
                clock = item.published_at.time().replace(second=0, microsecond=0)
                if not (after or time.min) <= clock <= (before or time.max):
                    continue
        excerpt = ''
        if tokens:
            metadata = f'{item.title}\n{item.summary}\n{item.key}'
            if _contains(metadata, tokens):
                excerpt = _excerpt(metadata, tokens)
            else:
                if basis == 'round':
                    text = ''
                    matched_rounds = []
                    for slot in rounds:
                        part = read_body(item, round_at=slot) or ''
                        if _contains(f'{metadata}\n{part}', tokens):
                            matched_rounds.append(slot)
                            text = text or part
                    if not matched_rounds:
                        continue
                    rounds = tuple(matched_rounds)
                else:
                    text = read_body(item) or ''
                    if not _contains(f'{metadata}\n{text}', tokens):
                        if not (item.has_data and item.source):
                            continue
                        text = read_body(item, data=True) or ''
                        if not _contains(f'{metadata}\n{text}', tokens):
                            continue
                excerpt = _excerpt(text, tokens) or _excerpt(metadata, tokens)
        matches.append(Match(item, excerpt, rounds))

    def order(match):
        item = match.report
        first, last = _dates(item, basis)
        clock = max(match.rounds, default='')
        if not clock and item.published_at:
            clock = item.published_at.strftime('%H:%M:%S')
        return first or date.min, clock, last or date.min, item.id

    return tuple(sorted(matches, key=order, reverse=not oldest))
