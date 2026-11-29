"""Model and reasoning effort choices for the search providers."""
from __future__ import annotations

EFFORT_LABELS = {
    '': 'CLI 기본값',
    'low': '낮음 (low)',
    'medium': '보통 (medium)',
    'high': '높음 (high)',
    'xhigh': '매우 높음 (xhigh)',
    'max': '최대 (max)',
    'ultra': 'Ultra',
}

_REASONING = ('', 'low', 'medium', 'high', 'xhigh', 'max')
EFFORTS = {
    'liner': ('',),
    'codex': (*_REASONING, 'ultra'),
    'claude': _REASONING,
    'antigravity': _REASONING,
}
MODELS = {
    'codex': ('gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-terra', 'gpt-6.1-sol', 'gpt-6-astra', 'gpt-6-sol',
              'gpt-6-luna', 'gpt-5.6-sol', 'gpt-5.6-terra', 'gpt-5.6-luna'),
    'claude': ('fable', 'opus', 'sonnet', 'haiku'),
    'antigravity': ('gemini-4-hydrogen-high', 'gemini-3.8-flash-medium',
                    'claude-sonnet-4-6', 'claude-opus-4-6-thinking', 'gpt-oss-120b-medium'),
}
MODEL_LABELS = {
    '': 'CLI 기본 모델',
    'fable': 'Claude Fable',
    'opus': 'Claude Opus',
    'sonnet': 'Claude Sonnet',
    'haiku': 'Claude Haiku',
    'gemini-4-hydrogen-high': 'Gemini 4 Hydrogen',
    'gemini-3.8-flash-medium': 'Gemini 3.8 Flash',
    'claude-sonnet-4-6': 'Claude Sonnet 4.6',
    'claude-opus-4-6-thinking': 'Claude Opus 4.6 Thinking',
    'gpt-oss-120b-medium': 'GPT-OSS 120B',
}


def effort_options(provider: str, model: str = '') -> tuple[str, ...]:
    if provider == 'codex' and (model in MODELS['codex'] and model.endswith('-luna')):
        return _REASONING
    if provider == 'claude' and model.startswith(('claude-opus-4-6', 'claude-sonnet-4-6')):
        return ('', 'low', 'medium', 'high', 'max')
    if provider == 'antigravity':
        if model.startswith('gemini-4-hydrogen-'):
            return _REASONING[:-1]
        if model.startswith('gemini-3.8-flash-'):
            return _REASONING[:-2]
        if model in MODELS['antigravity']:
            return ('',)
    return EFFORTS.get(provider, ())


def validate_effort(provider: str, effort: str) -> None:
    if not isinstance(effort, str) or effort not in EFFORTS.get(provider, ()):
        raise ValueError('선택한 제공자가 지원하는 추론 강도를 선택하세요.')
