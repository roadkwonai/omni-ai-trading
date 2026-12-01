"""Static Jev flow index. Importing this module does not read settings or start services."""
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlencode


@dataclass(frozen=True, slots=True)
class Flow:
    id: str
    title: str
    owner: str
    entry: str
    guide: str
    summary: str
    scope: str
    events: tuple[str, ...] = ()
    settings: tuple[str, ...] = ()
    aliases: str = ''
    retired: bool = False
    snapshot: str | None = None
    event_filter: tuple[str, str] | None = None


DATA, PAPER, LIVE, OBSERVE, REPLAY = '공통 자료', '공유 모의', '실계좌 미러', '관찰', '재현'
RUNNER = 'nh_paper_isolated'

FLOWS = (
    Flow('calendar', '거래일과 개장·마감', 'session_times', 'order_start', 'opening',
         '거래일 확인 → 개장·지연장 확인 → 일반 진입·당일 정리 시간 결정', DATA,
         settings=('entry_cutoff_hhmm', 'flatten_hhmm'), aliases='휴장 장외 지연장'),
    Flow('premarket', '장전 브리프·개장 후보', 'market_movers', 'preopen_round', 'opening',
         '장전 브리프와 NXT 순위 → Jev 후보 → 개장 뒤 정규장 후보 갱신', DATA, snapshot='watchlist'),
    Flow('watchlist', '순위·Jev 관심종목', 'watchlist', 'due', 'strength',
         '순위 후보와 뉴스·분봉·수급 → Jev 비교 → 후보 목록 갱신', DATA, snapshot='watchlist'),
    Flow('news-flow', '종목 뉴스·공시·투자자 수급', 'watchlist', 'enrich', 'data',
         '종목별 수집·캐시 → 출처와 시각 확인 → 판단 입력', DATA),
    Flow('market-context', '코스피·코스닥과 테마·해외 시황', 'market_context', 'summary', 'regime',
         '시장별 지수와 수급 → 해당 종목의 방향·신선도 확인 → 진입·청산 참고', DATA,
         ('market_context', 'entry_market_check'), aliases='프로그램 ETF 외국인'),
    Flow('minute-bars', '완료 분봉·NH 유예·키움 대체', RUNNER, 'kiwoom_bars_in_cycle', 'data',
         '완료봉 부족 또는 NH 조회 실패 → 회차 내 키움 응답 검증 → 출처가 확인된 봉만 사용', DATA,
         aliases='429 호출 제한 캐시 타임아웃 복구 전일 NXT'),
    Flow('jev-input', 'Jev 판단 입력과 응답 검증', 'jev_request', 'prepare_request', 'data',
         '시황·차트·뉴스·복기 → 요청 축소 및 검증 → 응답과 입력 식별자 기록', DATA,
         ('jev_shadow', 'jev_error', 'jev_holding_decision')),
    Flow('regular-entry', '정규 Jev·Decision 매수', RUNNER, 'cycle', 'entry',
         '적용 모델로 후보 평가 → 신뢰도·시장 방향·분봉 확인 → 주문 보호', PAPER,
         ('decision', 'jev_shadow', 'v2_entry_gate'), ('entry_confidence', 'entry_volume_ratio')),
    Flow('strength-entry', '관심종목 강도·슬롯', RUNNER, 'strength_candidate', 'strength',
         '높은 관심 순위와 상승 흐름 확인 → 새 완료봉과 주문 직전 추세 재확인 → 한도 확인', PAPER,
         ('watchlist_strength', 'strength_priority_review'), ('strength_top_n', 'strength_min_prob', 'strength_slot_on')),
    Flow('ipo-entry', '신규주 시초 관찰·슬롯', RUNNER, 'ipo_candidate', 'ipo',
         '장전 상장일·공모가 확인 → 시가·고가·추세 → 전용 슬롯·손절·시간 정리', PAPER,
         ('ipo_open_observation', 'new_listing', 'ipo_seen'), ('ipo_days', 'ipo_slot_on', 'ipo_time_stop_min')),
    Flow('oversold-entry', '낙폭과대 반등', RUNNER, 'oversold_entry', 'oversold',
         '낙폭·변동폭·저가 안정 확인 → Jev 반등 판단 → 한도·전용 청산', PAPER,
         ('oversold_scan', 'oversold_signal'), ('oversold_on',)),
    Flow('oversold-v2', '낙폭과대 선별 v2', RUNNER, 'oversold_v2_entry', 'oversold',
         '시장 급락과 종목 조건 → 별도 시간창·거부권 → 전용 분할·익절·손절', PAPER,
         ('oversold_v2_gate', 'oversold_v2_signal'), ('oversold_v2_on', 'oversold_v2_from_hhmm', 'oversold_v2_until_hhmm')),
    Flow('oversold-reentry', '선별 v2 손절 후 저점 재매수', RUNNER, 'v2_reentry_entry', 'oversold',
         '직전 청산과 저장 계획 확인 → 저점·재진입 조건 → 주문 보호', PAPER, ('v2_execution_gate',)),
    Flow('stop-reentry', '일반 손절 후 회복 재진입', RUNNER, 'reentry_check', 'entry',
         '당일 청산 이력과 회복 조건 확인 → 추격·시장 위험 검토 → 충족 시 재진입 평가', PAPER,
         ('careful_reentry_review', 'post_stop_reentry_check', 'post_stop_reentry_pre_submit')),
    Flow('entry-protection', '매수 차단·호가 근거', RUNNER, 'entry_block', 'safety',
         '거래 시간·보유·종목·시장·호가 확인 → 차단 시 사유와 확인 가능한 호가 기록', PAPER,
         ('v2_entry_gate', 'v2_execution_gate', 'blocked_entry_quote')),
    Flow('inverse', '인버스 시장 위험·관찰 제한', RUNNER, 'entry_confirmation', 'regime',
         '시장 방향과 인버스 조건 확인 → 보류 사유 또는 판단 근거 기록', PAPER,
         ('entry_market_check', 'v2_entry_gate'), aliases='KODEX 인버스'),
    Flow('split-add', '보유 종목 분할 추가 매수', RUNNER, 'scale_in_signal', 'entry',
         '가격·회복·거래 상태 점검 → 분할 단계·한도 확인 → 주문 또는 보류 기록', PAPER,
         ('split_review', 'split_add'), ('scale_signal_add_on', 'scale_step_add_on', 'scale_max_adds', 'add_step_pct')),
    Flow('holding', '보유 재평가·정리 우선순위', RUNNER, 'holding_action', 'exit',
         '최신 호가와 보유 근거 → 보호·청산 조건 → 남은 수량 재평가', PAPER,
         ('holding_quote', 'jev_holding_decision', 'v2_holding_decision')),
    Flow('risk-exit', '조기 감축·손절·하루 손실 보호', RUNNER, 'cycle', 'exit',
         '보유 수량과 적용 손절·손실 기준 확인 → 감축 또는 청산 → 체결 대조', PAPER,
         ('early_trim_decision', 'v2_risk_exit'), ('stop_loss_pct',)),
    Flow('profit-exit', '방어 익절·분할 익절·본전·추적', RUNNER, 'split_step', 'exit',
         '목표와 청산 프로필 확인 → 분할 익절 → 잔량 본전·추적 기준 확인', PAPER,
         ('exit_plan', 'split_take_profit', 'profit_ladder_evidence'), ('trend_half_pct', 'trend_trail_pct')),
    Flow('fade-exit', '수익 중 약화·시황 역전', RUNNER, 'cycle', 'exit',
         '수익 중 약화와 시장 전환 조건 평가 → 적용 경로에 따라 일부 또는 전량 청산', PAPER,
         ('v2_risk_exit',), aliases='fade_exit'),
    Flow('direction-switch', '롱·인버스 방향 전환', RUNNER, 'direction_switch_targets', 'exit',
         '신규 신호와 보유 방향 확인 → 기존 보유 정리 판단 → 중복 노출 확인', PAPER,
         ('direction_switch',), ('direction_switch',)),
    Flow('carry', '당일 정리·보유 이월·스윙 지속', RUNNER, 'overnight_reason', 'closing',
         '종가 조건 확인 → 당일 정리 또는 이월 → 다음 거래일부터 스윙 지속 조건 확인', PAPER,
         ('overnight_hold',), ('overnight_max_manwon', 'swing_max_days')),
    Flow('paper-orders', '모의 주문 보호·체결·취소·정정', RUNNER, 'submit', 'safety',
         '주문 의도와 보호 한도 → 접수 → 부분 체결·잔량·미확인 상태 확인', PAPER,
         ('submitted', 'sell_submitted', 'order_status', 'order_revision_blocked', 'order_revision_submitted')),
    Flow('mirror', '확정 모의 체결에서 미러 목표 계산', 'nh_live_follow', 'step', 'live',
         '확정 모의 체결 → 계좌별 목표·보유 차이 → 독립 실계좌 보호', LIVE),
    Flow('live-orders', '실계좌 보호 주문·미체결·정정', 'nh_guarded_live', 'execute', 'live',
         '별도 계좌 한도와 미확인 주문 확인 → 보호 경로 → 증권사 체결 대조', LIVE),
    Flow('manual-orders', '수동 매수·매도 요청', 'nh_live_follow', 'claim_requests', 'live',
         '선택 계좌의 요청 → 유효기간·보유·한도 → 실행기 주문 보호에서 확인', LIVE, aliases='금액 지정가'),
    Flow('legacy-vibe', '이전 vibe-trading 장중 경로', 'nh_paper_isolated', 'cycle', 'entry',
         '퇴역 경로입니다. 현재 장중 판단은 정규 Jev·Decision 항목에서 확인할 수 있습니다.', PAPER,
         aliases='정규 Jev·Decision', retired=True),
    Flow('inverse-observe', '인버스 매수 보류·가상 결과', 'inverse_observation', 'main', 'research',
         '인버스 매수 보류 회차의 시황과 가격을 모아 가상 결과를 평가', OBSERVE),
    Flow('opening-study', '장초 거래대금 가속·빠른 재평가', 'opening_entry_study', 'study', 'research',
         '저장한 후보·완료봉 → 재평가 시점과 실제 진입 비교 → 분봉 기준 수익률·낙폭', REPLAY,
         aliases='한화시스템 시초'),
    Flow('early-pullback-entry', '조기 후보 첫 눌림 운영 진입', 'early_pullback', 'evaluate', 'entry',
         '조기 선정의 기준점과 최신 완료봉 확인 → 첫 눌림 회복 판단 → 보호 경로', PAPER,
         ('early_pullback_check',), ('early_pullback_on',)),
    Flow('early-pullback', '초기 후보 첫 눌림·횡보 돌파', 'early_pullback_replay', 'main', 'research',
         '장초 후보 → 눌림과 회복 재현 → 가능한 호가와 결과 비교', REPLAY,
         ('pullback_entry_observation',)),
    Flow('strength-recovery', '강도 첫 통과·회복 호가 관찰', 'strength_recovery_observer', 'observe', 'research',
         '급등·고가 근접·반복 미달 → 첫 통과 및 회복의 저장 호가 확인', OBSERVE,
         ('strength_entry_review_trial',), ('strength_review_trial_on',)),
    Flow('strength-volume', '거래량 미달·다음 봉과 5·10·20분', 'strength_entry_replay', 'main', 'research',
         '추세와 거래량 조건 구분 → 최초 호가·다음 완료봉 → 기록된 후속 결과 대조', REPLAY,
         ('strength_volume_observation', 'strength_volume_outcome')),
    Flow('split-study', '격리 분할 매수·첫 주문 축소·3분할·6분할', 'pullback_split_replay', 'main', 'research',
         '확정 진입과 관찰 호가 → 분할·잔량·청산 시나리오 → 비용 후 손익과 낙폭 비교', REPLAY,
         ('pullback_split_observation',), aliases='삼성중공업'),
    Flow('fade-study', '수익 중 약화 일부 감축 비교', 'fade_exit_study', 'study', 'fade-research',
         '확정 전량 청산 → 같은 포지션의 후속 호가 → 일부 감축 가상 손익 비교', REPLAY,
         ('pullback_split_observation',), aliases='산일전기 fade post', event_filter=('exit_reason', 'fade_exit')),
    Flow('fade-quotes', '약화 청산 뒤 후속 호가 표본', 'fade_post_observer', 'capture', 'fade-research',
         '확정 청산과 지원 근거 → 제한된 주기와 종목으로 별도 수집 → 저장된 비교 표본', OBSERVE),
    Flow('ladder-study', '익절 단계 재현', 'profit_ladder_replay', 'main', 'research',
         '저장된 목표·호가·체결 → 익절 단계와 잔량의 결과 비교', REPLAY, ('profit_ladder_evidence',)),
    Flow('ipo-study', '신규주 10분·20분 비교', 'ipo_shadow', 'main', 'research',
         '상장 정보와 시초 완료봉 → 기준별 관찰과 가상 결과 확인', OBSERVE, ('ipo_open_observation',)),
    Flow('blocked-study', '선택·차단 후보의 이후 성과', 'jev_entry_study', 'study_day', 'research',
         '같은 회차 후보·차단·체결 → 저장된 완료봉으로 후속 성과 대조', REPLAY, ('blocked_entry_quote',)),
    Flow('flow-study', '종목 프로그램·ETF 수급 비교', 'jev_program_paper', 'simulated_fill', 'research',
         '같은 날짜 프로그램·ETF 자료 → 가상 주문 비교 → 실제 매매와 별도 집계', REPLAY),
    Flow('closing-study', '종가 V1.1·국내 스윙 v5 검증', 'closing_swing_replay', 'replay', 'closing',
         '시각별 보관 자료 → 종가·스윙 조건 → 다음 거래일과 비용 기준 검증', REPLAY),
    Flow('nxt-virtual', 'NXT 가상 종가·익일 정리', 'nxt_virtual', 'main', 'closing',
         '저녁 후보 → 가상 진입 → 익일 정리 결과를 별도 원장에 저장', OBSERVE),
    Flow('buy-observer', 'Jev 단독 매수 격리 관찰', 'jev_buy_observer', 'observe', 'research',
         'Jev 진입 판단과 후속 호가를 별도 관찰 원장에서 재생', OBSERVE),
    Flow('input-compare', 'Jev 입력 전후 점수·순위 비교', 'jev_input_compare', 'main', 'research',
         '같은 회차의 자료와 비교 조건을 맞춰 판단 점수와 순위 차이 확인', REPLAY),
    Flow('blocked-outcomes', '차단·미매수 신규주 장후 성과', 'blocked_outcomes', 'main', 'research',
         '장중 차단 또는 미매수 사례 → 평가 가능한 후속 분봉 결과', REPLAY),
    Flow('trend-exit-study', '추세형 잔량 청산 비교', 'trend_exit_shadow', 'review', 'research',
         '강도와 시황이 유지된 보유 → 잔량을 청산하는 조건별 가상 결과 비교', REPLAY),
    Flow('live-gap', '공유 모의·실계좌 미러 성과 차이', 'mirror_gap', 'gap', 'research',
         '계좌별 확정 체결 → 기록 시각·가격·비용·보류 근거 비교', REPLAY),
    Flow('regime-study', 'ETF 시장 국면 가상 관찰', 'etf_regime_observer', 'main', 'research',
         '시장 국면별 ETF 가상 경로 → 저장된 성과 비교', OBSERVE),
    Flow('learning', '복기 요약·장후 재료·학습 비교', 'jev_learning_replay', 'main', 'research',
         '확정 거래와 장후 재료 → 시점 기준 입력 요약 → 비교 표본으로 판단 검증', REPLAY),
)

CATALOG = MappingProxyType({item.id: item for item in FLOWS})


STAGES = MappingProxyType({
    'opening': '준비·데이터', 'data': '준비·데이터', 'regime': '준비·데이터',
    'entry': '선정·진입', 'strength': '선정·진입', 'ipo': '선정·진입', 'oversold': '선정·진입',
    'exit': '보유·청산', 'closing': '보유·청산', 'safety': '보호·주문', 'live': '보호·주문',
    'research': '관찰·재현', 'fade-research': '관찰·재현',
})


def stage(item):
    return '관찰·재현' if item.scope in (OBSERVE, REPLAY) else STAGES[item.guide]


def find(query='', scope=None, phase=None):
    terms = query.casefold().split()
    return tuple(item for item in FLOWS if (scope is None or scope == item.scope)
                 and (phase is None or phase == stage(item))
                 and all(term in f'{item.title} {item.aliases} {item.id} {" ".join(item.events)}'.casefold()
                         for term in terms))


def url(flow_id=None):
    params = {'tab': '전략 구조', 'catalog': '1'}
    if flow_id in CATALOG:
        params['flow'] = flow_id
    return '?' + urlencode(params)


def index_markdown():
    return '\n'.join(f'- {item.title} · {item.scope} · `{item.id}`' + (' · 퇴역' if item.retired else '') for item in FLOWS)


def watchlist_schedule():
    from watchlist import OPENING_REFRESH, REFRESH, SIZE

    return f'장전 · 개장 초 {OPENING_REFRESH.total_seconds() / 60:g}분 · 이후 {REFRESH.total_seconds() / 60:g}분 · 상위 {SIZE}종목'


# Keys used on order events. Keep the legacy source addressable for historical records.
ENTRY_SOURCE_FLOW = MappingProxyType({
    'decision': 'regular-entry', 'jev': 'regular-entry', 'consensus': 'regular-entry',
    'watchlist_strength': 'strength-entry', 'new_listing': 'ipo-entry', 'split': 'split-add',
    'vibe-trading': 'legacy-vibe', 'oversold': 'oversold-entry', 'oversold_v2': 'oversold-v2',
    'oversold_v2_add': 'oversold-v2', 'oversold_v2_reentry': 'oversold-reentry', 'manual': 'paper-orders',
})

# The read-only runner also admits general operations and unrelated long-term tools.
READONLY_FLOW = MappingProxyType({
    'oversold_outcomes': 'oversold-entry', 'oversold_research': 'oversold-entry', 'oversold_cases': 'oversold-entry',
    'daily_improvement': 'learning', 'nh_live_shadow': 'mirror', 'etf_regime_observer': 'regime-study',
    'market_movers': 'watchlist', 'jev_explain': 'jev-input', 'strategy_compare': 'live-gap',
    'ipo_shadow': 'ipo-study', 'fade_shadow': 'fade-study', 'overnight_catalysts': 'premarket',
    'mirror_gap': 'live-gap', 'profit_ladder_replay': 'ladder-study', 'profit_fade_replay': 'fade-study',
    'adaptive_reentry_replay': 'stop-reentry', 'strength_entry_replay': 'strength-volume',
    'strength_recovery_observer': 'strength-recovery', 'early_pullback_replay': 'early-pullback',
    'opening_entry_study': 'opening-study', 'fade_exit_study': 'fade-study',
})
READONLY_EXCLUSIONS = MappingProxyType({
    'longterm_report': '장기투자 보고서', 'longterm_audit': '장기투자 감사', 'longterm_cases': '장기투자 사례',
    'us_ideas': '미국 종목 조사', 'intraday_audit': '운영 전반 감사', 'trading_journal': '거래 일지 생성',
    'journal_template': '거래 일지 양식', 'premarket': '시장 전반 장전 보고서',
    'premarket_template': '장전 보고서 양식', 'report_quality': '보고서 형식 검사',
    'preflight': '공통 운영 점검', 'launchd_services': '서비스 등록 상태',
    'audit_incidents': '운영 장애 조사', 'api_load': '공통 API 호출 부하',
})
