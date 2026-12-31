# 배포 계획 — 4.4.0 (1413 신설, 진목회관 환승 일반화, 방학 시간표, 정류장 ID 점검, 요청 제한)

- 대상: PR #49, #50, #51 과 요청 제한을 기본으로 켜는 PR 을 병합한 origin/master 로 만든 `bushexa-deploy.4.4.0.tar.gz`(번들 `VERSION` 의 커밋).
- 절차의 정본은 [README.txt](../README.txt) "갱신할 때"와 [change-playbooks §6](guide/change-playbooks.md). 여기에는 이번 배포에만 필요한 것을 적는다.
- 상태: 계획. 실행 결과는 맨 아래에 적는다.

## 1. 배포 전

- [ ] data.go.kr 에서 일일 호출 한도 확인. 울산 도착정보는 하루 약 5만 회에서 최대 약 21만 회(기존 18곳 약 18만 + 추가 14곳 최대 33,600), TAGO 버스 위치는 하루 최대 76,800회가 된다. 모자라면 배포 직후 `/admin/crawl-settings` 에서 도착정보 휴식을 늘린다(23초면 기존 18곳이 약 6만 5천 회).
- [ ] API 키를 재발급했다면 서버 `.env`(또는 `secret/key.txt`)를 새 키로 바꾼다.
- [ ] **이미지를 미리 빌드한다.** 이번 이미지는 nginx 를 새로 내려받는다. `apply-bus-tar.sh` 는 컨테이너를 내린 뒤 빌드하므로, 먼저 되는지 확인해야 사이트가 내려간 채로 남지 않는다:
  `podman build -f /tmp/bx/bushexa-deploy/docker/Dockerfile -t bushexa:precheck /tmp/bx/bushexa-deploy`
- [ ] `DRY_RUN=1` 출력에서 "data 서버 것 보존"에 시간표와 `changelog.json` 이 나오는지 본다. **서버에 이미 있는 파일은 번들로 바뀌지 않으므로** 아래 2절의 재수집이 필요하다.

## 2. 적용 직후

```bash
pc exec app python -m bushexa crawl-timetable     # 413·543 을 운행편별로 나눈 새 시간표. 안 하면 다음 새벽까지 옛 표가 보인다
pc exec app python -m bushexa check-stop-ids      # 종료 코드 0
```

- [ ] `/admin/notices` 에서 "기본 공지 가져오기"(1413 안내). `/admin/changelog` 에 1413 항목 추가(서버의 변경 이력은 덮이지 않는다).
- [ ] `/busno?bus=1413` 시간표, `/info` 노선도의 1413, `/ktx` 의 버스 번호와 "통과 기록을 모으는 중" 안내.
- [ ] `pc exec app supervisorctl -c /app/docker/supervisord.conf status` 에 `nginx` 를 포함해 5개가 모두 RUNNING.
- [ ] 배포 뒤 생긴 접근 로그에 접속자 주소가 여러 개인지 본다: `tail -n 300 "$(ls -t logs/access-*.log | head -1)" | awk '{print $2}' | sort | uniq -c | sort -rn | head -5`. 4.4.2 까지는 Cloudflare 때문에 주소가 하나뿐이라 모든 사용자가 한도 하나를 나눠 썼다. 4.4.3 부터 실제 접속자 주소로 센다. 4.4.3 에서도 하나뿐이면 `.env` 에 `BUSHEXA_RATE_LIMIT=log` 를 넣고 `pc down && pc up -d` 한다.
- [ ] 8017 포트가 밖에서 직접 열리지 않는지 확인한다(ADR-015 결과).
- [ ] 관리자 대시보드의 수집 상태와 정류장 ID 점검 표.
- [ ] 한 시간 뒤 통과 기록이 쌓이는지 확인:
  `pc exec app python -c "import sqlite3; print(sqlite3.connect('/app/data/bushexa.db').execute('select count(*), max(passed_at) from stop_passage').fetchone())"`

## 3. 그 뒤

- [ ] 하루 뒤와 며칠 뒤 `logs/ratelimit.log` 를 본다. 정상 사용자가 거절되면 `BUSHEXA_RATE_LIMIT=log` 로 바꾸고 `docker/nginx.conf` 의 한도를 조정한다.
- [ ] 방학 운행 기간을 공지로 확인해 `/admin/timetable` 에 넣는다. 넣기 전에는 평상시 시간표가 나온다. 1413 은 방학 표에 꽃바위 출발이 없다.
- [ ] 1~2주 뒤 `/admin/rail` 에서 "운행 기록으로 후보 계산" → 비교 → 적용. 그 전에는 환승 계산에 5001 과 327(울산역 → UNIST)만 들어간다.

## 4. 롤백

`apply-bus-tar.sh` 가 출력한 백업을 풀고 `pc down && pc up -d --build`. 이전 코드는 `stop_passage`, `timetable_vacation/`, `vacation_periods.json`, `stop_id_check.json` 을 읽지 않으므로 남겨 두어도 된다. `crawl-timetable` 로 바뀐 413·543 시간표의 새 출발지 이름은 이전 코드의 `/ktx` 하단 표에 다르게 보일 수 있다.

## 실행 기록

(배포한 날짜, 실행자, 배포 전 버전, 확인 결과를 여기에 적는다.)
