---
status: living
last_verified: 2026-12-31 (feat/route-1413-jinmok)
audience: 이 저장소에서 코드를 고치는 모든 사람·AI 세션 — 작업 전에 해당 절을 읽을 것
---

# 자주 범하는 오류 (Pitfalls)

> 부검(`docs/refactor/postmortems/PM-*.md`), 코드리뷰(`code-review-2026-06-05.md`), recorder 감사, 운영 이력에서
> **실제로 한 번 이상 일어난 실수**만 모았다. 각 항목은 "규칙 — 왜 — 근거" 순서다.
> 새 부검을 쓰면 여기에도 규칙 한 줄을 추가한다(00-workflow §8).

## 0. 작업 전 30초 체크

- [ ] `git status` 로 다른 세션·사람의 미커밋 변경이 있는지 본다. 내 변경만 스테이징한다(§8).
- [ ] 고치려는 영역의 절(아래 1~9)을 읽는다.
- [ ] "없다/미구현이다"라고 결론 내리기 전에 잘리지 않은 검색을 한다(§7).
- [ ] 끝나면 `uv run python -m pytest -q` 전체 통과, UI 변경이면 브라우저로 확인한다.

## 1. 외부 API · 데이터 수집

| 규칙 | 왜 | 근거 |
|---|---|---|
| **"빈 결과"와 "오류"를 구분한다.** 오류를 `[]`·`None` 으로 돌려주지 말고 타입 예외(`TagoError`, `UlsanBisError`, `HolidayError`, `ParseError`)를 올린다 | 공휴일 API 인증 오류가 "공휴일 없음"이 되어 공휴일에 평일 시간표가 나갔다 | PM-008, ADR-013 |
| **HTTP 200 이어도 본문 resultCode 를 검사한다** | data.go.kr 게이트웨이는 키·한도 오류를 200 + XML 로 준다 | PM-008 |
| **실패 결과로 알려진 좋은 캐시·파일을 덮지 않는다.** 쓰기 전에 "전부 비었으면 저장 안 함" 가드 | 0행 재크롤이 시간표 JSON 을 비울 수 있었다 | PM-008 (review #2, #3) |
| 레코드를 새로 쓸 때 **부분 조회로 채우는 필드**(열차 `stops` 등)가 실패로 비면 기존 값을 옮겨 싣는다. 필드 단위로도 "덮지 않기"를 점검 | 후보역 조회 하나의 타임아웃으로 그날 정차역 41편이 null 로 덮였다 | PM-017 |
| 외부 응답의 **알려진 자리표시 값**(TAGO 열차 시각 `…999999`)은 그 행만 미정으로 두고 경고한다. 행 하나로 조회 전체를 실패시키지 않되, 다른 형식 오류는 그대로 올린다 | 시각 999999 열차 한 편 때문에 태화강→부전 3일치 조회가 통째로 실패했다 | PM-018 |
| 외부 호출은 반드시 `api_clients/_http.get_with_service_key` 로 한다. 키 인코딩·timeout 을 직접 처리하지 않는다 | 보일러플레이트 4벌 중 1벌만 `unquote` 가 빠져 이중 인코딩 발생 | PM-008 (C1) |
| XML 은 `resp.content`(bytes)로 파싱한다. `resp.text` 금지 | charset 헤더가 없으면 latin-1 로 디코드되어 한글이 깨진다 | PM-003 |
| TAGO `items.item` 은 1건이면 dict, 0건이면 `""` 다. `_items_as_list` 를 거친다 | 타입 가정이 깨지면 노선 전체가 실패한다 | api-usage §2.2 |
| timeout·폴링 주기·재시도는 상수가 아니라 설정값으로 둔다 | 고정 10초 timeout 이 울산 API 지연에 잘렸다 | PM-012 |
| **대체 경로도 실패를 빈 결과로 만들지 않는다.** 대체 조회가 하나도 성공하지 못하면 원래 오류를 올린다 | 위치조회 fallback 이 비예외 판을 써서 한도 초과가 '성공, 차량 0대'로 집계됐다(2027-01-01 코드 확인) | PM-019 |
| **"사이클 뒤 휴식" 방식의 호출량은 응답 속도에 달렸다.** 호출을 빠르게 만들거나 정류장·노선을 늘리면 하루 호출 수를 다시 계산해 한도와 대조한 뒤 배포한다 | 연결 재사용으로 도착정보 호출이 약 5만 → 21만 회가 되어 한도 10만을 넘었고, 10:41 부터 자정까지 도착정보가 비었다(2027-01-01) | PM-019 |
| 폴링 주기를 늘릴 때는 recall 을 측정한다(`tests/simulation/`) | 버스 정차 5~10초. 10s 폴링 recall ≈ 0.825, 15s 는 미측정 | PM-001, recorder 감사 2-4 |
| 공개 화면 라우트에서 외부 API 를 부르지 않는다. `board_support.arrival_client()`(DB 캐시)만 쓴다 | 방문자 수만큼 API 호출이 늘고 장애가 화면으로 번진다 | ADR-010 |
| 울산 `fetch_arrivals` 의 `[]` 는 "버스 없음"일 수도, "호출 실패"일 수도 있다. 저장하거나 '차가 사라졌다'를 판단하는 호출자는 `fetch_arrivals_strict` 를 쓴다 | poller 가 실패를 새 타임스탬프의 빈 결과로 저장해 장애가 "도착 버스 없음"으로 보였다. 통과 판정에서는 거짓 통과가 된다 | api-usage §2.3·§4 |
| **정류장 ID 는 노선 개편 때 바뀐다.** 노선을 고칠 때 TAGO 경유정류소로 추적 정류장 ID 전체를 다시 대조하고, 옛 기록은 `RETIRED_STOP_IDS` 로 읽는다 | 1115·5001 의 꽃바위, 513 의 삼남 ID 가 바뀌었다. 옛 ID 를 그대로 두면 기점·종점 통과가 기록되지 않는다(2026-12-31 TAGO 대조에서 발견) | [04](../busan-routes/04-route-1413-and-jinmok-transfer.md) §1.2 |
| 통과 기록의 **편 맞추기는 검증한 거리 조건 안에서만** 쓴다(첫 관측이 기점~진목회관의 75% 이상 앞). 조건을 넓히거나 다른 방식으로 바꾸려면 과거 통과 기록으로 다시 검증한다 | 75% 미만에서는 맞은 비율이 6~97%, 순서대로 짝짓기는 10분 넘게 틀린 비율이 5~45% 였다 |
| 도착정보의 **첫 관측 위치를 그대로 믿지 않는다.** 고른 편의 출발이 첫 관측보다 5분 넘게 늦으면 버린다 | 이미 달리던 차가 기점 순번 1 로 처음 보여 12분 뒤 편에 맞았고 6.8분짜리 소요 표본이 생겼다(2026-12-31 관측 재생) | 같은 문서 §3.0 |
| 정류장 이름은 `STOP_IDS.get(...)` 으로 읽는다. `STOP_IDS[...]` 금지 | 모르는 정류장 ID 에서 KeyError 로 사이클이 죽었다 | PM-001 H3, ADR-011 |
| 매뉴얼 예시 값(cityCode 25 등)을 복사하지 않는다. 울산은 `cityCode=26`, TAGO ID 는 `'USB'+울산ID` | 예시는 대전 기준 | api-usage §1.1 |

## 2. 동시성 · 멀티 프로세스

| 규칙 | 왜 | 근거 |
|---|---|---|
| 웹 상태를 `current_app.config`·모듈 전역에 두지 않는다. 요청 간 공유 상태는 DB 또는 잠금 파일 | gunicorn 워커 2개 이상. SSE 가 다른 워커에서 404, lockout 이 워커 수 × 5 | PM-015 |
| 여러 프로세스가 read-modify-write 하는 파일은 `fileio.locked_update_json` | `atomic_write` 는 파일 손상만 막고 lost update 는 못 막는다(audit 로그 유실) | PM-015 (review #7) |
| 파일 쓰기는 `fileio.atomic_write_*` 만 쓴다. `open(...,'w')`, `json.dump(f)`, `write_text` 금지 | 쓰기 도중 읽기·크래시로 파일이 깨진다. 감사 로그도 남지 않는다 | ADR-012 |
| 크롤러 병렬화는 **fetch 만** 스레드로. 상태·알림·DB 쓰기는 메인 스레드에서 고정 순서 | SQLite `check_same_thread`, 노선별 격리·폴백 순서 보존 | code-review E3/E4 |
| 병렬 fetch 기본값(1)을 올리기 전에 상류 오류율 기준선을 잰다 | TAGO "세션 부족(30/30)" 오류가 순차 호출에서도 관측됨 | api-usage §4 |
| 데몬 루프는 예외로 죽으면 안 된다. 격리는 cycle > route > request, 잡은 예외는 반드시 로그 | 한 차량·한 노선 오류가 전체 수집을 멈췄다 | PM-001, ADR-013 |

## 3. 부팅 · 배포 · 컨테이너

| 규칙 | 왜 | 근거 |
|---|---|---|
| 각 프로세스는 자기 저장소 전제조건(스키마 등)을 **멱등으로 직접** 세운다. 부팅 순서를 가정하지 않는다 | 새 DB 에서 `/lite` 500, healthcheck 실패 | PM-009 |
| mock 없는 스모크를 배포 게이트로 유지한다(`scripts/smoke_compose.sh`) | 데이터 접근을 전부 mock 한 라우트 테스트는 배선 결함을 못 본다 | PM-009 |
| 운영 반영은 코드만 바뀌어도 **`down` → `up -d --build`**. `restart app` 에 기대지 않는다 | 운영 podman-compose 에서 `restart app` 후에도 새 페이지(/ktx)가 반영되지 않았고 down/up 으로 해결됐다(2026-09-30) | README.txt, change-playbooks §6 |
| 운영 podman-compose 명령에는 `CONTAINERS_CONF_OVERRIDE=$PWD/containers.conf` 를 붙인다 | rootless podman 이 keyring 을 만들다 EDQUOT("Disk quota exceeded")로 기동이 막힌다 | `containers.conf` 머리 주석 |
| compose 의 Dockerfile 경로는 `docker/Dockerfile`. 바꾸면 CI docker-build 잡이 잡는다 | 경로 변경이 커밋 메시지에 없이 섞여 들어가 혼선 | PM-012 §4 |
| gunicorn 동작(접근 로그 파일, 워커)을 로컬에서 시험하려면 `uv sync --all-extras` 로 `prod` extra(gunicorn)를 깐다 | `uv sync` 만 한 worktree 에서 `bushexa serve` 가 조용히 Werkzeug 로 폴백해 접근 로그 파일이 안 생긴 것처럼 보였고, gunicorn 테스트는 skip 됐다(2026-12-15) | pyproject `prod`, Dockerfile `--all-extras` |
| gunicorn(sync 워커)을 포트에 직접 내놓지 않는다. 운영은 nginx 가 8000 을 받는다 | 요청을 끝내지 않는 연결 4개로 다른 사용자가 5초 넘게 응답을 받지 못했다(개발 기계 시험, 2026-12-31) | ADR-015 |
| `BUSHEXA_TRUST_PROXY` 는 앞단이 `X-Forwarded-For` 를 **덮어쓸 때만** 켠다. nginx 는 `CF-Connecting-IP` 로 접속자 주소를 정하므로, 앞단을 Cloudflare 가 아닌 것으로 바꾸면 `docker/nginx.conf` 의 `real_ip_header`·`set_real_ip_from` 부터 고친다. 8017 은 밖에 직접 열지 않는다 | 앞단 없이 켜면 주소를 속여 로그인 잠금을 피할 수 있다. 앞단의 주소를 접속자 주소로 세면 모든 사용자가 요청 한도 하나를 나눠 쓴다(4.4.0 운영에서 실제로 그랬다) | ADR-015 |
| 컨테이너는 root 로 돈다. `data/`·`logs/` 의 런타임 파일은 root 소유다 | 호스트에서 편집·삭제 시 권한 오류 | architecture §2 |
| 배포 번들은 README.txt "번들 생성" 절차대로 만들고 그 시크릿 검사 grep 출력이 비어야 한다 | 시크릿이 번들로 새어 나간다 | PM-013 |
| 번들은 병합된 origin/master 를 깨끗하게 체크아웃한 트리로 만들고, 추적 안 되는 `bushexa/web/static/media/`(로고)가 들었는지 본다 | 작업 폴더로 만든 4.2.0 에는 커밋 안 된 수정이 섞였고, 깨끗한 트리로 처음 만든 4.2.1 에는 로고가 빠져 `apply-bus-tar.sh` 의 rsync --delete 가 서버 로고를 지울 뻔했다(2026-12-15) | #45, README.txt |

## 4. 시간 · 날짜

| 규칙 | 왜 | 근거 |
|---|---|---|
| 시간대는 `time_utils.KST` 하나. `ZoneInfo("Asia/Seoul")` 리터럴·naive `datetime.now()`·`date.today()` 금지 | 컨테이너 TZ 에 따라 자정 경계가 어긋난다. 노선도 날짜 게이트(`ROUTE_CHANGES`)는 `get_now()` 사용 | ADR-008, PM-014 |
| 시간 의존 로직은 `Clock` 을 주입하고 테스트는 `FakeClock` | 실제 시계에 의존하면 테스트가 시각에 따라 깨진다 | ADR-008 |
| "없음"은 `None` 으로 표현한다. 시각 필드에 `0` sentinel 금지 | `until_ts=0` 이 `now >= 0` 으로 "만료"가 되어 lockout 이 영영 발동하지 않았다 | PM-005 |
| 시행일이 미래인 변경은 날짜 게이트 + 경계일 테스트 | 743 변경을 시행일 없이 즉시 반영했다 | PM-014 |

## 5. 시크릿 · 보안

| 규칙 | 왜 | 근거 |
|---|---|---|
| `.env`, `secret/`, `data/manager_password.txt`, `data/bushexa.db*` 는 절대 커밋하지 않는다. `git add -A`·`git add .` 금지 | 비밀번호 해시가 3개월 넘게 추적·push 됐다 | PM-013 |
| 시크릿 파일 경로를 바꾸면 같은 커밋에서 `git check-ignore -v <새경로>` 로 확인한다 | `secret/` → `data/` 이사로 ignore 보호가 사라졌다 | PM-013 |
| 노출된 시크릿은 추적 해제가 아니라 **교체**가 1순위다 | 추적 해제는 이력을 지우지 않는다 | PM-013 |
| 시크릿 가림은 **기록 시점**에, 규칙은 `bushexa/redact.py` 한 곳에. `str(exc)` 를 로그·상태 파일·SSE 로 내보내는 모든 곳이 기록 지점이다 | `serviceKey=` 가 로그 파일에 수백 줄 기록됐고 뷰어 패턴도 몰랐다 | PM-016, PM-006 |
| 마스킹 패턴에 새 키워드를 넣을 때 실제 형태(`Authorization: Bearer x`, `?serviceKey=x`)로 테스트한다 | `\S+` 가 `Bearer` 에서 멈춰 토큰이 노출됐다 | PM-006 |
| 보안 가드는 단일 조건으로 쓰지 않는다(다층 검증) | `//` 만 막아서 `/\evil.com` 우회 | PM-007 |
| 관리자 폼은 CSRF 토큰 필수, 비교는 `hmac.compare_digest`(bytes) | 비-ASCII str 비교는 TypeError → 500 | PM-011 §2 |
| CSV 내보내기는 수식 인젝션 방어(`=`,`+`,`-`,`@` 접두)를 유지한다 | `tests/security/` 가 봉인 | ADR-009 |

## 6. 테스트

| 규칙 | 왜 | 근거 |
|---|---|---|
| 테스트마다 자연어 의도 1~2줄 docstring(무엇을·어떤 입력에서·어떤 결함을 막는가) | 의도 없는 테스트는 감리 FAIL(E-8) | ADR-008 |
| 모듈 전역 캐시·싱글턴을 추가하면 **같은 커밋에** 테스트 리셋 훅(autouse 픽스처)을 추가한다 | 연결 캐시가 `sqlite:///:memory:` 를 공유해 간헐 실패 | PM-010 |
| "5회 연속 통과"는 순서 독립의 증거가 아니다 | 같은 순서로 5번 돌았을 뿐 | PM-010 |
| 단위 테스트는 네트워크를 쓰지 않는다(`responses`, `no_network` 픽스처, 가짜 클라이언트) | 외부 API 는 느리고 불안정하며 키가 필요하다 | ADR-008, api-usage §5 |
| 오류 경로 테스트는 **실응답 형식** 픽스처로 쓴다. 키는 지우고 저장 | 울산 도착정보 픽스처가 임의 스키마라 검사 로직이 사실상 미검증 | api-usage §5 |
| pytest 는 저장소 루트에서 `uv run python -m pytest` 로 돌린다 | `.venv` 가 `~/Project`(대문자)에서 만들어져 `uv run pytest` 가 "Failed to spawn" 을 낸다. 고치려면 `uv sync --reinstall` | PM-002 변형 |
| dev 도구는 `[dependency-groups]`(PEP 735)에 둔다 | optional-dependencies 에 두면 `uv run pytest` 가 못 찾는다 | PM-002 |
| `bushexa*` 로거는 `propagate=False` 다. `caplog` 대신 로거에 핸들러를 직접 붙이거나 `capsys` | caplog 가 아무것도 못 받는다 | PM-002 |
| 금지 리터럴 lint 는 테스트·문서를 스캔하지 않게 하고, 비교 리터럴은 조각으로 만든다(`"/app/"+"logs"`) | "X 를 제거했다"는 설명문이 오탐 | PM-004 |
| 시각 산출물(노선도, 레이아웃)은 테스트 통과 후에도 브라우저로 본다 | 노선도 박스가 엉뚱한 레인을 덮는 것을 테스트가 못 잡았다 | PM-014 |
| 번역된 이름 문자열(예: 공휴일 이름 "Constitution Day"/"제헌절")로 필터링하지 않는다. 날짜·코드로 판단한다 | locale(en_US vs C.UTF-8)에 따라 로컬 통과·CI 실패가 갈렸다 | `f80e55e` |
| 로케일·TZ 에 민감한 테스트는 `LANG=C.UTF-8` 과 `en_US.UTF-8` 둘 다에서 돌려 본다 | CI 러너와 로컬 환경이 다르다 | `f80e55e` |
| 테스트가 `data/` 실파일을 건드리지 않게 `tmp_path`·`BUSHEXA_TIMETABLE_DIR` 로 격리한다 | 실데이터 오염 | architecture §7 |

## 7. 조사 · 리뷰 · 감리 프로세스

| 규칙 | 왜 | 근거 |
|---|---|---|
| **부재 주장 규칙:** "X 가 없다/미구현"은 잘리지 않은 검색(`grep -rl`, `-c`, `--include=*.py`) + 관련 테스트 확인 후에만 말한다. `head`/`tail` 로 자른 출력은 부재 증거가 아니다 | 잘린 grep 으로 "CSRF 미구현" 오판 | PM-011 |
| `docs/refactor/` 설계 문서와 코드가 다르면 **코드가 사실**이다. ADR 현행성은 `docs/guide/architecture.md` §8 표를 본다 | ADR-002·005·006 이 현재 배포와 다르다 | architecture §8 |
| ADR-008 회귀 매트릭스의 일부 테스트명은 실제와 다르다. 테스트명을 인용할 때는 `grep "def test_…"` 로 확인한다 | `test_restart_no_falsepositive.py` 등은 존재하지 않는다 | 감사 결과 |
| 성능 수정은 전후 측정(`Server-Timing` 헤더)을 남긴다 | 18.7초 원인이 "추정"으로만 남았다 | PM-010 |
| 서브에이전트·자동 리뷰의 결론은 코드로 재확인한 뒤 문서에 옮긴다 | 감리 오판이 문서에 기록된 적이 있다 | PM-011 |

## 8. Git · 협업

| 규칙 | 왜 | 근거 |
|---|---|---|
| 커밋 전에 `git status` / `git diff --stat` 를 보고 **내가 바꾼 파일만** 경로로 지정해 스테이징한다 | 여러 세션이 동시에 작업한다. 무관한 테스트 파일과 `data/logs.tsv` 가 노선도 커밋에 섞여 들어갔다(`177f444`) | PM-014 §7 |
| `data/logs.tsv` 는 추적되지만 런타임에 계속 바뀐다. 그 변경은 커밋하지 않는다 | 운영 로그가 커밋 노이즈가 된다 | architecture §4.2 |
| `data/*.json` 런타임 상태 파일(`*_status.json`, `govtrack_state.json`, `holiday_cache.json` 등)은 미추적이지만 ignore 도 아니다. 스테이징하지 않는다 | `git add -A` 한 번에 런타임 상태가 저장소로 들어간다 | architecture §4.2 |
| 한 커밋 한 목적. 부수 변경(경로·기본값 변경)은 커밋 메시지에 적는다 | compose Dockerfile 경로 변경이 메시지 없이 섞였다 | PM-012 §4 |
| 커밋 메시지는 한국어로 "무엇을·왜"를 적는다(기존 관례). 콘텐츠 변경은 출처(공지)와 시행일을 적는다 | 틀린 정보가 3번 정정됐다 | PM-014 |

## 9. 콘텐츠 · UI

| 규칙 | 왜 | 근거 |
|---|---|---|
| 노선 변경은 **공식 공지 원문**으로 정차 지점과 시행일을 확인한 뒤 편집한다 | 743 을 틀린 정류장으로 게시했다 | PM-014 |
| 노선 사실은 여러 곳에 복제되어 있다. `change-playbooks.md` §1 체크리스트로 전부 고친다 | 한 곳만 고치면 화면마다 말이 다르다 | PM-014 |
| 노선 색은 `style.css`, `timetable.css`(`.bus-N` 표식 + 진하게 한 글자색 `--route-ink`), `route_diagram.COLORS` 3곳 동기화 | 화면마다 색이 달라진다 | ui-design §3.1 |
| 노선도 지도는 격자·45° 개략도다(PR #6). 옛 가로 레인·공유 박스 방식으로 되돌리지 않는다. 좌표를 바꾸면 `test_rough_geography` 와 브라우저 렌더(시행 전 경로 포함)를 함께 본다. `ROUTE_MAP_STOP_LINK` 값은 `SERACH_STOPS` 안 | 레인 SVG 는 라벨 겹침·박스가 사이 레인을 삼키는 문제로 3번 정정됐다. 좌표 배치는 테스트가 통과해도 라벨·pill 이 선을 덮을 수 있다 | PM-014, ui-design §6 |
| HTMX `outerHTML` swap 을 쓰면 폴링 요소를 교체 대상 밖에 두거나 응답 조각이 hx 속성을 다시 포함해야 한다 | `/unist` 자동 갱신이 첫 교체 후 멈췄다(PERF-06 에서 해결) | ui-design §2.1, §7 |
| 화면 문자열에 새 글자가 들어가면 `scripts/font_subset.py chars → build → check` 를 다시 돌린다 | chars 를 다시 돌리지 않으면 가드 테스트 `test_chars_file_covers_repo_strings` 가 실패한다(build·check 를 건너뛰면 Bushexa UI 서브셋에 없는 글자가 시스템 폰트로 보인다) | ui-design §3.2 |
| 새 공개 문구는 `t()` 로, ko·en 둘 다 넣는다 | 누락 키는 키 문자열이 그대로 화면에 나온다 | ui-design §5 |
| 변경이력은 `data/changelog.json`(라이브)을 고친다. `static/data/changelog.json` 은 시드 | 시드는 2025-08 이후 갱신되지 않는다 | architecture §4.2 |
| 정적 URL 은 템플릿에서 `url_for('static', ...)` 로만 만든다 | 하드코딩하거나 CSS 상대 경로로 부르면 `v` 가 없어 매 방문 재검증된다(해시 파일명 폰트만 예외) | architecture §3 |
| 정적 요청 경로에서 `session` 을 읽지 않는다 | 읽기만 해도 `Vary: Cookie`, 쓰면 `Set-Cookie` 가 붙는다 | PERF-03 |
| 정적 버전(mtime)을 메모리에 캐시하지 않는다 | 규칙 4, 운영은 bind-mount 라 파일이 재시작 없이 바뀐다 | PERF-03 |
| 외부 CDN 을 추가하지 않는다. 벤더링한다 | 오프라인·저사양 환경, `/lite` 원칙 | ui-design §1 |
