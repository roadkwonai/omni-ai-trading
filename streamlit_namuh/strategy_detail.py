"""Supplemental strategy guides. Research paths describe records and never request a new market read."""
from guide_ui import workflow

TOPICS = {
    'opening': '장전·개장',
    'closing': '종가·스윙 검증',
    'research': '연구·관찰',
    'fade-research': '약화 청산 후 일부 감축 비교',
}

TEXT = {
    'opening': (
        '장전 브리프와 순위·관심종목을 읽고 정규장 개장 뒤 새 후보를 확인합니다. '
        '수집된 자료와 Jev가 실제로 받은 자료는 각각 기록을 봅니다.\n\n'
        '완료된 오늘 분봉이 부족한 개장 초에는 개별주 NXT 프리마켓 체결이나 전 거래일 마감 분봉을 참고합니다. '
        '이를 정규장 당일 분봉으로 기록하지 않습니다. 이월 종목은 개장 초부터 보호 규칙과 보유 판단을 다시 확인합니다.\n\n'
        '휴장, 지연장, 거래일 미확인과 자료 없음이 각각 표시됩니다. 주문 시작 기준은 거래일의 개장 시각과 운영 조정값의 실행기 장 시작 중 더 늦은 시각입니다.'),
    'closing': (
        'Jev 보유 이월은 공유 모의 운영 경로입니다. 첫 이월은 당일 보유 중인 추세형 포지션을 점검하고 '
        '이후 스윙 지속 조건과 최대 거래일을 다시 확인합니다. 실계좌 1은 확인된 모의 체결과 계좌별 보호 경로를 따릅니다.\n\n'
        'NXT 가상 종가매매는 저녁 일반주 후보와 익일 가상 정리를 별도 원장에 저장합니다.\n\n'
        '수동 재현은 전략 구조 → 종가 검증 기록 보기에서 날짜·버전·종목 유형을 고릅니다. '
        '보류는 조건이 미충족된 경우, 자료 부족은 판단 근거가 확인되지 않은 경우입니다. '
        '실제 이월 청산은 판단 회차와 확정 체결을 대조합니다. '
        '참고 가격은 조회된 가격의 변화이고, 가상 체결 손익은 다음 거래일·시각·시장, 유효 호가·잔량과 비용이 확인된 비교입니다.\n\n'
        '확정 종가·장중 증거의 자동 수집과 2~5거래일 스윙 자동 비교는 후속 검증 항목입니다.'),
    'fade-research': (
        '약화로 전량 청산한 확정 체결과 그 회차의 시황·종목·호가를 먼저 대조합니다. '
        '강세 지지와 후속 호가가 제때 확인되면 일부 감축 뒤 잔량을 보유한 결과를 비용 후 손익과 낙폭으로 비교합니다. '
        '보호 청산 근거가 먼저 나오면 잔량 분석에서도 우선 적용합니다. 원장이나 연속 호가가 빠진 사례는 근거 부족으로 남겨 둡니다.'),
    'research': (
        '격리 실험과 재현은 별도 기록에서 결과를 봅니다. 운영 참고 입력은 판단에 실제로 전달됐는지 입력 원장으로 확인합니다.\n\n'
        '진입 연구에는 조기 후보 첫 눌림 재현, 관심종목 강도 회복·거래량 후속, Jev 매수 관찰, 종목 프로그램·ETF 수급 비교가 있습니다. '
        '막힌 후보·신규주·그림자 후보는 장 마감 이후 성과와 대조합니다.\n\n'
        '보유 연구에는 추세형 익절 단계, 수익 중 약화, 종가·스윙 수동 재현이 있습니다. '
        '익절 증거 수집 이벤트와 가상 비교 원장을 구별합니다. 국내 스윙 v5는 독립 연구 경로입니다.\n\n'
        '최근 완결 거래의 복기 요약과 장 마감 뒤 재료는 운영 Jev 입력에 들어갈 수 있습니다. '
        '운영 입력의 포함·누락은 해당 회차 기록에서 확인합니다.'),
}


def flow(key):
    if key == 'opening':
        return workflow(TOPICS[key], [('pre', '개장 전'), ('regular', '개장 후'), ('data', '자료 확인')], [
            ('brief', 'pre', 0, '장전 브리프·순위', '과거 맥락과 후보'),
            ('open', 'regular', 1, '거래일·개장 시각 확인'),
            ('candidate', 'regular', 3, '당일 후보 재확인'),
            ('carry', 'regular', 4, '이월 보유 다시 평가', '기존 보호 규칙 적용'),
            ('bars', 'data', 2, '정규장 완료 분봉', '개장 초에 부족하면 보완'),
            ('fallback', 'data', 3, 'NXT·전일 분봉 참고', '당일 정규장 분봉과 구분'),
        ], [('brief', 'open'), ('open', 'carry', '보유 별도 평가', 'branch'), ('open', 'bars'),
            ('bars', 'candidate'), ('bars', 'fallback', '개장 초 부족', 'branch'),
            ('fallback', 'candidate', '참고', 'async')])
    if key == 'closing':
        from nxt_virtual import SETTINGS

        window = f"{SETTINGS['entry_start']}~{SETTINGS['entry_end']}"
        return workflow(TOPICS[key], [('carry', '운영 보유'), ('nxt', 'NXT 가상'), ('study', '수동 재현')], [
            ('holding', 'carry', 0, '공유 모의 보유'),
            ('hold', 'carry', 2, '정리 또는 이월', '익일 재확인 · 확정 체결 기록'),
            ('evening', 'nxt', 0, '저녁 후보 판단', window),
            ('virtual', 'nxt', 2, '가상 진입·익일 정리', f"{SETTINGS['exit_deadline']} 잔량 정리 · 독립 원장"),
            ('archives', 'study', 0, '저장된 시황·체결·NXT'),
            ('verify', 'study', 1, '다음 거래일·시각 검증'),
            ('result', 'study', 2, '버전별 연구 결과', '참고 가격 또는 가상 손익'),
        ], [('holding', 'hold'), ('evening', 'virtual'), ('archives', 'verify'), ('verify', 'result')])
    if key == 'fade-research':
        return workflow(TOPICS[key], [('proof', '기록 확인'), ('study', '가상 비교')], [
            ('actual', 'proof', 0, '확정 청산·동일 회차'),
            ('support', 'proof', 1, '시장·섹터·호가 지지'),
            ('missing', 'proof', 2, '비교 근거 부족'),
            ('trim', 'study', 2, '일부 감축 가정'),
            ('quotes', 'study', 3, '후속 호가와 보호 청산'),
            ('outcome', 'study', 4, '비용 후 손익·최대 낙폭'),
        ], [('actual', 'support'), ('support', 'trim', '지지 확인'), ('support', 'missing', '근거 부족', 'branch'),
            ('trim', 'quotes'), ('quotes', 'outcome')])
    return workflow(TOPICS[key], [('input', '운영 참고'), ('study', '연구·관찰'), ('records', '기록')], [
        ('learning', 'input', 0, '최근 거래 복기·장후 재료'),
        ('jev', 'input', 2, 'Jev 참고 입력'),
        ('entry', 'study', 0, '눌림·강도·수급 실험'),
        ('hold', 'study', 1, '잔량 익절·종가 재현'),
        ('models', 'records', 3, '운영 입력 원장'),
        ('study', 'records', 2, '연구·관찰 원장'),
    ], [('learning', 'jev'), ('jev', 'models'), ('entry', 'study'), ('hold', 'study')])
