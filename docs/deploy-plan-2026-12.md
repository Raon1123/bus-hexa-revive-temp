# 배포 계획 — 2026-12 (성능 개선 PERF-01~06 + 공지 이미지 + /ktx 울산역 경유)

- 대상: 번들 `bushexa-deploy.4.3.0.tar.gz` — 번들 `VERSION` 의 커밋(PR #32 #34 #35 #36 #37 #38 #39 #40 #42 #44 #46 #47 과 AI 에이전트 판별·접근 로그 PR 반영). 처음 계획한 커밋은 `252f0bf`.
- 기준: 12월 3일 `f805f8a` 이후의 변경. **운영에 지금 올라가 있는 버전은 서버에서 확인한다**(개발 기계에서는 알 수 없다).
- 절차의 정본은 [README.txt](../README.txt)와 [change-playbooks §6](guide/change-playbooks.md). 이 문서는 이번 배포에 특화된 점검 항목만 적는다.
- 상태: 계획. 실행 결과는 맨 아래 "실행 기록"에 적는다.

## 1. 이번에 나가는 변경

| 항목 | 내용 | 배포 때 볼 점 |
|---|---|---|
| PERF-01 (#34) | `/info` A/B 카운터를 SQLite UPSERT 로 | 크롤러 쓰기와 겹칠 때의 드문 카운트 유실은 받아들이기로 결정 |
| PERF-02·03 (#32) | gzip 압축, 정적 파일 버전 URL(`?v=`)과 1년 캐시, 정적 응답 세션 쿠키 제거 | `flask-compress` 가 `brotli`·`backports-zstd` 를 끌고 온다. `uv.lock` 이 바뀌므로 서버 빌드 때 패키지를 내려받을 수 있어야 한다 |
| PERF-04 (#35) | 웹폰트 2.34 MB → 564 KB, 글꼴 이름 "Bushexa UI", 파일명에 해시 | 옛 폰트 파일은 번들에서 빠진다. 새 글자를 넣으면 `scripts/font_subset.py chars` 를 다시 돌린다(#39) |
| PERF-05 (#36) | `/running` 날짜 조건을 인덱스 범위식으로, 읽기 연결 재사용 | SQLite 전용. 운영은 SQLite 단독이라 문제없음 |
| PERF-06 (#37) | 숨겨진 탭에서 HTMX 폴링 중지, `/unist` 갱신 멈춤 수정 | CLAUDE.md "알려진 미해결 문제"의 `/unist` 줄은 해결됨 |
| 공지 이미지 (#40) | `/admin/notices` 에서 이미지 업로드, 공개 화면 표시 | 이미지는 `data/notice_images/` 에 저장되므로 `data/` 가 영속 bind-mount 여야 한다. 백업 번들에는 들어가지 않는다 |
| `/ktx` 울산역 경유 (#38·#44) | 울산역 경유 버스 시간표, 구간 소요 분포(요일구분 표본 20건 미만 구간은 중앙값·표본 수만) | 철도 수집 규칙이 바뀌므로 즉시 재수집 |
| 자동 브라우저 교란 (2026-12-15) | User-Agent 에 `HeadlessChrome`, Claude 데스크톱 앱 내장 브라우저(`Claude/<숫자>`), 이름을 밝히는 AI 수집기(Claude-User·GPTBot 등)가 있으면 `/board`·`/partial/board`·`/lite` 가 교란된 출발 3행과 "로드 중단, 5초 뒤 다시 시도"·"AI 스크래핑 금지" 안내를 낸다(architecture §6) | 기본 켬. 끄기 `BUSHEXA_SCRAPE_DECOY=0`(.env). 운영자가 Claude 데스크톱 앱의 브라우저로 열어도 교란 화면이다. 배포 전 컨테이너 로그는 `pc down` 때 사라지므로 적용 전에 `logs/container-before-*.log` 로 저장한다(§3) |
| robots.txt·noindex·숨김 AI 안내 (2026-12-15) | `/robots.txt` 가 AI 수집기를 막고, 모든 응답에 `X-Robots-Tag: noindex, noarchive`. 관리자 화면 밖 모든 페이지에 사람에게 보이지 않는 한·영·중·일 안내와 `/ai-notice?k=…` 주소 | **사이트가 검색 결과에서 빠진다**(검색 노출 불필요로 결정). `/ai-notice` 접근은 `bushexa.log` 의 "AI 안내 주소 접근" |
| 접근 로그 파일 (2026-12-15) | gunicorn 접근 로그를 `logs/access-YYYY-MM-DD.log` 에도 쓴다(healthcheck 제외, 기본 14일 보관) | IP 주소가 남는다. 보관 일수 `BUSHEXA_ACCESS_LOG_DAYS`(.env, 0 이면 안 씀) |

## 2. 배포 전 (개발 PC)

- [ ] `origin/master` 를 체크아웃해 `uv run python -m pytest -q` 통과 확인 (2026-12-15 기준 1049 passed, 1 skipped — `uv sync --all-extras` 로 gunicorn 을 깐 상태)
- [ ] `scripts/smoke_compose.sh` 로 mock 없는 스모크 실행 (pitfalls 가 배포 게이트로 지정)
- [ ] 번들 생성: README.txt "번들 생성"대로 깨끗한 origin/master worktree 에서 `VERSION=4.3.0 ./build-bus-tar.sh <worktree>`(4.2.1·4.2.2 는 2026-12-15 에 만들었다). `apply-bus-tar.sh`, `scripts/recrawl_rail.sh`, `scripts/check_scrape_decoy.sh`, `bushexa/web/static/media/hexaLogo.ico`(#45) 포함 확인 (2026-12-15)
- [ ] 시크릿 검사: README.txt 의 grep 출력 없음
- [ ] 브라우저로 `/board`, `/unist`, `/info`, 공지 이미지, `?lang=en` 확인(이번 변경은 테스트로만 검증했고 브라우저 확인은 아직 하지 않았다)

## 3. 서버에서

```bash
cd <배포 루트>
pc() { CONTAINERS_CONF_OVERRIDE=$PWD/containers.conf podman-compose -f docker/compose.yaml "$@"; }
mkdir -p /tmp/bx && tar xzf bushexa-deploy.4.3.0.tar.gz -C /tmp/bx   # 이전 번들 tar.gz 도 보관
pc logs app > logs/container-before-$(date +%Y%m%d-%H%M).log 2>&1   # down 때 사라진다(4.3.0 이전에서 올릴 때)
DRY_RUN=1 /tmp/bx/bushexa-deploy/apply-bus-tar.sh "$PWD"   # 미리보기: 바뀌는 빌드 파일·data 파일
/tmp/bx/bushexa-deploy/apply-bus-tar.sh "$PWD"             # 백업 → 교체 → down/up --build → crawl-rail → 확인
scripts/check_scrape_decoy.sh                              # 교란·robots·숨김 안내 확인, AI 요청 집계
```

`apply-bus-tar.sh` 가 하는 일과 되돌리기는 README.txt "갱신할 때". `data/`(DB 포함)까지 따로 보관하려면 적용 전에 `cp -a . ../bushexa-backup-$(date +%Y%m%d)`.

- `CONTAINERS_CONF_OVERRIDE` 를 빠뜨리면 기동이 실패할 수 있다.
- `data/` 를 통째로 덮으면 서버가 재크롤·관리자 편집한 시간표와 변경이력이 되돌아간다. 새로 필요한 파일만 놓는다.

## 4. 배포 직후 확인

- [ ] `pc exec app supervisorctl -c /app/docker/supervisord.conf status` — web 과 워커가 모두 RUNNING
- [ ] `curl -sf http://localhost:8017/lite` 성공
- [ ] `scripts/check_scrape_decoy.sh` 종료 코드 0 — 일반 UA 는 진짜 표, HeadlessChrome·Claude 데스크톱·Claude-User UA 는 교란 표와 안내, robots.txt·X-Robots-Tag·숨김 안내 있음. AI 요청 수(표지별)·경로도 출력한다
- [ ] `logs/access-$(date +%F).log` 가 생기고 healthcheck(`curl/… /lite`) 줄은 없다
- [ ] `curl -I` 로 압축·캐시: 페이지는 `Content-Encoding: gzip`, `/static/...?v=` 는 `immutable`, 폰트는 해시 파일명, 정적 응답에 `Set-Cookie` 없음
- [ ] `/admin/notices` 에서 이미지 있는 테스트 공지를 올려 공개 화면에 나오는지 확인 후 삭제. `/notice-image/<이름>` 은 `immutable`, `Set-Cookie` 없음
- [ ] 숨겨진 탭에서 돌아왔을 때 `/unist`·`/board` 가 다시 갱신됨
- [ ] `/admin/rail` 의 철도 시간표 경고 확인. `pc logs` 에 `init-db`·UNIQUE 인덱스 오류 없음
- [ ] 성능: `perf-work/harness/` 로 배포 전후 비교(기준선 `perf-work/baseline/`)

## 5. 롤백

`apply-bus-tar.sh` 가 끝에 출력한 명령: `tar xzf backups/predeploy-<시각>-v<옛 버전>.tar.gz -C <배포 루트>` 후 `pc down && pc up -d --build`. `data/` 는 호환된다. 공지의 `image` 필드는 이전 코드가 무시하고, `notice_images/` 는 남지만 해가 없다.

## 6. 같이 처리할지 정할 보류 항목

- [ ] 관리자 비밀번호 교체(`/admin/password`) — 옛 해시가 git 이력에 남아 있음(PM-013)
- [ ] 수정(PM-016) 이전 로그의 API 키 정리 — 앱을 멈추고 치환 후 재시작(README.txt)

## 7. 결정이 필요한 것

- [ ] 공지 이미지를 백업 번들(`services/backup.py`)에 넣을지. 지금은 복구하면 이미지를 다시 올려야 한다.
- [ ] 6절의 보류 항목을 이번 배포에 묶을지.

## 실행 기록

(배포한 날짜, 실행자, 배포 전 버전, 확인 결과를 여기에 적는다.)
