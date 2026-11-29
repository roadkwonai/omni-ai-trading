"""Markdown template and read-only preflight for report authors and the publisher."""
from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import sys

import report_figures as figures

SKELETON = Path(__file__).with_name('report_templates') / 'source.md'
RESEARCH_FOLDER = 'nhplug/shared-etf-paper/reviews'
AUTHOR_PROMPT = '_작성 전 — 자료를 확인한 뒤 이 문장을 채웁니다._'
RESEARCH_SECTIONS = {
    'improvement': ('장 마감 개선안', ('오늘 숫자', '원인 분석', '낙폭과대 반등', '개선안', '이전 제안 추적', '더 지켜볼 것')),
    'oversold-weekly': ('낙폭과대 주간 감사', ('이번 주 숫자', '엔진 판단 대 사후 결과', '누적 성적(20·60거래일)',
                        '리서치 격자 갱신', '과거 사례집 대비', '제안 — 설정 / 기능·데이터 / 화면',
                        '이전 제안 추적', '다음 주에 볼 것')),
}
KINDS = ('premarket', 'journal', 'journal-period', 'longterm-strategy', 'longterm-audit', *RESEARCH_SECTIONS)
JOURNAL_MARKDOWN_HASH = '_journal_markdown_sha256'


def journal_markdown_hash(text):
    return hashlib.sha256(text.replace('\r\n', '\n').encode('utf-8')).hexdigest()


def outline(kind, key):
    """Title and section order from the writer's existing contract."""
    if kind == 'premarket':
        import premarket_template as template
        return template.title(key), template.headings()
    if kind in {'journal', 'journal-period'}:
        import journal_template as template
        unit = 'day' if kind == 'journal' else template.kind_of(key)
        return template.title(unit, key), template.headings('day' if unit == 'day' else 'period')
    if kind == 'longterm-strategy':
        import longterm_template as template
        return template.title(key), template.SECTIONS
    if kind == 'longterm-audit':
        import longterm_audit as template
        return template.title(key), template.sections(key)
    name, sections = RESEARCH_SECTIONS[kind]
    return f'# {name} · {date.fromisoformat(key):%Y-%m-%d}', sections


def template_text(kind, key):
    title, sections = outline(kind, key)
    if kind == 'longterm-audit':
        import longterm_audit
        return longterm_audit.blank(key)
    if kind == 'longterm-strategy':
        sections = [f'{i}. {s}' for i, s in enumerate(sections, 1)]
    metadata = '\n\n작성: MM/DD HH:MM KST (개장 전 또는 개장 후 사후 작성)' if kind == 'premarket' else ''
    return SKELETON.read_text(encoding='utf-8').format(
        title=title, summary=AUTHOR_PROMPT, metadata=metadata,
        sections='\n\n'.join(f'## {s}\n\n{AUTHOR_PROMPT}' for s in sections),
    )


def prepare(kind, key, text):
    """Format the exact snapshot being checked; keep older research writers' opening summary."""
    text = text.lstrip('\ufeff\r\n').replace('\r\n', '\n')
    if kind in RESEARCH_SECTIONS and text and not text.startswith('# '):
        # The scheduled research prompts historically open with a one-paragraph summary.
        intro, _, rest = text.partition('\n\n')
        if not intro.startswith(('#', '```', '|', '-', '*', '>')) and intro.strip():
            title, _ = outline(kind, key)
            quoted = '\n'.join(f'> {line}' for line in intro.splitlines())
            text = f'{title}\n\n{quoted}\n\n{rest}'
    return figures.format_report_markdown(text)


def check_source(kind, key, text, *, extra=None):
    """Validate normalized Markdown without changing the source, publishing, or opening a database."""
    tokens = figures.markdown_parser().parse(text)
    lines = text.splitlines()
    headings = [(token.tag, token.map[0], tokens[i + 1].content) for i, token in enumerate(tokens)
                if token.type == 'heading_open' and token.tag in {'h1', 'h2'} and token.level == 0 and token.map]
    issues = []
    if not text.startswith('# ') or sum(tag == 'h1' for tag, *_ in headings) != 1:
        issues.append('첫 줄에 제목 한 개가 필요합니다.')
    if not any(tag == 'h2' for tag, *_ in headings):
        issues.append('본문에 ## 절 제목이 없습니다.')
    for i, (tag, line, label) in enumerate(headings):
        if tag != 'h2':
            continue
        end = headings[i + 1][1] if i + 1 < len(headings) else len(lines)
        part = '\n'.join(lines[line + 1:end])
        if not any(t.type != 'hr' for t in figures.markdown_parser().parse(part)):
            issues.append(f'"{label}" 절이 비었습니다.')
    if AUTHOR_PROMPT in text:
        issues.append('작성 전 자리표시가 남아 있습니다.')
    if kind == 'premarket':
        import premarket_template
        issues.extend(premarket_template.check(text, written=True, day=key))
    elif kind in {'journal', 'journal-period'}:
        import journal_template
        issues.extend(journal_template.check(text, 'day' if kind == 'journal' else 'period', written=True))
        meta = None
        if extra:
            try:
                meta = json.loads(extra)
            except (ValueError, UnicodeError):
                meta = None
            if isinstance(meta, dict) and JOURNAL_MARKDOWN_HASH in meta and meta[JOURNAL_MARKDOWN_HASH] != journal_markdown_hash(text):
                issues.append('매매일지 Markdown과 JSON이 같은 판본이 아닙니다.')
        if kind == 'journal':
            import journal_trade_results as trade_results

            version = meta.get(trade_results.VERSION_FIELD) if isinstance(meta, dict) else None
            if version is not None and (type(version) is not int or version != trade_results.VERSION):
                issues.append('지원하지 않는 종목별 체결 요약 템플릿입니다.')
            issues.extend(trade_results.check(text, required=version is not None))
    elif kind == 'longterm-strategy':
        import longterm_template
        issues.extend(longterm_template.check(text, key))
    elif kind == 'longterm-audit':
        import longterm_audit
        issues.extend(longterm_audit.check(text, key))
    elif kind in RESEARCH_SECTIONS:
        title, sections = outline(kind, key)
        if not text.startswith(title + '\n'):
            issues.append(f'제목은 {title} 형식으로 씁니다.')
        if not any(t.type == 'blockquote_open' and t.level == 0 and t.map[0] <= 3 for t in tokens):
            issues.append('제목 아래에 인용문 형식의 핵심 요약이 필요합니다.')
        actual = [re.sub(r'^\d+\.\s*', '', label) for tag, _, label in headings if tag == 'h2']
        if tuple(s for s in actual if s in sections) != sections:
            issues.append('필수 절의 제목 또는 순서가 템플릿과 다릅니다.')
    return issues


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('action', choices=('template', 'check', 'format', 'finalize'))
    parser.add_argument('kind', choices=KINDS)
    parser.add_argument('key')
    parser.add_argument('--file', type=Path)
    args = parser.parse_args(argv)
    if args.action == 'template':
        print(template_text(args.kind, args.key), end='')
        return 0
    if args.file is None:
        parser.error('check, format, finalize는 --file 경로가 필요합니다.')
    if args.action == 'finalize' and args.kind not in RESEARCH_SECTIONS:
        parser.error('finalize는 장 마감 개선안과 낙폭과대 주간 감사에만 사용합니다.')
    try:
        text = prepare(args.kind, args.key, args.file.read_text(encoding='utf-8'))
        issues = check_source(args.kind, args.key, text)
    except (OSError, ValueError) as exc:
        print(f'리포트 원본 검사 실패: {type(exc).__name__}', file=sys.stderr)
        return 1
    if issues:
        print('\n'.join(issues), file=sys.stderr)
        return 1
    if args.action == 'finalize':
        from config_store import write_text

        runtime = Path(os.environ.get('VIBE_TRADING_HOME') or Path.home() / '.vibe-trading').expanduser()
        key = date.fromisoformat(args.key).isoformat()
        target = runtime / RESEARCH_FOLDER / f'{args.kind}-{key}.md'
        write_text(target, text)
        print(target)
    elif args.action == 'format':
        print(text, end='')
    else:
        print('리포트 원본 검사 통과')
    return 0


if __name__ == '__main__':
    sys.exit(main())
