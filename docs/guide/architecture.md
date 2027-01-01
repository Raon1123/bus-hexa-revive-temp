---
status: living
last_verified: 2026-12-31 (feat/ab-dwell)
audience: 이 저장소에서 작업하는 사람·AI 세션
---

# 아키텍처 설계 (현재 구현 기준)

> `docs/refactor/` 는 리팩터 **당시의 계획**이다. 이 문서는 **지금 코드가 실제로 어떻게 생겼는지**를 적는다.
> 둘이 어긋나면 이 문서와 코드가 우선이며, 어긋난 ADR은 §8 표에 표시한다.
> 코드 구조를 바꾸면 이 문서를 같은 커밋에서 갱신한다.

## 1. 한 장 요약

```text
 울산 BIS API ─┐                        ┌─> bus_arrival_cache (SQLite) ──┐
 국토부 TAGO ──┤  worker-arrival (45s) ─┴─> stop_passage (SQLite) ───────┤
               │  worker-govtrack (15s) ─> bus_timelog (SQLite) + logs.tsv├─> web (gunicorn) ─> 브라우저
 특일정보 API ─┤  worker-cache-refresh ──> holiday_cache.json,            │     (HTMX 폴링 / /lite)
 울산 시간표 ──┤   (하루 1회 02~03시)      data/timetable{,_vacation}/ ───┤
 TAGO 열차·지하철┘                          rail_timetable.json ───────────┘
                                          관리자 편집 JSON (data/*.json) ─┘
```

- **단일 컨테이너 + supervisord 5 program**(앞단 nginx, web, 워커 3개), 저장소는 **SQLite 단일 백엔드**.
- 공개 화면은 외부 API를 **직접 부르지 않는다**. 워커가 채운 캐시/파일만 읽는다(ADR-010).
- API 활용 상세는 [api-usage.md](api-usage.md).

## 2. 런타임 토폴로지

| supervisord program | 명령 | 주기 | 쓰는 것 |
|---|---|---|---|
| `nginx` | `docker/start-nginx.sh` (8000 → web, 주소별 요청 제한, [ADR-015](../refactor/architecture/ADR-015-front-rate-limit.md)) | 요청 | `logs/ratelimit.log` |
| `web` | `python -m bushexa serve` (컨테이너 안 127.0.0.1:8001, gunicorn sync, `BUSHEXA_WEB_WORKERS` 기본 2) | 요청 | 관리자 편집 파일, audit, lockout, recrawl 잡 |
| `worker-govtrack` | `crawl-loop` | 15s, 01~05시 야간 60s | `bus_timelog`, `data/logs.tsv`, `govtrack_state.json`, `govtrack_status.json` |
| `worker-arrival` | `arrival-loop` | 45s | `bus_arrival_cache`, `stop_passage`, `arrival_status.json` |
| `worker-cache-refresh` | `cache-refresh-loop` | 600s 점검, 02~03시 KST 1회 갱신 (철도는 부팅 시에도 그날 미성공이면) | `holiday_cache.json`, `data/timetable/*.json`, `data/timetable_vacation/*.json`, `rail_timetable.json`, `stop_id_check.json`(주 1회) |

- 설정: [docker/supervisord.conf](../../docker/supervisord.conf), [docker/compose.yaml](../../docker/compose.yaml) (canonical podman 판은 루트 `compose.podman.yaml`).
- 포트 **8017(호스트) → 8000(컨테이너)**, healthcheck 는 `/lite`.
- bind mount: `../bushexa`(ro), `../data`(rw), `../secret`(ro), `../logs`.
  - 반영은 **`down` → `up -d --build`**(운영 podman-compose 는 `CONTAINERS_CONF_OVERRIDE=$PWD/containers.conf` 필수). 코드는 bind mount 라 `--build` 는 캐시로 금방 끝나지만, `restart app` 만으로는 새 코드가 반영되지 않았다(2026-09-30). 절차는 change-playbooks §6.
  - 컨테이너가 root 로 돌기 때문에 `data/` 의 런타임 파일이 **root 소유**로 생긴다(로컬에서 `rm`·편집 시 권한 오류 주의).
- Streamlit 시절 레거시는 `archive/streamlit-legacy/` 로 옮겨졌다(pytest 제외, 참고용). `old-stuff/`, `postgres-data/`, `media/` 도 현행 코드가 아니다. 수정 대상이 아니다.

## 3. 패키지 구조와 의존 방향 (헥사고날)

| 모듈 | 책임 |
|---|---|
| `cli.py`, `__main__.py` | argparse 진입점 (`bushexa = bushexa.cli:main`) |
| `config.py` | `AppConfig.from_env()` — env 우선, `secret/` 파일 fallback |
| `fileio.py` | **유일한 파일 쓰기 경로**: `atomic_write_*`, `read_json`, `locked_update_json` |
| `redact.py` | 시크릿 가림 단일 출처 `redact_secrets()` (serviceKey) |
| `time_utils.py` | `KST`, `Clock`/`KSTClock`, `get_weekday`(0 평일·1 토·2 일/공휴일) |
| `logging_setup.py` | KST 포매터 + 역할별 로테이팅 로그 |
| `api_clients/` | 외부 API 어댑터 — `_http`, `ulsan_bis`, `tago`, `holiday`, `composite_location`, `cached_arrival`, `errors` |
| `db/` | `connection`(SQLite WAL·busy_timeout 5000), `schema`, `repo_passage`(정류장 통과 기록), `repo`(`BusLogRepo` — day 필터는 `idx >= 'YYYYMMDD_' AND idx < 'YYYYMMDD`'` 범위식이라 `(route_id, idx)` 인덱스를 탄다. LIKE 는 대소문자 비구분이라 못 탐), `repo_arrival` |
| `crawler/` | `daemon`, `recorder`, `state`, `arrival_poller`, `stop_passage`(통과 판정기, 순수), `cache_refresh`, `timetable_crawl`, `parsers` |
| `data/` | `constants.py`(정적 노선·정류장 메타), `timetable.py`(시간표 로드·검증·캐시) |
| `domain/` | **순수 뷰모델 빌더** — board, board_decoy(자동 브라우저용 교란 출발 게시판, §6), busno, stops, running, unist_board, unist_timetable, busan, seoul, rail_board(발차 안내판·정차역 띠), rail_match(동해선 시각 매칭), trip_match(통과 기록의 차를 시간표 편에 맞춤). client·clock 주입 |
| `services/` | 파일 기반 스토어·에디터 — board_support, holiday_*, special_timetable, via_editor, changelog_editor, crawl_settings, audit_log, auth, backup, recrawl_job, *_status, log_reader, stop_cache, timetable_editor, route_map_ab(노선도 A/B 카운터) |
| `web/` | Flask 팩토리(`app.py`: CSRF·i18n·Server-Timing·정적 캐시), `routes/`, `templates/`, `static/`, `i18n.py`, `route_diagram.py`(노선도 SVG·노선 경로 데이터), `route_lines.py`(노선별 목록 뷰모델), `scrape_guard.py`(자동 브라우저·AI 에이전트 UA 판별·교란 seed·AI 안내 주소 키·robots.txt 본문, §6) |

**정적 파일 캐시 (PERF-03, `web/app.py`)**

- `@app.url_defaults` `_version_static_urls`: `url_for('static', ...)` 에 요청마다 `os.stat` 한 mtime 정수를 `?v=` 로 붙인다(없는 파일·경로 이탈은 생략, 메모리 캐시 없음).
- `@app.after_request` `_static_cache_headers`: 200/304 이고 `v` 가 **현재 파일 mtime 과 같은 숫자**(`_static_file_version`, 요청마다 `os.stat`; 오래된·임의의 숫자 v 는 재검증)이거나 파일명이 `\.[0-9a-f]{8}\.woff2$`(`<이름>.<내용 해시 8자리>.woff2`, PERF-04 와의 약속)면 `Cache-Control: public, max-age=31536000, immutable`. 그 밖은 Werkzeug 기본 no-cache+ETag, 404 는 건드리지 않는다.
- 정적 요청(`request.endpoint == "static"`)은 `_seed_csrf_token`·`_persist_lang` 을 건너뛰어 Set-Cookie·Vary 가 붙지 않는다.
- 응답에 `Set-Cookie` 가 있으면 immutable 을 붙이지 않는다. 세션 쿠키는 after_request 뒤 `save_session` 에서 붙으므로 `_NoImmutableWithCookieInterface`(`SecureCookieSessionInterface` 하위 클래스)가 그 시점에 `Cache-Control: no-cache` 로 되돌린다.

**응답 압축 (PERF-02, `web/app.py`, 의존성 `flask-compress`)**
- gzip 만, 단계 6, 500 B 이상, 대상 형식 `text/html`·`text/css`·`application/javascript`·`text/javascript`·`image/svg+xml`·`application/json`. woff2·png·ico 는 대상이 아니다. `Accept-Encoding` 에 gzip 이 없으면 비압축이고 `Vary: Accept-Encoding` 만 덧붙는다(기존 Vary 는 유지).
- `COMPRESS_REGISTER=False` 로 두고 `_compress_response` 훅을 `_emit_server_timing` 뒤에 등록한다. after_request 는 등록의 역순이므로 압축이 앱 수준 after_request 훅 가운데 가장 먼저 실행되고(블루프린트 훅과 `after_this_request` 는 그보다 먼저 실행된다) Server-Timing 에 압축 시간이 들어간다.
- `COMPRESS_STREAMS=True`(기본): send_file 응답(style.css·htmx.min.js)이 `is_streamed` 로 판정되어 False 면 압축되지 않는다. 정적 파일(`static` 엔드포인트)은 flask-compress 의 `COMPRESS_STREAMING_ENDPOINT_CONDITIONAL`(기본 `["static"]`) 때문에 스트리밍 압축 뒤 `make_conditional` 이 본문을 한 번 모아 `Content-Length`(압축된 실제 바이트, 예: style.css 8991)를 붙인다. 테스트 클라이언트·werkzeug 서버·gunicorn 에서 모두 같다. 그 밖의 스트리밍 응답은 `Content-Length` 없이 청크로 나간다. SSE(`text/event-stream`, `X-Accel-Buffering: no`)는 형식 목록 밖이고 `_compress_response` 가드로도 건너뛴다.
- 206(Range) 응답은 `_compress_response` 가 압축하지 않는다(Content-Range 가 원본 기준). 압축된 200 응답에서는 `Accept-Ranges` 를 제거한다.
- 압축 응답의 ETag 는 `"…:gzip"` 접미로 비압축과 다르고, 조건부 요청(`If-None-Match`)은 304 다. 압축 캐시는 쓰지 않는다(규칙 4: `COMPRESS_CACHE_*` = None).
- 새 의존성 `flask-compress>=1.26` 은 `backports-zstd`·`brotli`(·`brotlicffi` 마커 의존)를 함께 설치하지만 설정은 gzip 만 쓴다.

**의존 규칙 (grep 으로 확인됨, 깨지 말 것)**

- `domain/` 은 `data.constants`, `data.timetable`, `time_utils` 만 import 한다. web·db·services·crawler·api_clients 금지.
- `data/` 는 `fileio` 만, `db/` 는 자기 자신만 import 한다.
- `web` 은 누구도 import 하지 않는다(최상위).
- 알려진 예외 1건: `api_clients/cached_arrival.py` → `db.repo_arrival` (캐시 드롭인 어댑터).

## 4. 저장소

### 4.1 SQLite 테이블 ([db/schema.py](../../bushexa/db/schema.py))

| 테이블 | 용도 | 비고 |
|---|---|---|
| `bus_timelog(idx, stop_id, route_id, route_nm, vehicle_number, stop_name)` | 버스 통과 기록 | `UNIQUE(idx, vehicle_number, stop_id)` + `INSERT OR IGNORE` |
| `bus_arrival_cache(stop_id PK, payload JSON, fetched_at)` | 도착정보 캐시 | arrival 워커 upsert(조회 실패 시 덮지 않음), 웹은 읽기만 |
| `stop_passage(passed_at, stop_id, route_id, route_name, vehicle_number, first_seen_at, first_stops_left)` | 울산 도착정보로 판정한 정류장 통과 기록. 진목회관·울산역 등 8곳, 노선 가리지 않음. `bus_timelog` 와 섞지 않는다 | arrival 워커 insert (`db/repo_passage`) |

- `create_schema` 는 **멱등**이다. 웹도 첫 read 연결 때 호출한다(워커 부팅 순서에 의존하지 않기 위해, [PM-009](../refactor/postmortems/PM-009-lite-500-schema-boot-order.md)).
- PostgreSQL 코드(psycopg2 지연 import)는 남아 있지만 **배포는 SQLite 단독**이다.

### 4.2 `data/` 파일

| 파일 | 소유 모듈 | 쓰기 방식 | git |
|---|---|---|---|
| `timetable/<노선>.json` `{"0"/"1"/"2": {출발지: ["HH:MM"]}}` (UNIST 6노선 + 수집 전용 5001·1224 + 울산역 경유 523·318·314·327·413·543 — `constants.VIA_STATION_ROUTES`, 시간표만 노선 단위 수집, #20·#43. 413·543 의 출발지 키는 `VIA_STATION_CLASSES` 의 운행편이고 그날 없는 편은 `[]`) | data/timetable, crawler/timetable_crawl | atomic | **추적** |
| `timetable_vacation/<노선>.json` (방학 표. 형식은 평상시와 같고 요일 키도 0/1/2. 평상시 폴더의 형제 폴더이며 방학 크롤은 여기에만 쓴다. 전 요일 0행인 노선은 파일을 만들지 않는다 — 327) | data/timetable(`vacation_timetable_dir`), crawler/timetable_crawl | atomic | 추적 |
| `timetable/special/<edition>/<노선>.json`, `special_timetables.json` | services/special_timetable | atomic | 미추적 |
| `vacation_periods.json` `[{"start","end"}]` (방학 기간 YYYY-MM-DD, 양끝 포함, 여러 개). 저장할 때는 형식 오류·역순·겹침을 거부하고, 읽을 때 파일이 없으면 방학 없음, 깨졌으면 경고 후 그 값을 버린다 | services/vacation_periods, `/admin/timetable` | **locked_update_json** | ignore(런타임) |
| `changelog.json` `[{"date","description"}]` (오래된 순) | services/changelog_editor | atomic | **추적** |
| `holidays.json`(관리자 지정) / `holiday_cache.json`(API 캐시) | holiday_editor / holiday_service | atomic | 미추적 |
| `via_overrides.json` | via_editor | atomic | 미추적 |
| `rail_timetable.json` `{"trains": {"pairs": {"<출발>-<도착>": {"dates": {"YYYY-MM-DD": {"trains", "suspect"}}}}}, "metro": {"schedules": {"<역>:<U/D>:<01/02/03>": {"times"}}}}` | services/rail_timetable (cache-refresh·`crawl-rail`) | **locked_update_json** | ignore(런타임) |
| `ktx_leg_profile.json` `{"period", "sources", "legs": {구간: {"by_day": {"0/1/2": {"all", "hours": {H: {n,min,p10,p50,p90,max}}}}}}}` (513·환승 버스 구간 소요, /ktx 입력. 진목회관 환승 상대의 `t*` 구간은 `stop_passage` 로만 잰다 — 기점 구간은 편 맞추기 `domain/trip_match` 의 시간표 출발 → 통과, 짝 구간은 같은 차량의 두 정류장 통과. 나머지는 `bus_timelog`·TSV 로만 재고 두 기록을 섞지 않는다. `min`·`max` 는 #21 부터 — 저장소 파일은 2026-09-30 생성분이라 아직 없고, 화면은 그 칸을 '–' 로 둔다) | services/leg_profile (CLI `build-leg-profile`, `/admin/rail` 후보→적용) | atomic | **추적** |
| `nopo_leg_profile.json` (같은 형식, 743·753·1224 → 좋은삼정병원앞 소요 실측, /busan 노포 연계 입력) | services/nopo_profile (cache-refresh 하루 1회, 기록 없으면 기존 파일 유지) | atomic | ignore |
| `stop_id_check.json` `{"checked_at", "route_count", "unchecked", "mismatches", "to_check", "last_failed_at"}` (정류장 ID 점검 결과, 관리자 대시보드 입력. api-usage §3.1) | services/stop_id_check (cache-refresh 주 1회, CLI `check-stop-ids`) | **locked_update_json** | ignore(런타임) |
| `ktx_leg_profile.candidate.json` / `.prev.json` (관리자 재계산 후보·이전 값), `rail_crawl_*`·`ktx_profile_*` 잡 메타·진행 | admin_rail, recrawl_job | atomic / locked | ignore |
| `ktx_settings.json` (연계표 환승 최소 시간 기본값 0~30분) | services/ktx_settings (`/admin/rail`) | atomic | 미추적 |
| `crawl_settings.json` (폴링 주기 3~600s) | services/crawl_settings | atomic | 미추적 |
| `route_map_ab.json` `{"YYYY-MM-DD": {event: count}}` (예전 A/B 카운터. 이관 뒤에는 읽지도 쓰지도 않는 백업) | services/route_map_ab (기동·관리자 요약 조회 때 1회 이관) | — | ignore |
| `notices.json` 기한형 공지(공지 이미지는 `notice_images/` 에 내용 해시 이름으로 저장, `/notice-image/<name>` 으로 서빙, 백업 번들에는 미포함) (표시 기간·시행일·대상 화면/노선). 없거나 깨지면 seed `bushexa/data/notices.seed.json` | services/notices, `/admin/notices` | **locked_update_json** | 미추적 |
| `audit_log.json`, `admin_lockout.json`, `timetable_crawl_job.json` | audit_log, admin, recrawl_job | **locked_update_json** | 미추적 |
| `govtrack_state.json`, `govtrack_status.json`, `arrival_status.json` | crawler/state, *_status | atomic | 미추적(런타임) |
| `molit_arrival_usage.json` | crawler/arrival_fallback (오늘 국토부 도착정보를 부른 횟수) | atomic | 미추적(런타임) |
| `logs.tsv` | crawler/daemon (FileHandler append) | append | **추적(주의)** |
| `manager_password.txt` (Argon2id 해시) | services/auth | atomic | **ignore — 절대 커밋 금지** |
| `route_map_ab.db*` (database_url 이 SQLite 파일이 아닐 때만 쓰는 A/B 카운터 DB) | services/route_map_ab | WAL | ignore |
| `bushexa.db*`, `timetable_backup/`, `debug/`(운영 DB 스냅샷) | db, timetable_editor, debug-running | — | ignore |

- **A/B 카운터는 SQLite 테이블**이다([services/route_map_ab.py](../../bushexa/services/route_map_ab.py)): `route_map_ab_counter(day, event, n, PK(day,event))` + 이관 표시 `route_map_ab_meta`. DB 는 `database_url` 의 SQLite 파일이고(인메모리·PostgreSQL 이면 `<data_dir>/route_map_ab.db`), 웹이 이 테이블에 쓴다. 기록은 `INSERT … ON CONFLICT DO UPDATE SET n = n + 1` 한 문장(WAL, `synchronous=NORMAL`, `busy_timeout=1000`)이라 /info 요청 경로에서 fsync·전체 파일 재작성이 없다. 전원 차단 시 마지막 몇 commit 은 사라질 수 있다(노출 카운터라 허용). 실패하면 로그만 남기고 삼킨다(`info._count`).
  - **쓰기 연결 캐시**: 워커 프로세스마다 쓰기 연결 하나를 `(pid, 경로)` 키로 프로세스 수명 동안 캐시한다(`route_map_ab._conns`). 요청마다 열고 닫으면 마지막 연결을 닫을 때 WAL 체크포인트가 돌아 약 261 ms 가 걸리고 유지 연결은 0.02 ms 라서 캐시를 택했다. 동기(sync) gunicorn 워커(프로세스당 요청 1건씩 처리)를 전제로 한 설계이며, 스레드 워커로 바꾸면 연결 공유(`check_same_thread=False`)를 다시 검토해야 한다. 캐시에는 카운트·요약 값이 아니라 파일 핸들만 있으므로 I-3(웹 상태를 프로세스 메모리에 두지 않음)의 취지(워커 간 공유되지 않는 상태)와 충돌하지 않는다는 해석이며, 근거 선례는 [5.1 캐시](#51-캐시)의 board_support read 연결 캐시([PM-010](../refactor/postmortems/PM-010-read-connection-cache-cold-start-and-test-leak.md))다. 테스트 격리는 `tests/conftest.py` 의 `close_connections` 픽스처가 맡는다.
  - **테이블 생성 시점**: 앱 기동(`create_app`)에서 `CREATE TABLE IF NOT EXISTS`, 그리고 기록 때 "no such table" 이면 테이블만 다시 만든다(안전망, 이관은 안 함). 보존 기간(400일)보다 오래된 행은 기동 때 지우고, 요약은 그 기간 안의 행만 읽는다. 운영 DB 는 재시작만으로 반영되며 마이그레이션 명령은 없다.
  - **JSON 이력 이관**: `ensure_counter_store` 가 `BEGIN IMMEDIATE` 안에서 `route_map_ab_meta` 의 `legacy_json_migrated` 표시를 확인하고, 없을 때만 `route_map_ab.json` 값을 `n = n + excluded.n` 으로 더한 뒤 표시를 남긴다(워커 동시 기동에도 한 번). 이후 JSON 은 백업으로만 남는다. JSON 이 깨져 이관이 실패하면 로그만 남기고 완료 표시 없이 테이블 값만 읽으므로 관리자 대시보드는 열리고, 파일을 고치면 다음 기동·조회 때 이관된다. 배포 전제: 재시작이 워커 전체를 교체한다(배포 중 옛 코드 워커가 JSON 에 쓴 값은 반영되지 않는다).
  - **같은 표를 쓰는 두 번째 테스트**: `/timetable` 보기 방식([services/timetable_ab.py](../../bushexa/services/timetable_ab.py))은 `tt_` 로 시작하는 이벤트를 같은 표에 쌓는다. `record`·`summary` 에 자기 이벤트 목록을 넘기고, 요약은 목록 밖의 행을 뺀다. `route_map_ab.EVENTS` 에 넣지 않는다 — 그 목록은 `/info/event` 가 브라우저에서 받는 이벤트의 근거다. 머무른 시간([services/ab_dwell.py](../../bushexa/services/ab_dwell.py))도 같은 표에 구간별 횟수(`dwell_*`, `tt_dwell_*`)로 쌓는다.
  - **알려진 한계**: 크롤러가 같은 DB 에 쓰는 동안 기록이 busy_timeout(1초)까지 기다릴 수 있고(꼬리 지연), 만료되면 그 1회 카운트는 유실되어 `route_map_ab 기록 실패` 로그만 남는다. 둘 다 받아들인 사항이다.
- 백업 화이트리스트([services/backup.py](../../bushexa/services/backup.py)): `holidays.json`, `special_timetables.json`, `via_overrides.json`, `crawl_settings.json`, `notices.json`, `ktx_settings.json`, `vacation_periods.json`, `timetable/special/**`. `notices.json` 은 복구 때 항목 단위까지 검증한다.
- `bushexa/web/static/data/changelog.json` 은 **시드(fallback)** 이며 2025-08 이후 갱신되지 않았다. 변경이력은 `data/changelog.json` 을 고친다.

## 5. 핵심 불변식 (Invariants)

| # | 불변식 | 위치 |
|---|---|---|
| I-1 | 파일 쓰기는 `fileio.atomic_write_*` 만 쓴다(tmp → fsync → `os.replace`, INFO 로그에 경로·크기만). | [fileio.py](../../bushexa/fileio.py) |
| I-2 | 여러 프로세스/워커가 read-modify-write 하는 파일은 `locked_update_json`(fcntl). atomic write 는 **lost update 를 막지 못한다**. | fileio.py `locked_update_json` |
| I-3 | 웹 프로세스 상태(잡, lockout 등)를 `current_app.config`·모듈 전역에 두지 않는다. gunicorn 워커가 2개 이상이다. | review #6, #9 |
| I-4 | 공개 라우트는 외부 API 호출 금지. `board_support.arrival_client`(DB 캐시)만 사용. 예외는 관리자 recrawl·특별시간표 미리보기뿐. | ADR-010 |
| I-5 | 날짜별 시간표는 **특별편 지정일 > 방학 기간의 방학 표 > 평상시 표** 순서로 고르고, 요일 키는 공휴일 > 요일로 정한다. `services/board_support.timetable_provider_for(운행일)` 로만 결정한다. 방학 표 파일이 없는 노선은 평상시 표를 쓴다. 파일은 있는데 그 요일·출발지가 없으면 평상시 시각으로 채우지 않고 '시간표 없음'으로 다룬다(두 표가 섞이지 않게). 평일·토·휴일 탭을 직접 고른 화면은 `regular_timetable_provider(오늘)` 을 써서 특별편 없이 방학 여부만 적용한다. 라우트에서 `get_timetable` 을 직접 부르지 않는다. | board_support.py, review #4·#5, #43 |
| I-6 | 시간대는 `time_utils.KST` 하나. `ZoneInfo("Asia/Seoul")` 리터럴·naive `datetime.now()` 금지. 시간 의존 코드는 `Clock` 주입. | ADR-008 |
| I-7 | 노선·정류장 ID와 문구는 `data/constants.py` 에만 둔다(`UNIST_VIA_STOP_ID`, `ROUTEID`, `EXTRA_TRACKED_ROUTES`·`VIA_STATION_ROUTES`·`TRACKED_ROUTES`(수집 전용 노선, UNIST 화면 제외), `RETIRED_STOP_IDS`(옛 ID 기록 읽기), `VIA_STOPS`, `SERACH_STOPS`, `STOP_IDS`, `clean_stop_name`). `STOP_IDS[...]` 직접 인덱싱 금지, `.get` 사용. | ADR-011, PM-001 H3 |
| I-8 | 데몬 루프는 예외로 죽지 않는다. 격리 단위는 cycle > route > request, 삼킨 예외는 반드시 로그. | ADR-013 |
| I-9 | "비어 있음"과 "오류"를 구분한다. API 오류를 빈 리스트로 돌려주거나, 실패 결과로 좋은 캐시/파일을 덮어쓰지 않는다. | review #1~#3, [PM-008](../refactor/postmortems/PM-008-holiday-silent-empty-and-overwrite.md) |
| I-10 | 설정 우선순위: env > `secret/` 파일. 새 설정은 env 로 추가하고 `.env.example` 에 문서화한다. | ADR-005, config.py |

### 5.1 캐시

- **read 연결 캐시** — `services/board_support.py` 의 `_READ_CONN_CACHE`(URL 키, `SELECT 1` 생존 확인, 첫 연결 시 `create_schema`). `/running` 도 같은 캐시 연결을 쓰며, 공유 연결이라 `BusLogRepo(conn, owns_conn=False)` 로 넘겨 close 하지 않는다. 테스트는 autouse 픽스처로 매번 `_reset_read_connections()`([PM-010](../refactor/postmortems/PM-010-read-connection-cache-cold-start-and-test-leak.md)).
- **A/B 카운터 쓰기 연결 캐시** — `services/route_map_ab._conns`((pid, 경로) 키, 파일 핸들만 보관, 이유는 §4 A/B 카운터 항목). 테스트는 conftest 의 `close_connections` 로 닫는다.
- **시간표 캐시** — `data/timetable.py`, (mtime_ns, size) 서명, 원자 교체 시 자동 무효화. 복사본(list)을 반환하므로 호출자가 변형해도 안전.
- **stop_cache** — 정류장 화면용 in-memory 10s TTL.
- **CompositeLocationClient 도착정보 캐시** — 8s, 단일 락(TAGO 동시 장애 시 울산 fallback 쇄도 방지).

### 5.2 크롤러 동시성

- `BUSHEXA_{GOVTRACK,ARRIVAL}_FETCH_WORKERS`(기본 1). 켜면 **fetch 만 병렬**, 상태·알림·DB 쓰기는 메인 스레드에서 고정 순서로 처리(SQLite `check_same_thread`, 노선별 격리 보존).
- 기본값 1은 **라이브 스모크 게이트 대기 중**이다. 4로 올려 상류 오류율이 1일 때보다 나빠지지 않으면 승격한다.
- 폴링 주기는 `data/crawl_settings.json` 을 **매 사이클 재읽기**한다(관리자 화면 `/admin/crawl-settings` 가 CLI 인자보다 우선).

## 6. 보안 설계

- 관리자 인증: Argon2id(argon2-cffi). legacy PBKDF2/평문은 검증만 호환하고 로그인 시 재해시. `MANAGER_PASSWORD` env override 존재.
- 요청 제한(2026-12, [docker/nginx.conf](../../docker/nginx.conf)): 주소당 초당 20회 + 묶음 100, 동시 요청 50. 넘친 요청은 429 로 거절하고 `logs/ratelimit.log`(10MB × 4, IP 포함)에 적는다. `BUSHEXA_RATE_LIMIT=log` 면 적기만 한다. 요청을 끝내지 않는 연결은 항상 10초 뒤 끊는다. 접속자 주소는 nginx 가 Cloudflare 의 `CF-Connecting-IP` 에서 읽어(사설·Cloudflare 대역에서 온 연결만) `X-Forwarded-For` 에 덮어쓰고, 앱이 그 값을 읽는다(`BUSHEXA_TRUST_PROXY`).
- 로그인 lockout: IP당 5회 실패 → 10s, `admin_lockout.json` 에 워커 간 공유.
- CSRF: `/admin/*` 비-GET 전체. 폼 `csrf_token` 또는 `X-CSRFToken` 헤더, `hmac.compare_digest`(bytes 비교). 실패 400. 위치 [web/app.py](../../bushexa/web/app.py).
- `next` 파라미터는 `_safe_next` 다층 검증([PM-007](../refactor/postmortems/PM-007-admin-login-open-redirect.md)).
- 로그 뷰어는 시크릿 마스킹(`Bearer` 포함, [PM-006](../refactor/postmortems/PM-006-bearer-token-masking-bypass.md)).
- API 인증키(`serviceKey=`) 가림: `bushexa/redact.py` 를 로그 포매터(`KSTFormatter`), 상태·진행 파일(`arrival_status`, `recrawl_job`), 로그 뷰어에 적용([PM-016](../refactor/postmortems/PM-016-api-key-in-log-files.md)).
- CSV 내보내기는 수식 인젝션 방어(repo sanitize).
- 자동 브라우저 교란(2026-12): 요청 User-Agent 에 자동 브라우저·AI 에이전트 표지가 있으면(`web/scrape_guard.ai_agent_marker`: `HeadlessChrome`, Claude 데스크톱 앱 내장 브라우저의 `Claude/<숫자>`, 이름을 밝히는 AI 수집기 `AI_UA_MARKERS` — Claude-User·ChatGPT-User·GPTBot·PerplexityBot 등. curl·검색 엔진은 아님) `/board`·`/partial/board`·`/lite` 가 `routes/board._maybe_decoy` 를 거쳐 `domain/board_decoy.decoy_snapshot` 의 표를 낸다 — 진짜 행 시각을 옮기고 일부 노선·방면을 바꾸고 가짜 출발을 더한 뒤 3행만 남기며, 진짜 시각(HH:MM)은 하나도 남기지 않는다. 표 아래에 "로드 중단, 5초 뒤 다시 시도"·"AI 스크래핑 금지" 안내(i18n `board.decoy.*`)가 붙는다. seed 는 `session_secret` 과 분(YYYYMMDDHHMM)의 HMAC 이라 같은 분의 새로고침·HTMX 폴링·워커가 같은 표를 본다(프로세스 메모리 상태 없음). 교란 로그(`bushexa.log`)에 걸린 표지가 남는다. UA 를 바꾸거나 사람의 브라우저를 그대로 쓰는 에이전트(브라우저 확장 등)는 잡지 못하고, Claude 데스크톱 앱의 브라우저로 사람이 열어도 교란된다. 끄기: `BUSHEXA_SCRAPE_DECOY=0`.
- 수집기 안내(2026-12, `web/routes/bot_policy.py`): `/robots.txt` 는 `ROBOTS_AI_AGENTS` 를 전체, 나머지 수집기를 `/admin/` 만 막는다. 모든 응답에 `X-Robots-Tag: noindex, noarchive`(`web/app.py`) — 검색 노출이 필요 없는 서비스라 검색 결과에서도 빠진다. 검색 엔진을 robots.txt 로 막지 않는 것은 이 헤더를 읽게 하기 위해서다.
- AI 도구용 숨김 안내(2026-12): `_base.html` 이 관리자 화면을 뺀 모든 페이지의 본문 앞(HTMX 갱신 영역 밖)에 `partial/ai_notice.html`(한·영·중·일 안내, 출발 시각 없음)을 `.ai-notice`(1px clip)·`aria-hidden` 블록으로 넣는다. 사람 화면·스크린리더·인쇄에는 없고 HTML·innerText 에만 있다. `/partial/*`·`/lite` 에는 없다. 끝 줄의 `/ai-notice?k=<발급 분-서명>`(`scrape_guard.notice_key`, 상태 없음)으로 오는 요청은 안내를 읽은 도구이므로 `bushexa.log` 에 "AI 안내 주소 접근"으로 남긴다.
- 접근 로그 파일(2026-12): gunicorn 접근 로그는 컨테이너 stdout(journald) 외에 `logs/access-YYYY-MM-DD.log`(KST 날짜)에도 쌓인다(`cli.cmd_serve` 의 `logger_class` → `logging_setup.attach_access_file`). 워커마다 덧붙이기로 열고 이름을 바꾸는 회전은 하지 않으며, `BUSHEXA_ACCESS_LOG_DAYS`(기본 14)일이 지난 파일을 지운다. IP 주소가 들어 있다. 컨테이너 healthcheck(루프백·`/lite`·curl UA 가 모두 맞는 요청)는 파일에서 뺀다. `serve --dev`(Werkzeug)에서는 쓰지 않는다.

## 7. 설정·CLI

환경변수 전체:

| 변수 | 기본 | 비고 |
|---|---|---|
| `BUSHEXA_API_KEY` | 필수(또는 `secret/key.txt`) | data.go.kr 인증키 |
| `DATABASE_URL` | 필수(또는 `secret/db.yaml`) | `sqlite:///./data/bushexa.db` |
| `BUSHEXA_SESSION_SECRET` | 미설정 시 휘발 키 + 경고 | 재시작마다 세션 초기화 |
| `BUSHEXA_SESSION_COOKIE_SECURE` | false | HTTPS 운영 시 true |
| `BUSHEXA_SCRAPE_DECOY` | 켬 | `0`/`false`/`no`/`off` 면 끈다. 켜져 있으면 자동 브라우저·AI 에이전트 UA 에 교란 게시판(§6) |
| `BUSHEXA_LOG_LEVEL` / `BUSHEXA_LOG_DIR` | INFO / logs | |
| `BUSHEXA_ACCESS_LOG_DAYS` | 14 | 접근 로그 파일(`logs/access-YYYY-MM-DD.log`, IP 포함) 보관 일수. 0 이면 파일로 쓰지 않는다. 정수가 아니면 기동 때 `ConfigError`(§6) |
| `BUSHEXA_API_TIMEOUT_SECONDS` | 15 | [PM-012](../refactor/postmortems/PM-012-ulsan-api-timeout-10s.md) |
| `BUSHEXA_WEB_WORKERS` | 2 | gunicorn |
| `BUSHEXA_RATE_LIMIT` | on | 앞단 nginx 의 요청 제한. `on` 거절, `log` 기록만(§6). 바꾼 뒤 `down` → `up -d` |
| `BUSHEXA_TRUST_PROXY` | 끔 | `X-Forwarded-For` 를 접속자 주소로 쓴다. `docker/supervisord.conf` 가 web 에만 켠다. `.env` 에 넣지 않는다 |
| `BUSHEXA_ARRIVAL_POLL_SECONDS` | 45 | **현재 무효** — CLI `--poll` 기본값 45.0 이 항상 이긴다. 주기 변경은 관리자 크롤 설정으로 |
| `BUSHEXA_{GOVTRACK,ARRIVAL}_FETCH_WORKERS` | 1 | §5.2 |
| `BUSHEXA_TSV_PATH` | `data/logs.tsv` | |
| `BUSHEXA_TIMETABLE_DIR` | `data/timetable` | 테스트·실험 시 격리용 |
| `MANAGER_PASSWORD` | 없음 | 관리자 비밀번호 override |

CLI: `serve`, `crawl-once --route RID [--dry-run]`, `crawl-loop`, `arrival-loop`, `cache-refresh-loop`, `init-db [--reset]`, `check-stop-ids`(정류장 ID 즉시 점검, 종료 코드 0 일치 / 1 불일치 / 2 조회 실패), `crawl-timetable [--vacation] [--only 번호 …]`(`--vacation` 은 방학 표를 `timetable_vacation/` 에만 쓴다. `--only` 는 지정 노선만 받아 다른 시간표 파일을 덮지 않음), `build-leg-profile [--tsv 파일 …] [--db URL] [--out 경로]`, `debug-running --route --date [--db 스냅샷] [-v]`(운행 재구성 진단, config 불필요 — 운영 DB 스냅샷은 `data/debug/` 에 두며 ignore 됨). 데몬은 SIGTERM/SIGINT 로 정상 종료하고 역할별 로그 파일(`bushexa.log`, `bushexa-crawl.log`, `bushexa-arrival.log`, `bushexa-cache.log`)을 쓴다.

## 8. ADR 현행성

| ADR | 결정 | 현재 코드와 일치? |
|---|---|---|
| 001 | Flask 3 + Jinja2 + HTMX + vanilla JS | 일치 |
| 002 | SQLite 기본 / PostgreSQL 전환 가능 | **부분 불일치** — 배포는 SQLite 단독, postgres extra 제거 |
| 003 | uv + pyproject + Python 3.12 | 일치 |
| 004 | HTMX 폴링 + SSE | 대체로 일치 — SSE 는 관리자(recrawl 진행, govtrack 상태)에만 |
| 005 | env > secret 파일 | **세부 불일치** — 비밀번호는 `data/manager_password.txt`(Argon2id) |
| 006 | web/worker/postgres 분리 컨테이너, 비루트, 포트 5000 | **불일치** — 단일 컨테이너 supervisord 5 program, root, 8000 |
| 007 | 단일 `bushexa/` 패키지 | 일치 |
| 008 | 3층 테스트 + 시뮬레이션 + Postgres testcontainers | 부분 — Postgres·integration 테스트 없음, 매트릭스의 일부 테스트명 오기 |
| 009 | 구현 후 보안 감리 게이트 | 프로세스 |
| 010 | 도착정보 캐시 워커, 화면은 캐시만 | 공개 라우트는 일치(관리자 예외 2건). **주기 불일치** — ADR 의 5~10초는 울산 일일 한도를 넘어 45초(PM-019) |
| 011 | 표시 정류장은 constants 가 권위 | 일치 |
| 012 | 모든 파일 쓰기는 fileio 경유 + 감사 로그 | 대체로 — 예외: recrawl 진행 jsonl(raw append), config 비밀번호 1회 이전, TSV |
| 013 | 루프 불사·격리·로그 | 일치 |
| 014 | 다국어 확장: UI 문자열은 코드 사전, 정류소 이름은 관리자 편집 1:1 사전 | **draft — 아직 미구현**. i18n 작업 전 반드시 읽을 것 |
| 015 | 앱 앞단 nginx 의 주소별 요청 제한 | 일치 |

## 9. 테스트 구조

- `tests/{api_clients,config,crawler,data,db,domain,services,web,security,simulation,unit}` + `tests/fixtures/{tago,ulsan,holiday}`(실응답 샘플).
- 주요 픽스처([tests/conftest.py](../../tests/conftest.py)): `FakeClock`/`fake_clock`(2026-06-01 08:30 KST 월요일), `tmp_sqlite_db`, `mock_tago_client`, `app_config_test`, opt-in `no_network`. autouse 는 read 연결 캐시 리셋.
- 실행: `uv run pytest -q` (단위만 `-m "not integration"`). 2026-09-29 기준 573 passed(C.UTF-8·en_US.UTF-8 모두).
  - `Failed to spawn: pytest` 가 나오면 `.venv` 가 다른 경로(`~/Project/...`)에서 만들어진 것이다. `uv sync --reinstall` 하거나 `uv run python -m pytest` 를 쓴다.
- CI: `.github/workflows/ci.yml` — `uv sync --frozen` + pytest(커버리지 측정만) + `docker build -f docker/Dockerfile` (Dockerfile 경로 회귀 감지).
- 규약은 [pitfalls.md §테스트](pitfalls.md#6-테스트) 참고.
