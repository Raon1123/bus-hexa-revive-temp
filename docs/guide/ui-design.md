---
status: living
last_verified: 2026-12-31 (feat/ab-dwell)
audience: 화면·템플릿·CSS·노선도를 수정하는 사람·AI 세션
---

# UI 디자인 설계

> 화면별 상호작용 명세는 `docs/refactor/touchpoints/TP-*.md`, 레거시(Streamlit) 화면과의 동등성은
> `docs/refactor/legacy-ui-reference.md` 에 있다. 이 문서는 **현재 구현된 디자인 시스템**과 수정 규칙을 적는다.
> 경로는 `bushexa/web/` 기준.

## 1. 설계 원칙

1. **서버 렌더링 우선.** 첫 화면은 완성된 HTML 로 그린다. JS 는 보조(HTMX 부분 갱신, 시계, 모바일 아코디언)다.
2. **조용한 자동 갱신.** 폴링 교체는 토스트·깜박임 없이 컨테이너만 바꾼다. 포커스·스크롤·내비는 유지한다.
3. **실패해도 500 을 내지 않는다.** API/캐시 실패 시 오류 배너 + 시간표 fallback 을 보여 주고 폴링은 계속한다.
4. **색만으로 상태를 전달하지 않는다.** 노선 색에는 항상 번호 텍스트, FIRST/SECOND 에는 라벨이 붙는다.
5. **저사양 경로를 보장한다.** `/lite` 는 폰트·JS·CSS 0 의 순수 HTML 표다.
6. **외부 CDN 금지.** htmx·폰트는 `static/vendor/` 에 벤더링되어 있다.
7. **레거시 동등성.** 사이드바 3그룹 IA, 상단 현재시각, 칩형 세그먼트, FIRST `#DC143C` / SECOND `#0000CD`, 버스당 2행·최대 10대, 노선 색 고정.

## 2. 템플릿 계층

| 템플릿 | 역할 |
|---|---|
| `templates/_base.html` | 공개 셸 — 사이드바(3그룹, `(endpoint, emoji, t(key))` 목록), 탑바 `.lang-switcher`(`?lang=ko|en`), flash, footer. 블록: `title`, `page_title`, `extra_head`, `sidebar_nav`, `sidebar_footer`, `content`, `extra_scripts` |
| board, busno, running, unist_timetable(+`css/timetable.css`), unist_board, stops, info(+`css/info.css`), busan(+`css/busan.css`; 노포 루트는 실시간 환승표 외에 '시간표로 보는 연계(예상)' 표 — 743·753 UNIST 출발+추정 소요 → 좋은삼정병원앞, 1224 농소 출발+추정 35분, 근처 실시간 차가 있으면 실시간으로 대체, 소요는 cache-refresh 가 하루 1회 통과기록으로 만드는 `data/nopo_leg_profile.json` 실측(요일구분 표본 ≥ `BUSAN_NOPO_REAL_MIN_N`, 시간대 중앙값)을 우선하고 없으면 `constants.BUSAN_NOPO_*` 추정치로 대체, 실측 칸은 '실측' 표시), seoul, ktx(요일별 KTX 연계표, 일본 시각표형 — 열 = 열차, 행 = 역·정류장, 열차 시·종착 시각 굵게, 중간역은 도착 시각·`レ` 통과·`‖` 다른 갈래, 버스는 ① 513 직행 / ② 진목회관 환승(UNIST 버스 ↔ 울산역 경유 버스 5001·523·318·314·327·413·543) 두 안을 띠로 나누고 더 나은 안의 UNIST 칸을 초록, ② 의 모든 버스 시각 칸에는 작은 글씨 `ktx-busno` 로 버스 번호를 붙이고(열마다 버스가 달라 행 이름에는 번호를 적지 않는다) 진목회관 도착·출발 두 행은 `ktx-hub` 로 강조, 통과 기록이나 시간표가 없어 뺀 버스는 표 아래에 번호로 알린다(`ktx-excluded`, 일부 편만이면 그 기점을 함께), 환승 최소 시간 폼 `?ts=&tj=`(기본 5분), 역 이름 열 sticky, 하단에 구간 소요 분포 표(가장 빠른·중앙값·가장 늦은·하위/상위 10%·표본 수, #21 — 요일구분 표본이 `KTX_LEG_SPREAD_MIN_N`(20) 미만인 구간은 중앙값과 표본 수만 보이고 나머지 칸은 '–' 와 안내문, 프로필에 min·max 가 없으면(옛 형식) 그 칸만 '–' 와 재생성 안내)와 울산역 경유 다른 버스 시간표(기점 시각, #20 — UNIST 정류장에 서는 방향만, 접힌 제목에 번호와 방면. 분포 표에는 환승 상대의 울산역 ↔ 진목회관 구간 중 표본이 있는 것도 나온다), `css/ktx.css`), `macros/_rail_board.html`(열차 목록: `rail_table` 기본 / `rail_board` 발차 안내판 `?view=board`, `css/rail_board.css`) | `_base` 상속 |
| `templates/admin/_admin_base.html` | `_base` 상속, 관리자 사이드바 + 로그아웃 POST 폼 + `css/admin.css` |
| `templates/board_lite.html` | **독립 문서**(상속 없음). `<meta http-equiv="refresh" content="15">`, `<table border=1>`, FIRST/SECOND 는 `*`/`+` 접두 |

### 2.1 HTMX 부분 갱신

| 조각 | 엔드포인트 | 트리거 / swap | hx 속성 위치 |
|---|---|---|---|
| `partial/board_table.html` | `/partial/board` | every 15s, `innerHTML` | `board.html` 의 `#board-table` |
| `stops_partial.html` | `/partial/stops?stop_id=` | every 10s, `outerHTML` | **조각 자신**이 hx 속성을 다시 내보냄(올바른 패턴) |
| `unist_partial.html` | `/partial/unist` | every 30s, `outerHTML` | `unist_board.html` 의 **교체 대상 밖** 폴링 요소(`hx-target="#unist-grid"`) — PERF-06 으로 해결 |
| `partial/timetable.html` | `/partial/timetable?view=a\|b` | every 60s, `innerHTML` | `unist_timetable.html` 의 `#tt-live`(오늘 화면만). 보기 방식을 주소로 넘겨 쿠키가 없어도 방식이 바뀌지 않는다 |

**규칙 1: `outerHTML` swap 이면 폴링 요소를 교체 대상 안에 두지 않는다**(대상 밖 요소 + `hx-target`), 또는 응답 조각이 hx 속성을 다시 포함해야 한다. 아니면 첫 교체 후 폴링이 멈춘다. 안전한 기본은 바깥 컨테이너 고정 + `innerHTML`.

**규칙 2: 폴링은 탭이 보일 때만 돈다(PERF-06).** 표준 트리거(N = 주기 초):
`hx-trigger="every Ns [document.visibilityState==='visible'], visibilitychange[document.visibilityState==='visible'] from:document"`
숨겨진 탭은 요청하지 않고, 다시 보이면 곧바로 1회 갱신한다. 주기는 board 15s, stops 10s, unist 30s, timetable 60s, notices 60s. `/lite` 는 meta refresh 15초라 대상 아님.

조각 템플릿은 `<html>`/`<head>` 없이 쓰고, 전체 페이지가 같은 조각을 `{% include %}` 해 첫 렌더와 갱신 결과를 일치시킨다.

**자동 브라우저 교란(architecture §6)**: `partial/board_table.html` 과 `board_lite.html` 의 `{% if scrape_decoy %}` 블록은 User-Agent 에 자동 브라우저·AI 에이전트 표지(`HeadlessChrome`, Claude 데스크톱 `Claude/<숫자>`, Claude-User·GPTBot 등)가 있을 때만 렌더된다(기존 `.error-banner` 재사용). 안내는 표 아래, 조각 안에 둔다 — 조각 밖에 두면 15초 `innerHTML` 교체와 어긋난다. **headless Chrome 으로 `/board`·`/partial/board`·`/lite` 를 캡처하면 교란된 표가 나온다.** 진짜 화면을 확인할 때는 `--user-agent=` 로 일반 Chrome UA 를 주거나 서버를 `BUSHEXA_SCRAPE_DECOY=0` 으로 띄운다.

**AI 도구용 숨김 안내(architecture §6)**: `_base.html` 의 `<div class="ai-notice" aria-hidden="true">` 는 `partial/ai_notice.html` 을 담고, `style.css` 의 `.ai-notice`(1px clip, 인쇄 때 `display:none`)로 화면에서 감춘다. `display:none`·`hidden` 속성·인라인 style 로 바꾸지 않는다 — 본문 추출기가 그 요소를 버린다. `/lite`(`style.css` 없음)와 `partial/*` 조각에는 넣지 않는다 — `/lite` 에서는 보여 버리고, 조각은 15초마다 교체된다. `partial/ai_notice.html` 은 화면에 보이지 않으므로 글꼴 서브셋 검사에서 빠진다(`scripts/font_subset.py` `HIDDEN_TEXT_FILES`): 중국어·일본어를 써도 되지만, 화면에 보일 문구를 이 파일에 넣지 않는다. `style.css` gzip 상한(9 KB, `tests/web/test_compression.py`)에 여유가 거의 없어 이 규칙에는 설명 주석을 달지 않았다(설명은 `_base.html` 주석).

## 3. 디자인 토큰

### 3.1 색

| 용도 | 값 |
|---|---|
| Primary(사이드바·활성·제목) | `#1a237e` |
| 표 헤더 / hover | `#3949ab` / `#303f9f` |
| 강조(활성 내비 테두리·포커스 링) | `#ff9800` |
| 배경 / 본문 / 테두리 | `#f5f5f5` / `#333` / `#e0e0e0`·`#eee` |
| FIRST / SECOND 태그 | `#DC143C`(깜박임) / `#0000CD` |

**노선 색(고정, 3곳 동기화 필수)**

| 노선 | 색 | |
|---|---|---|
| 513 | `#D32F2F` | 빨강 |
| 713 | `#388E3C` | 초록 |
| 743 | `#1976D2` | 파랑 |
| 753 | `#7B1FA2` | 보라 |
| 1115 | `#F57C00` | 주황 |
| 1413 | `#00838F` | 청록 |

정의 위치: `static/style.css` 의 `.route-NNN { --route }`, `static/css/timetable.css` 의 `.bus-NNN`, `route_diagram.py` 의 `COLORS`(노선도 카드의 `--route`). 새 노선을 추가하거나 색을 바꾸면 세 곳을 함께 고친다. `/timetable` 의 작은 글자는 같은 색을 진하게 한 `--route-ink`(`css/timetable.css`, §6.1)를 쓰므로 그 값도 함께 정한다.

### 3.2 글꼴

- `--font-ui`: Bushexa UI(400/600/700, self-hosted woff2) → 시스템 한글 폰트. Bushexa UI 는 Pretendard 서브셋의 이름이다(아래).
- Bushexa UI 는 Pretendard(Copyright (c) 2021 Kil Hyung-jin, SIL OFL 1.1)의 **서브셋 woff2** 다(원본 한 굵기 약 780 KB → 약 185 KB). 범위는 KS X 1001 한글 2,350자 + ASCII + Latin-1 보충 + 일반 문장부호 + 숫자 기호(Number Forms) + 화살표 + 저장소 화면 문자열 전체(`scripts/font_subset_chars.txt`). 힌팅은 제거했고 레이아웃 기능과 저작권·라이선스 name 항목은 남겼다. **라이선스(확인한 사실)**: Pretendard LICENSE 는 SIL OFL 1.1 이고 'Pretendard'·'Source'·'Inter'·'M PLUS 1' 을 예약 글꼴 이름으로 둔다. 서브셋은 수정본이라 이 이름을 글꼴 이름으로 쓸 수 없으므로 name 표의 글꼴 이름(ID 1·3·4·6·16·17)을 "Bushexa UI" 로 바꿨다(출처 문장 ID 10, 저작권 ID 0, 라이선스 ID 13·14 는 유지). **다시 만들 때도 이름을 바꿔야 한다**(`font_subset.py build` 가 처리). 라이선스 원문과 수정 내용은 `static/vendor/fonts/OFL.txt`. 서브셋 밖 글자(예: '똠', 이모지)는 `unicode-range` 없이 `--font-ui` 의 시스템 폰트로 대체된다(`font-display: swap`).
- 파일명은 `BushexaUI-<굵기>.<sha256 앞 8자리>.woff2` 다(PERF-03 장기 캐시 규칙). 폰트 바이트가 바뀌면 이름이 바뀌고 `style.css` 의 src 3줄이 따라 바뀐다. `build` 는 새 파일 3개 쓰기 → style.css 갱신 → 옛 파일 삭제 순으로 한다. 원본은 git 개정 `f805f8a` 의 blob 에서 읽는다.
- **재생성 순서**: `python3 -m venv <fontenv> && <fontenv>/bin/pip install fonttools==4.69.1 brotli==1.2.1`(프로젝트 의존성 아님, 해시는 이 버전에 묶임) → `python3 scripts/font_subset.py chars` → `<fontenv>/bin/python scripts/font_subset.py build` → `<fontenv>/bin/python scripts/font_subset.py check`(누락 0 이면 종료 코드 0). 운영 중 입력되는 공지·특별시간표·외부 API 정류장 이름은 보장 범위 밖이다.
- `--font-board`(Seoul Namsan)는 정의만 되어 있고 **사용되지 않는다**. 쓰지 않을 거면 새 참조를 만들지 말 것.

### 3.3 레이아웃·반응형

- `main` 최대 폭 900px. 간격 변수는 없다(하드코딩 px).
- 브레이크포인트: **720px** 사이드바 → off-canvas(CSS 체크박스 `#nav-toggle`), **640px** 카드 1열, **560px** `.c-present` 열 숨김, **480px** 보드 모바일 아코디언·44px 터치 타깃(`js/boardmobile.js` 의 `MOBILE_BP=480` 과 동기화), **360px** 추가 축소.
- 다크 모드 없음. 유일한 어두운 면은 opt-in Split-flap 보드(`.dboard.flap`, `#0b0f14` 배경·`#ffb000` 글자).
- Split-flap 모듈(`js/splitflap.js`)은 실물 솔라리 보드를 흉내 낸다: 반쪽 4겹(고정 위·아래면 + 떨어지는 윗날·내려앉는 아랫날), 고정 순서 드럼을 **앞으로만** 한 장씩 등속으로 넘김(시각 `[공백,0–9]`, 노선·행선은 보드에 나온 값 정렬). 모듈 패딩은 `--fpad`, 넘김 속도는 `--flip`(JS 가 모듈마다 ±12% 편차로 지정). 노선색은 반쪽마다 `--route` 를 따로 받으므로 배경을 `--face-*` 변수로 넘기지 말고 반쪽에 직접 쓴다. 15초 갱신이 플립 도중에 오면 `shown`(지금 보이는 날) 에서 새 값까지 이어 넘긴다. **출처:** 동작 모델은 [rainygirl/renkuos-rdeparture](https://github.com/rainygirl/renkuos-rdeparture)(MIT)를 참고했다(코드는 가져오지 않음). 출처는 `splitflap.js` 머리 주석, `board.credit`(Split-flap 모드의 /board 하단), README 에 표기한다.

## 4. 컴포넌트 (모두 `style.css`, 별도 표기 제외)

| 분류 | 클래스 |
|---|---|
| 배너 | `.info-banner`(파랑, 공지), `.warning-banner`(노랑, **두 번 정의됨**), `.error-banner`(주황, API 실패) |
| 빈 상태 | `.empty-state` |
| flash | `.flash-list .flash.{error,warning,success,info}` (admin.css 가 success/error 를 다른 색으로 덮어씀) |
| 표 | `.board-table`, `.stops-table`, `.running-table`(sticky 헤더·첫 열), `table.timetable`, `.timetable-grid`(timetable.css) |
| 출발 게시판 | `.dboard.table`/`.dboard.flap`, `.dboard-toolbar`, `.seg`/`.seg-btn.active`, 행 `.dboard-row.is-first/.is-second/.is-open`, 셀 `.c-time/.c-route-cell/.c-dest/.c-present/.c-flag`, `.tag-first/.tag-second`, `.via-label` |
| 칩 | `.bus-btn`, `.day-btn`(.active) |
| 카드 | `.bus-card-grid`(3열), `.bus-card`, `.bus-card-header`(배경 `var(--route)`), `.entry-live`/`.entry-timetable`, 막차 후 `.bus-card.last-bus`(opacity .6) |
| 정보 페이지 | `.info-table`, `.changelog-list`, `.route-note`, 노선도 `.route-view-toggle`, `.route-view`, `.route-map`, `.route-svg`(`.route-station`, `.route-pill-btn`, `.is-dim`), `.route-chip`, `.route-map-panel`, 목록 `.route-lines`, `.route-stops`(info.css) |
| 관리자 | `.admin-table`, `.admin-form`, `.btn-danger-sm`(admin.css). 몇 분 걸리는 작업은 `RecrawlJob(name=…)` + `/admin/<…>/job/<kind>` 스냅샷 폴링(예: `/admin/rail`) — SSE 는 sync 워커를 붙잡는다 |

알려진 충돌: `.btn-primary` 가 `style.css`(`#1a237e`)와 `admin.css`(`#3182ce`)에서 다르다. 새 버튼은 기존 클래스를 재사용하고 새 색을 만들지 않는다.

## 5. i18n

- `i18n.py` 의 평면 dict `TRANSLATIONS["section.name"]["ko"|"en"]`. 지원 언어 ko(기본)·en.
- 언어 결정: `?lang=` → 쿠키 → ko. `?lang=` 이 유효하면 1년 쿠키 저장.
- 누락 키는 lang → ko → **키 문자열 자체**로 떨어져 화면에 그대로 보인다(누락이 눈에 띄도록).
- 템플릿: `{{ t('board.title') }}`.
- **공지 문구는 i18n 키로 만들지 않는다.** 기한형 공지(`services/notices.py`, `/admin/notices`)가 ko·en 문구와 표시 기간을 데이터로 가진다.
- **새 문구 추가 절차:** ko·en 둘 다 넣은 키 추가 → 템플릿 리터럴을 `t()` 로 교체 → `tests/web/test_i18n.py` 통과 확인.
- 커버리지는 부분적이다(`t()` 호출은 `_base`·`board`·`unist_board` 뿐). 새로 쓰는 공개 화면 문구는 `t()` 로 쓴다.
- **확장 설계는 ADR-014(draft)** — UI 문자열은 코드 사전, 정류소 이름은 관리자가 편집하는 1:1 사전. 정류소 이름·도메인 f-string·상수 라벨을 번역하려면 먼저 ADR-014 를 읽는다.

## 6. 노선도 (`/info`: A 지도 + B 노선별 목록, A/B 테스트)

PR #6 에서 두 방식을 함께 둔다. 첫 방문에 하나를 무작위로 보여 주고(쿠키 `route_map_view`), "지도로 보기 / 목록으로 보기"로 바꿀 수 있다.
노선 사실(정차 순서·경유점·시행일)은 **`route_diagram.py` 한 곳**에만 있고, 목록(B)은 그것을 읽어 만든다.

**A. 개략 지도** — `web/route_diagram.py` → 인라인 SVG. 옛 가로 레인 SVG(라벨 겹침·공유 박스가 사이 레인을 삼킴, PM-014)와 다른 방식이다.

| 데이터 | 의미 |
|---|---|
| `NODES` | 노드 → 격자 좌표 `Node(x, y, label, anchor)`. x 서→동, y 북→남. 실제 위치(TAGO 좌표)를 **참고**해 방향·순서만 맞춘다. `label=None` 은 선 모양용 경유점(정차 아님) |
| `LINE_PATHS` | 노선별 운행 순서(경유점 포함), **최신 노선 기준**. 라벨 있는 노드 = 정차 |
| `ROUTE_CHANGES` | 시행일 있는 변경 `RouteChange(line, effective, old, new, summary)`. 시행일(KST, `get_now`) 전에는 `new` 구간을 `old` 로 되돌려 그린다 |
| `RAILS` | 철도 배경(KTX 경부고속선·동해선). `stations` 정류장에 환승 테두리 |
| `STOP_NOTE` | 정류장 정보 패널 설명 |
| `COLORS`, `LINE_ORDER` | 노선 색(§3.1 동기화), 나란한 구간의 기본 쌓기 순서 |
| `constants.ROUTE_MAP_STOP_LINK` | 정류장 → 실시간 도착 `stop_id`. 값은 반드시 `SERACH_STOPS` 안 |

그리기 규칙과 함정:
- 모든 구간은 가로·세로·45°(`test_paths_octilinear`). 노드 좌표는 서로 겹치면 안 된다(`test_paths_defined`).
- 여러 노선이 같은 구간을 지나면 평행 오프셋으로 나란히 그린다. 쌓는 순서는 구간 양 끝에서 갈라지는 방향(`_side_score`)으로 정해 **교차는 정류장 캡슐 안에서만** 생긴다. 경유점에서 교차가 보이면 경유점을 정류장 쪽으로 옮기거나 경로를 나눈다.
- 이름이 같아도 실제 정차 지점이 다르면 다른 노드: 구영리 `구영`(선바위·우미린·범서파출소 길, 713·753·1115·1413. 1413 은 선바위교를 지나지 않아 목록에서 `route_lines.LINE_STOP_LABEL` 로 '구영리 (우미린)') vs `범서중`(현대2차·우미린2차·범서중 길, 513·743), `태화강역`(1번 정류소, 713·743·753) vs `태화강역광장`(1115).
- 1413 은 공업탑에서 동남쪽의 `수암시장`·`야음시장`·`여천동`을 지나 `울산대교`(라벨 없는 경유점)를 건너 `동구청`·`꽃바위`로 간다.
- 종점 번호표가 다른 선을 덮으면 `route_diagram._PILL_DX` 로 가로로 민다(지금은 UNIST — KTX 선).
- 동서·남북 관계는 `test_rough_geography` 가 지킨다. 좌표를 옮기면 그 테스트와 **브라우저 렌더**(라벨·pill·철도 겹침)를 함께 본다. 옛 경로(시행 전)도 따로 렌더해 본다.
- 상호작용은 `static/js/route_map.js`(노선 강조·정류장 패널·A/B 전환·이벤트). JS 없이도 SVG 는 완성된 그림이고, 전환은 `?view=a|b` 링크로 동작한다.

**B. 노선별 정류장 목록** — `web/route_lines.py` `build_route_lines(today)`. `route_diagram` 의 경로에서 정류장만 뽑고, 시행 전 변경은 "10/3부터"/"10/2까지" 예고로 함께 보인다. 표시명은 `STOP_LABEL`, 링크는 UNIST → `/busno?bus=`, `ROUTE_MAP_STOP_LINK` → `/stops?stop_id=`(미리 선택·즉시 조회).

**A/B 카운터** — `services/route_map_ab.py`, SQLite `route_map_ab_counter`(날짜·이벤트별, 상세는 architecture.md; 예전 `route_map_ab.json` 은 이관 뒤 백업). 노출 `view_a/b` 는 서버가, 전환 `switch_to_a/b`·조작 이벤트는 `POST /info/event`(sendBeacon)로 센다. 관리자 대시보드에 방식별 노출·전환·전환율.

- 텍스트(`VIA_STOPS`, `info.html` 표·배너)는 날짜 게이트가 없으므로 "10/3부터"처럼 문구에 시행일을 적는다.
- 테스트: `tests/web/test_route_diagram.py`(지도 규칙·지리·날짜 게이트·철도·상호작용 속성), `tests/web/test_route_map_page.py`(목록·A/B·`/stops` 미리 선택·관리자 표).
- 수정 후 `/info` 를 브라우저로 열어 두 방식을 모두 눈으로 확인한다.

## 6.1 전체 시간표 (`/timetable`: A 시간순 + B 노선별, A/B 테스트)

첫 방문에 하나를 무작위로 보여 주고(쿠키 `timetable_view`, 90일) "시간순 / 노선별" 링크(`?view=a|b`)로 바꾼다. JS 없이 동작한다.

| 방식 | 모양 |
|---|---|
| A 시간순 | 철도 시각표처럼 행 = 시, 칸 안에 모든 노선의 분을 시각순으로 크게, 바로 아래 노선 번호. 위에 노선 범례 |
| B 노선별 | 행 = 시, 열 = 노선. 머리글에 색 띠·번호·방면·주요 경유지 |

- 두 방식은 같은 스냅샷(`domain/unist_timetable`)을 `partial/timetable.html` 이 다르게 그린 것이다. 다음 출발 5편과 아래 경유 노선 카드는 공통이다.
- **표에는 UNIST 가 기점인 노선만 넣는다.** 그 밖의 노선(지금은 513)은 시간표에 다른 기점의 출발 시각만 있으므로 "UNIST를 거쳐 가는 버스" 카드로 나눈다. 번호가 아니라 기점 목록에 "UNIST" 가 있는지로 가른다. 통과 예상은 `ktx_leg_profile.json` 의 시간대별 중앙값(`constants.VIA_UNIST_LEGS`)이고, 자료가 없으면 비운다.
- **오늘 화면(`?day` 없음)만** 지난 시각(회색)·노선별 다음 버스(색 바탕)·지금 시 행을 표시하고 60초마다 갱신한다. `?day=N` 은 표시 없는 시간표다. 오늘 요일 칩은 `/timetable` 로 간다.
- 폭 720px 이하에서는 지난 시간대를 접는다. 펼침 상태는 갱신 영역 **밖**의 체크박스 `#tt-fold` 가 갖는다(안에 두면 60초마다 다시 접힌다). 남은 시간대가 없으면 접지 않는다.
- 글자색은 노선 색을 진하게 한 `--route-ink`(`css/timetable.css`)다. 원래 색은 흰 바탕 대비가 낮아(1115 `#F57C00` 2.70) 띠·네모 표식(`.bus-N`)에만 쓴다. `test_ink_colors_are_readable` 이 대비 4.5 이상을 확인한다.
- 집계는 `services/timetable_ab.py`(이벤트 `tt_view_*`·`tt_switch_to_*`, 노선도와 같은 SQLite 표). 60초 갱신은 노출로 세지 않는다. 관리자 대시보드 "전체 시간표 A/B 테스트".
- **머무른 시간**(`/info`·`/timetable` 공통): `static/js/ab_dwell.js` 가 화면을 연 뒤 처음 벗어날 때(탭 전환·닫기·이동)까지의 시간을 한 번 보내고, `services/ab_dwell.py` 가 8개 구간(5초 미만 … 5분 이상)의 횟수로만 센다. 받는 주소는 `/info/event`·`/timetable/event`(`e=dwell&v=a|b&ms=`). 새로고침 없이 방식을 바꾸는 `/info` 는 `ab:switch` 이벤트로 앞뒤 방식을 나눠 잰다. 짧은 시간이 나쁜 결과라는 뜻은 아니다(빨리 찾았을 수 있다). 자바스크립트가 꺼진 접속은 표본에 없으므로 노출 수와 다르다.
- 테스트: `tests/domain/test_unist_timetable_today.py`, `tests/web/test_timetable_ab.py`, `tests/web/test_ab_dwell.py`.

## 7. 알려진 UI 결함 (2026-09-29)

| 항목 | 내용 | 위치 |
|---|---|---|
| ~~`/unist` 자동 갱신이 1회 후 멈춤~~ **해결됨(PERF-06)** | 원인: hx 속성이 `outerHTML` 로 교체되는 `div#unist-grid` 에만 있어 교체 후 사라졌다. 해결: 폴링 요소를 교체 대상 밖에 두고 `hx-target="#unist-grid"` 로 교체(초기 렌더의 중복 id 도 사라짐) | `templates/unist_board.html` |
| `/lite` 에 공지 배너 없음 | 743 공지 같은 운영 공지가 lite 사용자에게 보이지 않는다 | `templates/board_lite.html` |
| 변경이력 추가/삭제가 audit 되지 않음 | 다른 관리자 편집은 `_audit` 기록 | `routes/admin.py` changelog 핸들러 |
| 미사용 웹폰트 | SeoulNamsan 3종(약 3.4MB)이 번들에 있으나 참조 없음 | `static/vendor/fonts` |

## 8. 관리자 UI 규약

- 모든 폼에 `<input type="hidden" name="csrf_token" value="{{ session['csrf_token'] }}">`. fetch/XHR 은 `X-CSRFToken` 헤더.
- 흐름은 **POST → `flash(msg, "success"|"error")` → redirect (PRG)**. 파괴적 버튼은 `onclick="return confirm(...)"`.
- 편집 액션은 `_audit(action, **details)` 로 감사 로그를 남긴다.
- 장시간 작업은 SSE: POST 가 `job_id` 반환 → `EventSource` 가 `progress`/`done`/`error` 수신(`static/js/admin-recrawl.js`). 잡 상태는 **파일**에 둔다(워커 간 공유, [PM-015](../refactor/postmortems/PM-015-per-process-state-under-gunicorn.md)).
- 진행 표시 영역은 `aria-live="polite"`.

## 9. 접근성·성능 체크리스트

- [ ] 선택 UI 는 `<a>` 또는 `<select>` — 키보드 도달 가능.
- [ ] 모바일 인터랙티브 셀은 `role="button" tabindex="0" aria-expanded` + Enter/Space.
- [ ] 애니메이션은 `prefers-reduced-motion` 에서 끈다(flap 사례).
- [ ] 상태는 색 + 텍스트.
- [ ] 새 정적 자원은 `static/vendor/` 에 두고 CDN 을 쓰지 않는다.
- [ ] 무거운 자원이 추가되면 `/lite` 경로는 영향이 없는지 확인한다.
- [ ] 응답 시간은 `Server-Timing` 헤더(`web/timing.py` 의 `span()`)로 본다.
- [ ] headless Chrome 캡처로 출발 게시판을 확인할 때는 일반 UA(`--user-agent=`)를 준다 — 기본 UA 면 교란 화면이 나온다(§2.1). Claude 데스크톱 앱의 브라우저로 열어도 교란 화면이다.
