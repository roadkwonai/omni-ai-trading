import json

import pytest

import report_quality as quality


@pytest.mark.parametrize(('kind', 'key'), [
    ('premarket', '2026-11-27'), ('journal', '2026-11-27'), ('journal-period', '2026-Q4'),
    ('longterm-strategy', '2026-W48'), ('longterm-audit', '2026-11-27'),
    ('improvement', '2026-11-27'), ('oversold-weekly', '2026-11-27'),
])
def test_each_template_creates_the_expected_outline_without_becoming_publishable(kind, key):
    title, sections = quality.outline(kind, key)
    draft = quality.template_text(kind, key)
    assert draft.startswith(title)
    assert all(section in draft for section in sections)
    assert quality.check_source(kind, key, quality.prepare(kind, key, draft))


def test_research_finalize_keeps_the_previous_file_until_the_draft_passes(tmp_path, monkeypatch):
    key, kind = '2026-11-27', 'improvement'
    path = tmp_path / quality.RESEARCH_FOLDER / f'{kind}-{key}.md'
    path.parent.mkdir(parents=True)
    path.write_text('이전 리포트', encoding='utf-8')
    draft = tmp_path / 'draft.md'
    draft.write_text(quality.template_text(kind, key), encoding='utf-8')
    monkeypatch.setenv('VIBE_TRADING_HOME', str(tmp_path))
    args = ['finalize', kind, key, '--file', str(draft)]
    assert quality.main(args) == 1
    assert path.read_text(encoding='utf-8') == '이전 리포트'
    _, sections = quality.outline(kind, key)
    draft.write_text('검토한 자료의 요약입니다.\n\n' + '\n\n'.join(
        f'## {section}\n\n### 세부\n\n확인한 자료와 원인을 정리했습니다.' for section in sections
    ), encoding='utf-8')
    assert quality.main(args) == 0
    text = path.read_text(encoding='utf-8')
    assert text.startswith(f'# 장 마감 개선안 · {key}\n\n>')
    assert text.count('\n---\n') == len(sections) - 1
    assert not quality.check_source(kind, key, text)


def test_journal_revision_check_rejects_mixed_pair_and_accepts_legacy_pair():
    kind, key = 'journal', '2026-11-27'
    text = quality.prepare(kind, key, quality.template_text(kind, key).replace(
        quality.AUTHOR_PROMPT, '기록 확인 [자료](https://example.com/journal)'))
    meta = json.dumps({quality.JOURNAL_MARKDOWN_HASH: quality.journal_markdown_hash(text)})
    assert not quality.check_source(kind, key, text, extra=meta)
    assert not quality.check_source(kind, key, text, extra='{"summary":"이전 서식"}')
    issues = quality.check_source(kind, key, text + '\n다음 판의 내용\n', extra=meta)
    assert any('같은 판본' in issue for issue in issues)
