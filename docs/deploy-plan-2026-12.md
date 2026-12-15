# 배포 계획 — 2026-12 (성능 개선 PERF-01~06 + 공지 이미지 + /ktx 울산역 경유)

- 대상: `origin/master` `252f0bf` (PR #32 #34 #35 #36 #37 #38 #39 #40 반영)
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
| `/ktx` 울산역 경유 (#38) | 울산역 경유 버스 시간표, 구간 소요 분포 | 철도 수집 규칙이 바뀌므로 즉시 재수집 |
| 자동 브라우저 교란 (2026-12-15) | User-Agent 에 `HeadlessChrome` 이 있으면 `/board`·`/partial/board`·`/lite` 가 교란된 출발 3행과 "로드 중단, 5초 뒤 다시 시도"·"AI 스크래핑 금지" 안내를 낸다(architecture §6) | 기본 켬. 끄기 `BUSHEXA_SCRAPE_DECOY=0`(.env). 배포 전 컨테이너 로그의 HeadlessChrome 요청은 `pc down` 때 사라지므로 `deploy_update.sh` 가 먼저 `logs/headless-before-*.log` 로 저장한다 |

## 2. 배포 전 (개발 PC)

- [ ] `origin/master` 를 체크아웃해 `uv run python -m pytest -q` 통과 확인 (2026-12-15 기준 977 passed, 2 skipped)
- [ ] `scripts/smoke_compose.sh` 로 mock 없는 스모크 실행 (pitfalls 가 배포 게이트로 지정)
- [ ] 번들 생성: README.txt 의 `tar cf bushexa-deploy.tar ...`. `containers.conf`, `scripts/recrawl_rail.sh`, `scripts/deploy_update.sh`, `scripts/check_scrape_decoy.sh` 포함
- [ ] 시크릿 검사: `tar tf bushexa-deploy.tar | grep -E '\.env$|secret/|password|\.db'` 출력 없음
- [ ] 브라우저로 `/board`, `/unist`, `/info`, 공지 이미지, `?lang=en` 확인(이번 변경은 테스트로만 검증했고 브라우저 확인은 아직 하지 않았다)

## 3. 서버에서

```bash
cp -a . ../bushexa-backup-$(date +%Y%m%d)   # 롤백용. 이전 번들 tar.gz 도 보관
pc() { CONTAINERS_CONF_OVERRIDE=$PWD/containers.conf podman-compose -f docker/compose.yaml "$@"; }
# 새 번들의 bushexa/ 와 필요한 파일만 덮어쓴다. .env, secret/, data/, logs/ 는 건드리지 않는다
pc down
pc up -d --build          # restart 만으로는 새 코드가 반영되지 않는다
scripts/recrawl_rail.sh   # #38(/ktx) 때문에 즉시 재수집
```

위 순서(백업 → 코드 교체 → down/up → 재수집 → 교란 확인)는 `scripts/deploy_update.sh` 가 한 번에 한다. 새 번들을 배포 루트 밖에 풀고 `bash <번들>/scripts/deploy_update.sh <배포 루트>`.

- `CONTAINERS_CONF_OVERRIDE` 를 빠뜨리면 기동이 실패할 수 있다.
- `data/` 를 통째로 덮으면 서버가 재크롤·관리자 편집한 시간표와 변경이력이 되돌아간다. 새로 필요한 파일만 놓는다.

## 4. 배포 직후 확인

- [ ] `pc exec app supervisorctl -c /app/docker/supervisord.conf status` — web 과 워커가 모두 RUNNING
- [ ] `curl -sf http://localhost:8017/lite` 성공
- [ ] `scripts/check_scrape_decoy.sh` 종료 코드 0 — 일반 UA 는 진짜 표, HeadlessChrome UA 는 교란 표와 안내. HeadlessChrome 요청 수·경로도 출력한다
- [ ] `curl -I` 로 압축·캐시: 페이지는 `Content-Encoding: gzip`, `/static/...?v=` 는 `immutable`, 폰트는 해시 파일명, 정적 응답에 `Set-Cookie` 없음
- [ ] `/admin/notices` 에서 이미지 있는 테스트 공지를 올려 공개 화면에 나오는지 확인 후 삭제. `/notice-image/<이름>` 은 `immutable`, `Set-Cookie` 없음
- [ ] 숨겨진 탭에서 돌아왔을 때 `/unist`·`/board` 가 다시 갱신됨
- [ ] `/admin/rail` 의 철도 시간표 경고 확인. `pc logs` 에 `init-db`·UNIQUE 인덱스 오류 없음
- [ ] 성능: `perf-work/harness/` 로 배포 전후 비교(기준선 `perf-work/baseline/`)

## 5. 롤백

이전 번들로 `bushexa/` 를 되돌리고 `pc down && pc up -d --build`. `data/` 는 호환된다. 공지의 `image` 필드는 이전 코드가 무시하고, `notice_images/` 는 남지만 해가 없다.

## 6. 같이 처리할지 정할 보류 항목

- [ ] 관리자 비밀번호 교체(`/admin/password`) — 옛 해시가 git 이력에 남아 있음(PM-013)
- [ ] 수정(PM-016) 이전 로그의 API 키 정리 — 앱을 멈추고 치환 후 재시작(README.txt)

## 7. 결정이 필요한 것

- [ ] 공지 이미지를 백업 번들(`services/backup.py`)에 넣을지. 지금은 복구하면 이미지를 다시 올려야 한다.
- [ ] 6절의 보류 항목을 이번 배포에 묶을지.

## 실행 기록

(배포한 날짜, 실행자, 배포 전 버전, 확인 결과를 여기에 적는다.)
