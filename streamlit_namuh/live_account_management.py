"""Shared account cards, registration form and confirmed account changes."""
from collections import Counter
from datetime import datetime
from sqlite3 import Error as DatabaseError

import streamlit as st

import accounts
import dialogs
from live_fills import sync_times
from nh_live_broker import KST, require_readonly, verify_linked_disconnect

NAME_HELP = 'Omni 화면에 표시할 이름입니다. 1~40자로 입력하고 계좌번호는 적지 마세요.'
BROKER_HELP = '현재 Omni에 연결할 수 있는 NH 실계좌를 조회합니다. 목록에는 가린 번호만 표시됩니다.'
DISCONNECT_RULE = '보유 종목, 미체결·미확인 주문, 대기 중인 매매 요청이 있으면 연결을 해제할 수 없습니다.'


def guide():
    with st.expander('계좌 관리 가이드', icon=':material/help:'):
        st.markdown(
            '1. **추가·재연결**에서 NH 연결 계좌를 조회하고 가린 번호를 선택하세요. '
            '목록이 비어 있으면 NH에서 해당 계좌가 연결됐는지 확인한 뒤 다시 조회하세요.\n'
            '2. 계좌 카드의 **변경**에서 이름을 수정하거나 다른 NH 계좌로 교체하세요. '
            '같은 계좌의 이름을 바꾸면 잔고·체결·운용 설정은 이어집니다.\n'
            '3. **연결 해제**는 Omni의 현재 목록과 집계에서 해당 계좌를 제외합니다. '
            '기존 기록은 매매내역의 **연결 해제된 계좌 포함**에서 볼 수 있습니다.\n\n'
            f'{DISCONNECT_RULE} 자동매매·실주문이 꺼져 있고 모의 운용금 맞춤을 사용하지 않는 계좌만 진행할 수 있습니다.'
        )


def _discovery(key_for, linked, read, records):
    if st.button('NH 연결 계좌 조회', key=key_for('discover'), help=BROKER_HELP, icon=':material/search:'):
        try:
            require_readonly(read)
            with st.spinner('NH 연결 계좌 확인 중'):
                st.session_state[key_for('discovery')] = accounts.available_live_accounts(linked(), records)
            st.session_state.pop(key_for('candidate'), None)
        except Exception:
            st.session_state.pop(key_for('discovery'), None)
            st.error('NH 연결 계좌를 조회하지 못했습니다. 잠시 뒤 다시 시도해 주세요.')
    choices = st.session_state.get(key_for('discovery'))
    if not choices:
        st.caption('새로 연결할 계좌가 없습니다. NH에서 연결 상태를 확인해 주세요.' if choices == {} else
                   '가린 번호로 계좌를 고르려면 NH 연결 계좌를 먼저 조회하세요.')
    return choices


def _candidate(choices, key_for):
    masked = list(choices.values())
    counts = Counter(masked)
    index = st.selectbox('연결할 NH 실계좌', range(len(masked)), key=key_for('candidate'),
                         format_func=lambda i: f'{masked[i]} (후보 {i + 1})' if counts[masked[i]] > 1 else masked[i],
                         help='NH 앱에 표시된 뒷자리를 비교해 연결할 계좌를 선택하세요.')
    return tuple(choices)[index]


def _save(operation):
    try:
        with st.spinner('계좌 변경 확인 중'):
            return True, operation()
    except BlockingIOError:
        st.warning('실행기가 계좌 주문을 확인하고 있습니다. 처리가 끝난 뒤 다시 시도해 주세요.')
    except ValueError as exc:
        st.warning(str(exc))
    except Exception:
        st.error('계좌 변경 결과를 확인할 수 없습니다. 목록과 주문 상태를 확인한 뒤 다시 시도해 주세요.')
    return False, None


def _editor(root, read, linked, records, key_for, key, baseline, disconnect):
    def close():
        dialogs.close()

    @dialogs.dialog('실계좌 연결 해제' if disconnect else '실계좌 변경')
    def dialog():
        st.text(f"{baseline.get('label') or key} · {baseline.get('masked') or key}")
        records = accounts.stored(root / 'accounts.json')
        if records.get(key) != baseline:
            st.warning('다른 화면에서 계좌 설정이 바뀌었습니다. 닫은 뒤 계좌를 다시 선택해 주세요.')
            return
        operation = '연결 해제' if disconnect else st.radio(
            '변경할 내용', ('이름 변경', '다른 계좌로 교체'), horizontal=True, key=key_for('change-kind'),
            help='이름 변경은 표시 이름만 바꿉니다. 교체는 기존 연결을 해제하고 다른 NH 계좌를 연결합니다.')
        swap = operation == '다른 계좌로 교체'
        if swap or disconnect:
            st.warning('기존 계좌는 현재 잔고와 집계에서 제외됩니다. 거래·손익 기록은 남습니다.')
            st.caption(DISCONNECT_RULE)
        else:
            st.caption('같은 계좌의 잔고와 거래 기록은 계속 표시됩니다.')
        if st.button('취소', key=key_for('cancel'), help='변경을 저장하지 않고 닫습니다.'):
            close()
            st.rerun()
        if swap or disconnect:
            try:
                accounts.check_live_disconnect(records, key, baseline)
            except ValueError as exc:
                st.info(str(exc))
                return
        candidate_key = lambda field: key_for(f'edit-{key}-{field}')
        choices = _discovery(candidate_key, linked, read, records) if swap else None
        if swap and not choices:
            return
        with st.form(candidate_key(f'confirm-{operation}')):
            if swap:
                target = _candidate(choices, candidate_key)
            if not disconnect:
                label = st.text_input('표시 이름', value='' if swap else baseline.get('label', ''), max_chars=40,
                                      help=NAME_HELP, key=candidate_key(f'name-{operation}'))
            confirmed = st.checkbox('대상 계좌와 변경 내용을 확인했습니다.',
                                    key=candidate_key(f'confirmed-{operation}')) if swap or disconnect else True
            submitted = st.form_submit_button(f'{operation} 확인', type='primary')
        if not submitted:
            return
        if not confirmed:
            st.warning('대상 계좌와 변경 내용을 확인한 뒤 체크해 주세요.')
            return

        path = root / 'accounts.json'

        def make_change():
            if not swap and not disconnect:
                return accounts.rename_live(key, label, path, expected=baseline)
            require_readonly(read)
            available = linked()

            def verify(record):
                verify_linked_disconnect(read, root, key, record, available)

            if swap:
                return accounts.replace_live(key, available, target, label, path, expected=baseline, verify=verify)
            return accounts.disconnect_live(key, path, expected=baseline, verify=verify)

        saved, _ = _save(make_change)
        if saved:
            close()
            st.session_state[key_for('message')] = f'{operation}을 완료했습니다.'
            st.rerun()

    dialog()


def _paper_connection(root, number):
    from paper_balance_display import balance_observed_at, paper_display_snapshot

    with st.container(border=True):
        if not isinstance(number, str) or len(number) != 11 or not number.isascii() or not number.isdigit():
            st.text('공유 모의계좌')
            st.caption('NH 모의계좌 연결 설정을 확인할 수 없습니다.')
            return
        st.text(f'공유 모의계좌 · {accounts.mask(number)}')
        snapshot = paper_display_snapshot(root / 'shared-etf-paper', number, None, datetime.now(KST))
        observed = balance_observed_at(snapshot)
        st.caption(
            f'NH 모의계좌 설정됨 · 최근 잔고 확인 {observed.astimezone(KST):%H:%M:%S} KST' if observed else
            'NH 모의계좌 설정됨 · 오늘 확인된 잔고 기록 없음',
            help='공유 모의매매에 지정된 계좌입니다. 잔고 시각은 해당 계좌와 일치하는 실행기 기록에서 읽습니다.',
        )


def render(root, read, linked_accounts, *, prefix, paper_number=None):
    path = root / 'accounts.json'
    records = accounts.stored(path)
    active = {key: r for key, r in records.items() if r.get('kind') == 'live' and not r.get('archived_at')}
    key_for = lambda field: f'{prefix}-manage-{field}'
    if message := st.session_state.pop(key_for('message'), None):
        st.success(message)
    expanded = st.session_state.setdefault(key_for('initially-open'), prefix == 'live' or not active)
    panel = st.expander('계좌 관리', expanded=expanded, on_change='rerun', key=key_for('panel'))
    if not panel.open:
        return
    with panel:
        _paper_connection(root, paper_number)
        st.markdown('**실계좌 연결**')
        if active:
            try:
                completed = sync_times(root, tuple(active), datetime.now(KST).date())
            except (OSError, DatabaseError):
                completed = {}
            cards = st.container(horizontal=True, gap='medium')
            for key, record in active.items():
                with cards.container(border=True):
                    st.text(f"{record.get('label') or key} · {record.get('masked') or key}")
                    stamp = completed.get(key)
                    st.caption(f'오늘 체결 조회 {stamp:%H:%M:%S} KST' if stamp else '오늘 체결 동기화 대기')
                    st.caption(f"자동매매 {'켬' if record.get('auto') is True else '끔'} · "
                               f"실주문 {'켬' if record.get('live_orders') is True else '끔'}", help=
                               '자동매매와 실주문은 계좌·자동매매 화면에서 각각 확인할 수 있습니다.')
                    row = st.container(horizontal=True)
                    edit = row.button('변경', key=key_for(f'change-{key}'), icon=':material/edit:',
                                      help='표시 이름을 바꾸거나 다른 NH 계좌로 교체합니다.')
                    remove = row.button('연결 해제', key=key_for(f'disconnect-{key}'), icon=':material/link_off:',
                                        help='현재 집계에서 계좌를 제외합니다. 거래 기록은 남습니다.')
                    if edit or remove:
                        _editor(root, read, linked_accounts, records, key_for, key, record, remove)
        else:
            st.caption('Omni에 연결된 실계좌가 없습니다.')

        guide()
        st.markdown('**계좌 추가·재연결**')
        st.info('새로 추가하거나 재연결한 계좌는 읽기 전용으로 시작합니다. 저장 후 잔고와 체결이 차례로 동기화됩니다.')
        choice = _discovery(key_for, linked_accounts, read, records)
        if not choice:
            return
        with st.form(key_for('form')):
            selected = _candidate(choice, key_for)
            label = st.text_input('표시 이름', max_chars=40, help=NAME_HELP, placeholder='예: 장기투자용')
            submit = st.form_submit_button('추가·재연결', type='primary', help='선택한 계좌의 조회 연결을 저장합니다.')
        if submit:
            saved, account = _save(lambda: accounts.register_live(linked_accounts(), selected, label, path, require_available=True))
            if saved:
                st.session_state.pop(key_for('discovery'), None)
                st.session_state[key_for('message')] = f'{account} 계좌를 연결했습니다. 잔고와 체결을 동기화하고 있습니다.'
                st.rerun()
