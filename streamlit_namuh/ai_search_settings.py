"""Shared provider controls for the full and compact AI search windows."""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

import streamlit as st

import ai_search
from ai_search_options import EFFORT_LABELS, MODEL_LABELS, MODELS, effort_options
from ai_search_providers import LOCAL_ONLY
import liner_jobs

logger = logging.getLogger(__name__)
_PENDING = 'ai_search_verify_pending'
_NOTICE = 'ai_search_verify_notice'
_SAVE_ERROR = 'ai_search_save_error'
_AUTO_DONE = 'ai_search_auto_done'
_LOOPBACK = frozenset({'localhost', '127.0.0.1', '::1'})
_LOGIN_GUIDES = {
    'codex': 'https://developers.openai.com/codex/auth/',
    'claude': 'https://code.claude.com/docs/en/authentication',
    'antigravity': 'https://antigravity.google/docs/install/',
}
_LOGIN_NAMES = {'codex': 'Codex OAuth 로그인', 'claude': 'Claude OAuth 로그인', 'antigravity': 'Google OAuth 로그인'}
LOCAL_REQUIRED = '이 제공자의 구독 연결은 로컬 대시보드에서 사용할 수 있습니다.'


@st.fragment(run_every=2)
def _wait_for_automatic_check(future, configured, account_state: str) -> None:
    if ai_search.account_status(configured).state != account_state:
        st.rerun()
    if future.done() and st.session_state.get(_AUTO_DONE) is not future:
        st.session_state[_AUTO_DONE] = future
        st.rerun()


def local_oauth_access() -> bool:
    return st.get_option('server.address') in _LOOPBACK and urlsplit(st.context.url or '').hostname in _LOOPBACK


def local_connection_required(configured: ai_search.Selection | None) -> bool:
    return configured is not None and configured.provider in LOCAL_ONLY and not local_oauth_access()


@st.fragment(run_every=2)
def _wait_for_verification() -> None:
    pending = st.session_state.get(_PENDING)
    if pending is None:
        return
    future = pending['future']
    if not future.done():
        if pending.get('oauth'):
            state = ai_search.account_status(pending['selection']).state
            if state != pending['account_state']:
                pending['account_state'] = state
                st.rerun()
            if state != 'connected':
                st.caption('공식 브라우저에서 로그인해 주세요.')
                return
        st.caption('웹 검색과 출처를 확인하고 있습니다.')
        return
    st.session_state.pop(_PENDING, None)
    try:
        result, _, _ = future.result()
        notice = result.message
    except ValueError as exc:
        notice = str(exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning('AI 검색 연결 확인 오류 · %s', type(exc).__name__)
        notice = '연결 확인을 완료하지 못했습니다.'
    st.session_state[_NOTICE] = pending['selection'], notice
    st.rerun()


def _start_connection(configured: ai_search.Selection, *, oauth: bool = False) -> None:
    if st.session_state.get(_PENDING) or (oauth and not local_oauth_access()):
        return
    operation = ai_search.connect_oauth if oauth else ai_search.verify
    future = liner_jobs.submit('내부 조회', '', lambda: operation(configured))
    st.session_state[_PENDING] = {
        'future': future, 'selection': configured, 'oauth': oauth, 'account_state': ai_search.account_status(configured).state,
    }
    st.session_state.pop(_NOTICE, None)
    st.rerun()


def _login_actions(prefix: str, configured: ai_search.Selection, *, pending: bool) -> None:
    provider = configured.provider
    label = ai_search.PROVIDERS[provider]
    local = local_oauth_access()
    if st.button(_LOGIN_NAMES[provider], key=f'{prefix}_provider_oauth', icon=':material/login:', disabled=pending or not local,
                 help='이 기기의 공식 CLI가 브라우저 인증을 시작합니다.'):
        _start_connection(configured, oauth=True)
    if not local:
        st.caption('OAuth 로그인은 이 기기의 로컬 대시보드에서 시작할 수 있습니다.')
    st.link_button(f'{label} 공식 로그인 안내', _LOGIN_GUIDES[provider], icon=':material/help_outline:')


def _save_choice(provider: str, model: str | None = '', effort: str = '', *, prefix: str) -> None:
    if st.session_state.get(_PENDING):
        return
    try:
        selection = ai_search.Selection(provider, (model or '').strip(), effort)
        ai_search.save_selection(selection)
    except OSError:
        st.session_state[_SAVE_ERROR] = 'AI 검색 설정을 저장하지 못했습니다.'
    except ValueError as exc:
        st.session_state[_SAVE_ERROR] = str(exc)
    else:
        st.session_state.pop(_SAVE_ERROR, None)
        st.session_state.pop(_NOTICE, None)
        notice_key = f'{prefix}_notice'
        notice = st.session_state.get(notice_key)
        if notice and notice[0] == 'error' and notice[2].get('configured') not in (None, selection):
            st.session_state.pop(notice_key, None)


def _provider_changed(key: str) -> None:
    if provider := st.session_state[key]:
        saved = ai_search.provider_selection(provider)
        _save_choice(provider, saved.model, saved.effort, prefix=key.removesuffix('_provider_choice'))


def _model_changed(provider: str, key: str) -> None:
    try:
        current = ai_search.selection()
        if current.provider == provider:
            model = (st.session_state[key] or '').strip()
            effort = current.effort if current.effort in effort_options(provider, model) else ''
            _save_choice(provider, model, effort, prefix=key.rsplit('_provider_model_', 1)[0])
    except ai_search.Unavailable as exc:
        st.session_state[_SAVE_ERROR] = str(exc)


def _effort_changed(provider: str, key: str) -> None:
    try:
        current = ai_search.selection()
        if current.provider == provider:
            _save_choice(provider, current.model, st.session_state[key] or '', prefix=key.rsplit('_provider_effort_', 1)[0])
    except ai_search.Unavailable as exc:
        st.session_state[_SAVE_ERROR] = str(exc)


def render(prefix: str, configured: ai_search.Selection | None) -> ai_search.Status:
    """Render one set of controls; verification is shared across both windows."""
    current = configured or ai_search.Selection()
    local_required = local_connection_required(configured)
    future = ai_search.ensure_connection(configured) if not local_required and not st.session_state.get(_PENDING) else None
    account = ai_search.AccountStatus('unavailable', LOCAL_REQUIRED) if local_required else ai_search.account_status(configured)
    status = ai_search.Status(False, LOCAL_REQUIRED) if local_required else ai_search.status(configured)
    provider_name = ai_search.PROVIDERS[current.provider]
    model = ' · ' + MODEL_LABELS.get(current.model, current.model) if current.provider != 'liner' else ''
    effort = ' · ' + EFFORT_LABELS[current.effort] if current.effort else ''
    with st.container(horizontal=True, vertical_alignment='center', gap='small'):
        st.caption(f'{provider_name}{model}{effort}', width='content')
        account_label = {
            'checking': account.message,
            'connected': '계정 연결됨' if current.provider != 'liner' else account.message,
            'required': '로그인 필요' if current.provider != 'liner' else account.message,
            'unavailable': '계정 상태 확인 불가' if configured else account.message,
            'unsupported': '연동 지원 안 됨',
        }.get(account.state, '계정 상태 확인 불가')
        account_tone = 'green' if account.state == 'connected' else 'orange' if account.state == 'checking' else 'gray'
        st.markdown(f':{account_tone}-badge[{account_label}]', help=account.message, width='content')
        explicit = st.session_state.get(_PENDING)
        checking = (future is not None and not future.done()) or bool(
            explicit and explicit['selection'] == configured and account.state == 'connected',
        )
        search_label = '검색 사용 가능' if status.ready else '검색 확인 중' if checking else '검색 사용 불가'
        search_tone = 'green' if status.ready else 'orange' if checking else 'gray'
        recent = ai_search.recent_search_status(configured) if checking and not status.ready else None
        if recent:
            search_label = '최근 검색 검증 통과' if recent.ready else '최근 검색 검증 실패'
        st.markdown(f':{search_tone}-badge[{search_label}]', help=recent.message if recent else status.message, width='content')
    with st.popover('AI 검색 설정', icon=':material/settings:', key=f'{prefix}_provider_settings'):
        if configured and current.provider != 'liner':
            st.caption(account.message)
        st.caption(status.message)
        pending = _PENDING in st.session_state
        provider_key = f'{prefix}_provider_choice'
        saved_provider = configured.provider if configured else None
        if st.session_state.get(provider_key) != saved_provider:
            st.session_state[provider_key] = saved_provider
        st.selectbox(
            '검색 제공자', list(ai_search.PROVIDERS), index=None, placeholder='제공자 선택',
            format_func=ai_search.PROVIDERS.get, key=provider_key, disabled=pending,
            on_change=_provider_changed, args=(provider_key,),
        )
        if error := st.session_state.get(_SAVE_ERROR):
            st.error(error)
        if configured and saved_provider in _LOGIN_GUIDES and account.state == 'required':
            _login_actions(prefix, configured, pending=pending)
        elif saved_provider in _LOGIN_GUIDES and account.state == 'unavailable':
            st.link_button('공식 로그인 안내', _LOGIN_GUIDES[saved_provider], icon=':material/help_outline:')
        if saved_provider == 'liner' and account.state == 'connected' and st.button(
                     '웹 검색 테스트', icon=':material/check_circle:', key=f'{prefix}_provider_verify', disabled=pending,
                     help='Liner 웹 검색과 출처 반환을 확인합니다. API 요금이 발생할 수 있습니다.'):
            _start_connection(configured)
        if (configured and saved_provider != 'liner' and account.state == 'connected'
                and not status.ready and not checking and status.reason not in ('', 'rate_limited')):
            if st.button('검색 다시 확인', key=f'{prefix}_provider_recheck', icon=':material/refresh:',
                         disabled=pending, help='로그인된 계정으로 웹 검색과 원문 출처를 다시 확인합니다.'):
                _start_connection(configured)
        if configured and saved_provider != 'liner':
            model_key = f'{prefix}_provider_model_{saved_provider}'
            if st.session_state.get(model_key) != current.model:
                st.session_state[model_key] = current.model
            models = ('', *MODELS[saved_provider])
            if current.model not in models:
                models += (current.model,)
            st.selectbox(
                '모델', models, index=None, key=model_key, placeholder='모델 선택 또는 직접 입력',
                format_func=lambda model_id: MODEL_LABELS.get(model_id, model_id), accept_new_options=True,
                help='목록에서 선택하거나 모델 ID를 입력하세요. 선택 즉시 저장됩니다.',
                disabled=pending, on_change=_model_changed, args=(saved_provider, model_key),
            )
            effort_key = f'{prefix}_provider_effort_{saved_provider}'
            if st.session_state.get(effort_key) != current.effort:
                st.session_state[effort_key] = current.effort
            levels = effort_options(saved_provider, current.model)
            st.selectbox(
                '추론 강도 (effort)', levels, index=None, key=effort_key, placeholder='추론 강도 선택',
                format_func=EFFORT_LABELS.__getitem__, disabled=pending or len(levels) == 1,
                help='기본값은 CLI 설정을 따릅니다. 선택한 모델에서 사용할 수 있는 강도만 표시합니다.',
                on_change=_effort_changed, args=(saved_provider, effort_key),
            )
        if (notice := st.session_state.get(_NOTICE)) and notice[0] == configured:
            st.caption(notice[1])
    if st.session_state.get(_PENDING):
        _wait_for_verification()
    elif future and (not future.done() or st.session_state.get(_AUTO_DONE) is not future):
        _wait_for_automatic_check(future, configured, account.state)
    return status
