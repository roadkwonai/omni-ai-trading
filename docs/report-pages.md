# 리포트 발행 (GitHub Pages + Discord 링크)

매매일지·장전 분석·장 마감 개선안·장기투자 리포트 같은 글은 같은 틀의 HTML 페이지로 만들어 GitHub Pages에 올리고, Discord에는 제목·요약·링크만 보냅니다. 체결·마감 요약 같은 짧은 알림은 [알림](notifications.md)에서 다룹니다.

- [지금 상태](#지금-상태)
- [대상과 일정](#대상과-일정)
- [처리 흐름](#처리-흐름)
- [상태 값](#상태-값)
- [재시도와 실패](#재시도와-실패)
- [가리기와 페이지 검사](#가리기와-페이지-검사)
- [디자인](#디자인)
- [대시보드 화면](#대시보드-화면)
- [배포를 켤 때](#배포를-켤-때)
- [명령](#명령)

## 지금 상태

> [!IMPORTANT]
> **배포가 켜져 있습니다(2026-11-19).** 리포트 HTML은 `~/.vibe-trading/report-pages/site`에서 만들어 `roadkwonai/omni-ai-trading`의 `gh-pages` 브랜치로 푸시하고, 페이지가 열리면 Discord로 링크를 보냅니다. 리포트 본문을 텍스트로 대신 보내지 않습니다(사용자 결정 2026-11-18).

| 항목 | 지금 | 비고 |
| --- | --- | --- |
| Pages 저장소 | `roadkwonai/omni-ai-trading` (공개, 2026-11-19) | 코드는 `main`, 사이트는 `gh-pages` |
| Pages 주소 | `https://roadkwonai.github.io/omni-ai-trading/` | 루트 = 랜딩페이지 |
| 리포트 목록 | `https://roadkwonai.github.io/omni-ai-trading/reports/` | 검색 색인 금지(`robots.txt`, 페이지마다 noindex) |
| `.env` `REPORT_PAGES_REPO` | `roadkwonai/omni-ai-trading` | |
| `.env` `REPORT_PAGES_PUSH` | `on` | `off`로 바꾸면 로컬 커밋까지만 |

> [!NOTE]
> **사이트 구조**
> - Pages 루트(`/`)는 Omni AI Trading 랜딩페이지입니다(소스 `landing/`, 배포 `landing/scripts/deploy.sh`). 리포트 발행기는 루트를 건드리지 않습니다.
> - 리포트 목록은 `/reports/index.html`, 데이터는 `/reports/reports.json`입니다. 개별 리포트 주소는 `reports/<종류>/<키>.html`입니다.
> - 랜딩을 고쳤으면 `landing/scripts/deploy.sh`로 다시 올립니다. 발행기는 대기 중인 리포트가 있을 때만 푸시하므로, 리포트가 없는 날의 랜딩 변경은 다음 리포트와 함께 배포됩니다.

## 대상과 일정

`scripts/report_pages.py`의 `REPORTS`가 정합니다.

| 리포트 | 종류 키 | 채널 | 원본 (`~/.vibe-trading/` 아래) | 만드는 작업 |
| --- | --- | --- | --- | --- |
| 장전 상세 분석 | `premarket` | 실시간 | `nhplug/shared-etf-paper/reviews/premarket-YYYY-MM-DD.md` | 평일 08:31 `premarket-analysis-daily` |
| 장기투자 전략 리포트 | `longterm-strategy` | 장기투자 | `nhplug/vibe-longterm/reports/strategy-<키>.md`(+`.json`) | 평일 08:50 · 금 16:50 · 매월 1일 17:20 |
| 장 마감 개선안 | `improvement` | 실시간 | `reviews/improvement-YYYY-MM-DD.md` | 평일 16:15 `trading-daily-improvement` |
| 매매일지 | `journal` | 실시간 | `reviews/journal-YYYY-MM-DD.md`(+`.json`) | 평일 16:40 `trading-journal` |
| 낙폭과대 주간 감사 | `oversold-weekly` | 실시간 | `reviews/oversold-weekly-YYYY-MM-DD.md` | 금 16:45 `oversold-weekly-audit` |
| 기간 매매일지 | `journal-period` | 실시간 | `reviews/journal-YYYY-MM`·`-Qn`·`-Hn`·`YYYY`.md | 매월 1일 17:10 `trading-journal-period` |
| 장기투자 복기·감사 | `longterm-audit` | 장기투자 | `nhplug/vibe-longterm/reviews/audit-<날짜·YYYY-Www·YYYY-MM>.md` | 평일 16:45 · 금 17:40 · 매월 1일 17:45 |

`reviews/`는 `nhplug/shared-etf-paper/reviews/`입니다.

> [!NOTE]
> 코드의 장전 분석 일정 표기는 아직 '평일 08:42 Codex 자동화'로 남아 있습니다. 지금 리포트를 쓰는 것은 08:31 Claude 예약 작업입니다([자동 작업](automation.md#codex-자동화와의-중복)).

HTML로 만들지 않는 것:

| 대상 | 처리 | 이유 |
| --- | --- | --- |
| 체결·주문 계획·장기 NAV·15:40 마감 요약 | `discord_notify`가 텍스트로 바로 발송 | 짧은 매매 알림은 본문으로 바로 보내는 편이 빠름 |
| 장중 매매·차단 감사 기록 | 파일만(`reviews/operations-audit-*.md`) | 매시 갱신되는 내부 점검 기록 |
| 장중 진행 보고 · 장 마감 후 보고 | 예약 작업 대화 보고 | 파일로 남지 않음 |

## 처리 흐름

알림 서비스 `discord-notify`가 30초마다 `report_pages.cycle`을 부릅니다. 바뀐 것이 없으면 아무것도 쓰지 않습니다.

```mermaid
flowchart LR
  S["원본 .md·.json"] --> Q{"Markdown 원본 검수"}
  Q -- 실패 --> D["작성 중<br/>원본이 바뀌면 다시"]
  Q -- 통과 --> G["1 생성<br/>새 파일이거나 해시가 바뀜"]
  G --> K{"페이지 검사"}
  K -- 실패 --> GF["생성 실패 기록"]
  K -- 통과 --> P["2 게시<br/>사이트 git 커밋"]
  P --> PO{"푸시 켜짐<br/>저장소·토큰 있음"}
  PO -- 아니오 --> W["대기<br/>푸시 꺼짐·설정 없음"]
  PO -- 예 --> PU["Pages 브랜치로 푸시"]
  PU --> T{"검사 대상이면<br/>원본 템플릿 통과"}
  T -- 아니오 --> D
  T -- 예 --> L{"페이지가 200으로 열림"}
  L -- 아니오 --> WL["게시 확인 중<br/>15분 넘으면 사유 기록"]
  L -- 예 --> SD["3 발송<br/>Discord 링크"]
```

1. **생성**: 원본이 새로 생기거나 해시가 바뀌면 `~/.vibe-trading/report-pages/site/reports/<종류>/<키>.html`을 만듭니다. 목록 페이지와 `reports.json`도 갱신합니다(검색어·종류·연·월·날짜로 찾음).
2. **게시**: 사이트 폴더 git에 커밋하고, 푸시가 켜져 있고 저장소·토큰이 있으면 Pages 브랜치(기본 `gh-pages`)로 푸시합니다. 첫 푸시 때 저장소가 없으면 공개 저장소로 만들고 Pages를 켭니다(`ensure_repository`·`ensure_pages`).
3. **발송**: 게시된 페이지가 HTTP 200으로 열리고 원본 재검사를 통과하면 링크를 보냅니다.
4. **기록**: `~/.vibe-trading/nhplug/report-pages.sqlite3`
   - `reports`: 리포트별 현재 상태(생성·게시·발송)와 실패 사유
   - `events`: 생성·게시·발송·테스트 이력

토큰은 `GIT_CONFIG_*` 환경변수로만 git에 넘깁니다. 명령줄·기록에는 남지 않습니다. 발송 메시지는 아이콘·리포트 이름·기간, 제목, 요약(280자까지), 링크 네 줄입니다.

Markdown 초안은 `scripts/report_templates/source.md`와 리포트별 절 정의를 사용합니다. `scripts/ro report_quality.py template <종류> <키>`로 초안을 만들고 `check <종류> <키> --file .scratch/<초안>.md`로 검사합니다. 장 마감 개선안과 낙폭과대 주간 감사의 `finalize`는 검사 후 최종 파일을 원자적으로 저장합니다. 발행기는 원본 검수, Markdown 보정, 임시 폴더의 HTML 검사 순으로 진행하고 통과본을 게시 목록에 넣습니다.

## 상태 값

| 값 | 화면 표기 | 뜻 |
| --- | --- | --- |
| `pending` | 대기 | 다음 회차에 처리 |
| `off` | 푸시 꺼짐 | `REPORT_PAGES_PUSH`가 `on`이 아니라 로컬 커밋까지만 |
| `not_configured` | 설정 없음 | 저장소나 토큰이 없음 |
| `backoff` | 잠시 뒤 재시도 | 게시 실패 뒤 10분 대기 중 |
| `draft` | 작성 중 | 원본 검사에서 문제를 찾아 공개 생성 또는 링크 발송을 보류 중 |
| `waiting_live` | 게시 확인 중 | 푸시했지만 페이지가 아직 열리지 않음 |
| `ok` / `sent` | 완료 / 발송됨 | |
| `failed` | 실패 | 사유는 화면과 `events`에 |
| `skipped`, `sent_text` | 건너뜀, 텍스트로 발송됨 | 도입 시점 기록(아래) |

도입 시점에 이미 텍스트로 보낸 리포트는 `sent_text`, 한 번도 보내지 않은 2026-11 기간 일지는 `skipped`로 표시했습니다.

## 재시도와 실패

| 단계 | 동작 |
| --- | --- |
| 생성 | 원본이 바뀌거나 강제로 다시 만들 때만 다시 시도합니다(30초마다 반복하지 않음). 링크 주소가 바뀌면 다시 만듭니다. |
| 게시 | 실패하면 10분 간격으로 다시 시도합니다. 푸시가 꺼진 동안 대기 중인 페이지는 git을 건드리지 않습니다. |
| 발송: 연결 실패·429 | 10분 뒤 자동으로 다시 보냅니다(최대 5회). |
| 발송: 웹훅 없음 | 웹훅이 생기면 다시 보냅니다. |
| 발송: 4xx 거절 | 웹훅을 고친 뒤 화면에서 수동으로 다시 보냅니다. |
| 발송: 페이지가 15분 넘게 안 열림 | 사유를 남기고 계속 기다립니다. 열리면 링크를 보냅니다. |
| 수동 재발송 실패 | 이미 보낸 리포트는 '발송됨'을 유지합니다. |

보낼 때마다 바로 기록을 확정해 같은 메시지를 두 번 보내지 않습니다. Discord 멘션(@everyone 등)은 막습니다. 리포트 처리에서 오류가 나도 체결 알림은 계속 발송됩니다.

## 가리기와 페이지 검사

제목·목차·본문과 JSON 필드(핵심 이슈·시나리오·지켜볼 것)에서 다음 값을 `••••`로 가립니다.

- 10자리 이상 숫자(한글이 바로 붙어 있어도)
- 하이픈이 든 계좌번호 형식(숫자 10자리 이상)
- 16자 이상 16진수 해시
- ‘실계좌’가 표시된 문단과 표의 금액·수량
- 키움·토스에서 받은 수치(2026-11-24): 출처가 적힌 표는 안내 한 줄로 바꾸고, 출처를 적은 문장과 NXT 프리마켓 문장의 수치는 `•••`로 가립니다. 로컬 원본과 대시보드에는 그대로 남습니다.

생성한 페이지는 검사(`check`)를 통과해야 합니다. 검사는 `lang`·viewport·description·`noindex`·`<h1>` 하나·본문 랜드마크·건너뛰기 링크가 있는지, 인라인 스크립트·토큰·웹훅 주소가 없는지 봅니다. JSON 값이나 표 칸에 잘못된 값이 있어도 페이지 전체가 실패하지 않습니다.

> [!CAUTION]
> Pages 주소는 공개입니다. 자동 검사는 ‘실계좌’ 표시가 없는 문단·표의 금액이나 수량을 놓칠 수 있습니다. 푸시를 켜기 전에 공개될 제목·요약·본문·표와 초안 상태를 직접 확인하세요.

## 디자인

- 틀: `scripts/report_templates/`의 `_base`·`report`·`journal`·`longterm-strategy`·`index` 템플릿, `report.css`, `index.js`, `theme.js`, 로고·마스코트·파비콘
- 색: 루트 `DESIGN.md`의 역할 토큰. 다크 모드에서는 팔레트를 뒤집습니다. 이익·상승은 빨강, 손실·하락은 파랑이며 표 셀의 부호 숫자에 자동으로 색을 입힙니다.
- 레이아웃: 넓은 화면 1240px, 1024px 이상에서는 목차를 옆에 붙입니다. 테마 버튼(시스템 → 라이트 → 다크)
- 글꼴: Pretendard 공식 동적 서브셋(jsDelivr). 쓸 수 없으면 시스템 글꼴로 대체합니다(자체 호스팅 사본은 성능 점검 뒤 뺌).
- 글 문법: 콜아웃 `> [!SUMMARY]` 등, `==형광펜==`, 자동 등락 막대, `chart` 코드 블록, `archify-<종류>` 흐름도. 규칙은 `.claude/skills/report-html-publisher/references/report-syntax.md`, 검수 기준은 `references/design.md`
- 데이터 리포트에 맞는 규칙만 taste-skill에서 가져왔습니다(한 체계, 평이한 문구, 가장자리 정렬, 접근성, 조용한 움직임). 회사 사이트용 장치(히어로 사진, 셰이더)는 뺐습니다.

## 대시보드 화면

상단 **리포트** 탭에서 저장된 원본·데이터 리포트와 감사 기록을 읽습니다. 검색어, 기간, 카테고리, 리포트 종류로 찾고 **상세 필터 → 날짜 기준 → Pages 게시 시각**에서 게시된 한국시간을 기준으로 좁힐 수 있습니다. 상세 검색과 빈 결과 안내는 [리포트 화면 가이드](dashboard.md#리포트)에서 확인합니다.

**운영 → 리포트 발행**

- 요약 카드
- 리포트 목록: 검색, 종류, 연·월·날짜, 열기 링크
- 행을 고르면: 세 단계 상태와 실패 사유, 다시 생성·게시·발송, HTML 미리보기
- 발송·작업 이력: 발송만 / 실패만 / 전체
- 발행 대상·일정

**다시 발송**은 HTML 생성과 Pages 게시가 완료된 리포트에서 선택할 수 있습니다. 발송 전에 게시된 링크가 열리는지 확인합니다.

운영 → API 연동 목록에는 Discord 웹훅과 GitHub Pages 리포트 항목이 있습니다.

## 배포를 켤 때

2026-11-19에 이 순서로 켰습니다. 새 기기나 새 저장소에서 다시 켤 때도 같습니다. 사용자 확인이 필요한 단계입니다.

1. Pages 저장소를 공개로 바꿉니다(무료 계정에서 Pages를 쓰려면 필요).
2. `.env`를 고칩니다.
   - `REPORT_PAGES_REPO=roadkwonai/omni-ai-trading`
   - `REPORT_PAGES_URL`은 비워 두면 `https://roadkwonai.github.io/omni-ai-trading/`를 씁니다(직접 가진 도메인을 쓰면 적음).
   - `REPORT_PAGES_BRANCH`는 기본 `gh-pages`
3. 푸시 토큰을 확인합니다. `.env`의 `GH_TOKEN`(없으면 저장소 상위 폴더 `.envrc`의 `GH_TOKEN` 또는 `GITHUB_TOKEN`)에 그 저장소 Contents 쓰기 권한이 있어야 합니다. Pages를 코드로 켜려면 Pages 권한도 필요합니다. 권한이 없으면 게시 실패 사유에 HTTP 코드가 남습니다.
4. `.env`의 `REPORT_PAGES_PUSH=off`를 `on`으로 바꿉니다.
5. 알림 서비스를 다시 시작합니다.

   ```bash
   launchctl kickstart -k gui/$(id -u)/com.vibetrading.discord-notify
   ```

   다음 회차에 쌓인 페이지를 푸시하고, 페이지가 열린 리포트부터 링크를 보냅니다. 대기 중이던 리포트는 자동으로 발송됩니다. 오래된 리포트를 따로 보내려면 화면에서 '다시 발송'을 씁니다.

## 명령

```bash
PYTHONPATH=agent:scripts .venv/bin/python scripts/report_pages.py --list                 # 기록
PYTHONPATH=agent:scripts .venv/bin/python scripts/report_pages.py --scan                 # 새·바뀐 리포트 생성
PYTHONPATH=agent:scripts .venv/bin/python scripts/report_pages.py --build journal 2026-11-19 [--force]
PYTHONPATH=agent:scripts .venv/bin/python scripts/report_pages.py --publish              # 사이트 푸시
PYTHONPATH=agent:scripts .venv/bin/python scripts/report_pages.py --send journal:2026-11-19 [--no-live-check]
PYTHONPATH=agent:scripts .venv/bin/python scripts/report_pages.py --cycle                # 생성·게시·발송 한 번
PYTHONPATH=agent:scripts .venv/bin/python scripts/report_pages.py --check FILE           # 만든 페이지 검사
PYTHONPATH=agent:scripts .venv/bin/python scripts/report_pages.py --test-send            # 채널마다 최신 리포트로 테스트 발송
PYTHONPATH=agent:scripts .venv/bin/python scripts/report_pages.py --preview longterm-strategy sample.md [--out DIR]
```

> [!WARNING]
> `--preview`는 기록·게시·발송 없이 그 폴더에만 그립니다. 샘플을 실제 원본 폴더에 두면 진짜 리포트로 발송되므로 샘플은 임시 폴더에 둡니다.

<details>
<summary>변경 이력</summary>

| 날짜 | 변경 |
| --- | --- |
| 2026-11-17 | HTML 발행 준비(생성·게시·발송 파이프라인, 대시보드 화면). 배포는 끔 |
| 2026-11-17 | 디자인 개선: 넓은 화면, 테마 버튼, 콜아웃·형광펜·자동 막대·chart·archify |
| 2026-11-18 | 리포트 본문 텍스트 발송 제거. Pages 배포 전에는 대기 |
| 2026-11-18 | 장기투자 복기·감사(`longterm-audit`) 추가 |
| 2026-11-19 | Pages 저장소를 `roadkwonai/omni-ai-trading`로 정하고 공개, 루트 랜딩·`/reports/` 목록으로 배포 켬 |

랜딩페이지 기획은 `docs/omni-landing-plan.md`에 있습니다(비공개 설계 기록이라 공개 저장소에는 없습니다).

</details>
