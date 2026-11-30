# NH 호출 제한 진단 기록

`~/.vibe-trading/nhplug/api-calls.sqlite3`의 `nh_budget_diagnostics`는 NH 계좌 조회의 요청 시각, 같은 조회 예약·대기, 전체 호출 대기, 관문 통과 시각, 응답 결과와 완료 시각을 기록한다. `nh_send_attempts`는 진단 행의 `rowid`에 연결되며, MCP 클라이언트 호출 직전 시각과 공유(`shared`)·별도(`fresh`) 경로를 시도 순서대로 기록한다. 계좌번호, 인증정보, 요청·응답 본문은 기록하지 않는다. 시간 숫자는 Unix 초이며 표시 시 Asia/Seoul로 변환한다.

```sql
SELECT d.time, d.caller, d.operation, d.tier, d.requested_at,
       d.previous_reservation, d.requested_wait, d.same_wait, d.budget_wait,
       d.admitted_at, d.same_cap_exceeded, d.budget_cap_exceeded, d.outcome,
       s.attempt, s.path, s.sent_at
FROM nh_budget_diagnostics AS d
LEFT JOIN nh_send_attempts AS s ON s.diagnostic_id = d.rowid
WHERE d.time >= '2026-11-27T09:00' AND d.time < '2026-11-27T15:31'
ORDER BY d.time, s.attempt;
```

실패 요청뿐 아니라 근처의 성공 요청도 함께 대조한다. `sent_at`은 로컬 MCP 클라이언트에 전달하기 직전이며 NH 서버 수신 시각은 아니다. 예약 시각은 실제 전송이나 응답 시각이 아니다. 재사용 연결이 실패해 별도 연결로 넘어가면 여러 전송 시도가 같은 진단 행에 연결될 수 있다. 시도가 없는 행은 해당 지점까지 도달하지 못했거나 이전 버전이 기록한 것이다. 진단 기록은 최선 노력 방식이므로 DB 잠금·프로세스 종료 때 누락될 수 있고 30일 보관한다. 실행 중인 프로세스에는 새 코드가 적용되기 전까지 새 상세 기록이 생기지 않는다.

NH 조회용 MCP 연결이 준비된 뒤 공유 관문에서 전송 예산을 확보한다. 공유 연결 실패 후 별도 연결로 다시 조회할 때도 새 슬롯을 사용한다. 화면과 순위처럼 거래 우선권이 없는 조회는 예산 대기 상한에 도달하면 `NHReadBudgetDeferred`로 보류한다. 로컬 보류는 NH의 `IGW42902`와 구분하며, 장중 감사의 `nh_limits.local_read_deferred`에서 호출자별로 확인한다. 응답을 받지 못한 조회를 성공 캐시로 취급하지 않는다.

초당 집계는 고정된 1초 구간의 로컬 MCP 호출이다. 조회는 첫 전송 시각에 집계된다. 재시도별 실제 MCP 전송은 계좌 조회의 `nh_send_attempts`로 확인한다. 거래 우선 경로의 대기 상한과 주문 우선권은 유지하므로 이 집계에는 예외 상황에서 설정값을 넘는 구간이 남을 수 있다.

같은 계좌 조회의 대기 상한을 넘은 화면·순위 등 배경 조회도 로컬에서 보류한다. NH 순위 스캔이 로컬 보류를 받으면 해당 회차를 중단하고 기존 순위의 원래 시각을 유지한다. 감사 DB에 접근할 수 없거나 상세 진단 테이블이 없는 구간의 보류 건수는 미확인이다.
