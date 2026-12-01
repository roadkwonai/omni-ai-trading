from datetime import date, datetime, timezone

import pytest

import schedule_view as V


@pytest.fixture(autouse=True)
def fresh_schedule_snapshot():
    V._job_snapshot.clear()
    yield
    V._job_snapshot.clear()


def test_times_read_as_spans_and_a_day_is_one_row_per_job():
    assert V.times_text([(7, 40), *[(8, m) for m in range(0, 60, 5)], (9, 0), (9, 10)]) == '07:40 · 08:00~09:00 5분마다 · 09:10'
    assert V.times_text([(h, 20) for h in range(9, 16)]) == '09:20~15:20 매시'
    assert V.times_text([(8, 20), (8, 53)]) == '08:20 · 08:53'
    job = {'kind': 'launchd 서비스', 'key': 'p', 'name': '장전 자료 수집', 'state': '종료', 'what': 'scripts/premarket.py', 'always': False,
           'days': frozenset(range(5)), 'monthday': None, 'date': None, 'times': [(7, 40), (8, 0), (8, 5)]}
    rows = V.day_rows([job], date(2026, 11, 20))
    assert rows == [{'첫 시작': '07:40', '구분': 'launchd 서비스', '작업': '장전 자료 수집', '이날 시각': '07:40 · 08:00 · 08:05', '횟수': 3,
                     '상태': '종료', '하는 일': 'scripts/premarket.py'}]


def _page():
    import dialogs
    import schedule_view
    dialogs.keep_open()
    schedule_view.render()


def test_the_tab_shows_every_kind_and_the_days_timeline():
    from streamlit.testing.v1 import AppTest
    page = AppTest.from_function(_page, default_timeout=60).run()
    assert not page.exception, page.exception
    full = page.dataframe[0].value
    assert {'launchd 서비스', 'Claude 예약 작업'} <= set(full['구분'])
    assert '장기투자 실행기' in set(full['작업'])
    assert {'일정', 'AI', '설정 모델', '최근 실행', '최근 실행 모델', '최근 결과'} <= set(full.columns)


def test_job_rows_show_configured_and_observed_models_separately():
    jobs = [{'name': '감사', 'kind': 'Claude 예약 작업', 'state': '등록됨', 'when': '평일 09:20',
             'provider': 'Claude', 'model': '지정 Sonnet', 'last_model': 'Opus', 'last_status': '완료',
             'last_run': datetime(2026, 11, 25, 0, 20, tzinfo=timezone.utc)}]
    row = V.job_rows(jobs)[0]
    assert row['설정 모델'] == '지정 Sonnet'
    assert row['최근 실행 모델'] == 'Opus'
    assert row['최근 실행'] == '2026-11-25 09:20:00'
    assert V.date_text(None) == '기록 없음'


def test_sort_toggles_list_order_and_keeps_the_selected_task(monkeypatch):
    import schedules as S
    import automation_status
    from streamlit.testing.v1 import AppTest

    base = {'kind': 'launchd 서비스', 'state': '종료', 'when': '로그인 시 시작', 'what': '', 'always': True}
    jobs = [
        {**base, 'key': 'none', 'name': '가 자료'},
        {**base, 'key': 'old', 'name': '다 점검', 'last_run': datetime(2026, 11, 25, 9, 20)},
        {**base, 'key': 'observed', 'name': '나 관측', 'last_observed': datetime(2026, 11, 25, 11, 0)},
        {**base, 'key': 'latest', 'name': '라 감사', 'last_run': datetime(2026, 11, 25, 1, 0, tzinfo=timezone.utc)},
        {**base, 'key': 'expired', 'name': '만료된 일회성 점검', 'expired': True},
    ]
    reads = []

    def load_jobs(*args, **kwargs):
        reads.append(1)
        return jobs

    monkeypatch.setattr(S, 'all_jobs', load_jobs)
    monkeypatch.setattr(automation_status, 'processes', lambda: {})
    page = AppTest.from_function(_page).run()
    assert not page.exception
    assert list(page.dataframe[0].value['작업']) == ['라 감사', '다 점검', '나 관측', '가 자료']
    page.selectbox(key='sched_detail_pick').select('launchd 서비스:old').run()
    order = next(widget for widget in page.get('button_group') if widget.key == 'sched_sort')
    order.set_value('이름순').run()
    assert not page.exception
    assert list(page.dataframe[0].value['작업']) == ['가 자료', '나 관측', '다 점검', '라 감사']
    assert page.selectbox(key='sched_detail_pick').value == 'launchd 서비스:old'
    page.checkbox(key='sched_show_expired').check().run()
    assert '만료된 일회성 점검' in page.dataframe[0].value['작업'].values
    assert page.dataframe[0].value.loc[lambda frame: frame['작업'] == '만료된 일회성 점검', '상태'].item() == '만료'
    assert len(reads) == 1
    page.selectbox(key='sched_detail_pick').select('launchd 서비스:expired').run()
    page.button(key='sched_detail').click().run()
    assert next(metric.value for metric in page.metric if metric.label == '등록 상태') == '만료'


def test_detail_opens_retained_history(monkeypatch):
    import sys
    from types import SimpleNamespace
    import schedules as S
    import automation_status
    from streamlit.testing.v1 import AppTest

    job = {'kind': 'Claude 예약 작업', 'key': 'audit', 'name': '장중 감사', 'state': '등록됨',
           'when': '평일 09:20', 'what': '감사', 'always': False, 'days': frozenset(range(5)),
           'monthday': None, 'date': None, 'times': [(9, 20)], 'model': 'Sonnet', 'provider': 'Claude',
           'last_run': datetime(2026, 11, 25, 9, 20), 'last_model': 'Opus', 'last_status': '완료'}
    history = [{'started': datetime(2026, 11, 25, 9, 20), 'finished': datetime(2026, 11, 25, 9, 22),
                'status': '완료', 'model': 'Opus', 'source': 'Claude 세션', 'provider': 'Claude'}]
    monkeypatch.setattr(S, 'all_jobs', lambda *args, **kwargs: [job])
    monkeypatch.setattr(S, 'job_history', lambda *args, **kwargs: history, raising=False)
    monkeypatch.setattr(automation_status, 'processes', lambda: {})
    saved = []
    monkeypatch.setitem(sys.modules, 'schedule_dispatch', SimpleNamespace(OPTIONS={'Claude': ('Sonnet',), 'Codex': ('GPT',)},
                                                                         eligibility=lambda _: '', set_route=lambda *args: saved.append(args)))
    page = AppTest.from_function(_page, default_timeout=60).run()
    assert not page.exception, page.exception
    page.button(key='sched_detail').click().run()
    assert not page.exception, page.exception
    assert any('실행 이력' in item.value for item in page.markdown)
    assert any('Opus' in str(frame.value) for frame in page.dataframe)
    assert any('전환 대기' in item.value for item in page.caption)
    page.selectbox(key='sched_provider_Claude 예약 작업:audit').select('Codex').run()
    assert not page.exception, page.exception
    page.button(key='sched_save_Claude 예약 작업:audit').click().run()
    assert not page.exception, page.exception
    assert saved == [(None, 'audit', 'Codex', 'GPT')]


def test_detail_matches_list_for_services_with_observation_only(monkeypatch):
    import automation_status
    import schedules as S
    from streamlit.testing.v1 import AppTest

    observed = datetime(2026, 11, 25, 1, 0, tzinfo=timezone.utc)
    job = {'kind': 'launchd 서비스', 'key': 'prep', 'name': '장전 수집', 'state': '종료',
           'when': '평일 08:00', 'what': '', 'always': False, 'days': frozenset(range(5)),
           'monthday': None, 'date': None, 'times': [(8, 0)], 'last_observed': observed}
    monkeypatch.setattr(S, 'all_jobs', lambda *_args, **_kwargs: [job])
    monkeypatch.setattr(S, 'job_history', lambda *_args, **_kwargs: [
        {'observed': observed, 'status': '로그 관측', 'source': '서비스 로그'},
    ])
    monkeypatch.setattr(automation_status, 'processes', lambda: {})
    page = AppTest.from_function(_page).run()
    recent = page.dataframe[0].value.iloc[0]['최근 실행']
    assert recent == '관측 2026-11-25 10:00:00'
    page.button(key='sched_detail').click().run()
    assert not page.exception
    assert next(metric.value for metric in page.metric if metric.label == '최근 실행') == recent
    history = next(frame.value for frame in page.dataframe if '기록 출처' in frame.value)
    assert history.iloc[0]['종료·최근 기록'] == recent


def test_migration_dialog_displays_plan_and_applies_selected_profile(monkeypatch):
    import sys
    from types import SimpleNamespace
    import automation_status
    import schedules as S
    from streamlit.testing.v1 import AppTest

    job = {'kind': 'Claude 예약 작업', 'key': 'audit', 'name': '감사', 'state': '등록됨',
           'when': '평일 09:20', 'what': '', 'always': False, 'days': frozenset(range(5)),
           'monthday': None, 'date': None, 'times': [(9, 20)]}
    monkeypatch.setattr(S, 'all_jobs', lambda *args, **kwargs: [job])
    monkeypatch.setattr(automation_status, 'processes', lambda: {})
    exports = []

    def encode(runtime):
        exports.append(runtime)
        return b'{}'

    monkeypatch.setitem(sys.modules, 'schedule_bundle', SimpleNamespace(encode_bundle=encode, validate_bundle=lambda value: None))
    actions = []
    plan = {'id': 'plan1', 'target': 'work', 'state': '대기', 'rows': [
        {'id': 'audit', 'name': '감사', 'when': '평일 09:20', 'source_model': 'Sonnet',
         'target_model': 'GPT', 'status': '준비', 'reason': ''}]}
    monkeypatch.setitem(sys.modules, 'schedule_migration', SimpleNamespace(
        profiles=lambda runtime: [{'id': 'work', 'provider': 'Codex', 'model': 'GPT'}],
        create_plan=lambda runtime, target, **kwargs: plan,
        apply=lambda runtime, key: actions.append(('apply', key)) or {'status': '적용'},
        verify=lambda runtime, key: {'status': '확인'},
        rollback=lambda runtime, key: {'status': '복구'}))
    page = AppTest.from_function(_page, default_timeout=60).run()
    page.button(key='sched_migrate').click().run()
    assert not page.exception, page.exception
    page.button(key='sched_migrate_plan').click().run()
    assert not page.exception, page.exception
    assert any('Sonnet' in str(frame.value) and 'GPT' in str(frame.value) for frame in page.dataframe)
    page.button(key='sched_migrate_apply').click().run()
    assert not page.exception, page.exception
    assert actions == [('apply', 'plan1')]
    assert not exports
    page.button(key='sched_prepare_export').click().run()
    assert len(exports) == 1


def test_register_profile_and_probe_selected_model_from_the_dialog(monkeypatch):
    import schedule_migration as migration
    from streamlit.testing.v1 import AppTest

    configs = []
    probes = []

    def register(runtime, provider, alias, model, **paths):
        configs.append({'id': f'{provider}:{alias}', 'provider': migration.PROVIDERS[provider], 'model': model})
        assert paths == {'config_dir': None, 'credential_file': '/test/private.json'}

    def probe(runtime, target):
        probes.append(target)
        return {**configs[0], 'probe': {'ok': True, 'used_model': 'gemini-test'}}

    monkeypatch.setattr(migration, 'register_profile', register)
    monkeypatch.setattr(migration, 'profiles', lambda _: configs)
    monkeypatch.setattr(migration, 'probe', probe)
    page = AppTest.from_function(_page, default_timeout=60).run()
    page.button(key='sched_migrate').click().run()
    page.session_state['sched_profile_form'] = True
    page.run()
    page.selectbox(key='sched_profile_provider').select('antigravity').run()
    values = {'계정 별칭': 'work', '모델 ID': 'gemini-test', '로컬 인증 파일 경로': '/test/private.json'}
    for item in page.text_input:
        if item.label in values:
            item.set_value(values[item.label])
    next(item for item in page.button if item.label == '프로필 등록').click().run()
    assert not page.exception and configs[0]['id'] == 'antigravity:work' and not probes
    page.button(key='sched_profile_probe').click().run()
    assert probes == ['antigravity:work']
    assert any('응답 모델 gemini-test' in item.value for item in page.caption)
