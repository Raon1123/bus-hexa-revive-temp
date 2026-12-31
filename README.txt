bushexa 소스 배포 번들 (빌드는 서버에서)
========================================
모델: 단일 컨테이너(app) + supervisord(nginx + web + 3워커) + SQLite 단일 백엔드(postgres 불필요).

번들 생성 (개발 PC):
  기본은 저장소 상위 폴더의 build-bus-tar.sh(저장소 밖, 추적 안 됨)다. 병합된 origin/master 를 깨끗하게
  체크아웃한 트리로 만든다. 작업 중인 폴더로 만들면 커밋 안 된 수정과 다른 브랜치 코드가 섞인다.
    git -C <저장소> fetch origin && git -C <저장소> worktree add --detach <임시 폴더> origin/master
    VERSION=<버전> ./build-bus-tar.sh <임시 폴더>     # → bushexa-deploy.<버전>.tar.gz
    git -C <저장소> worktree remove <임시 폴더>
  - 번들에는 갱신 적용 스크립트 apply-bus-tar.sh, 번들용 README.txt, VERSION(버전·커밋),
    scripts/recrawl_rail.sh·check_scrape_decoy.sh, 콘텐츠 data/(DB·로그·비밀번호 해시·런타임 상태 제외)가 든다.
  - bushexa/web/static/media/(로고·파비콘 hexaLogo.ico)는 .gitignore 대상이라 깨끗한 트리에 없다.
    build-bus-tar.sh 가 작업 폴더에서 채운다(#45). 빠진 번들을 적용하면 서버의 로고가 지워진다.

  build-bus-tar.sh 가 없는 기계에서는 저장소 루트(깨끗한 origin/master)에서 손으로 묶는다(갱신은 아래 "수동"):
    tar cf bushexa-deploy.tar --transform 's,^,bushexa-deploy/,' \
      bushexa docker containers.conf pyproject.toml uv.lock .python-version \
      .dockerignore .env.example README.md README.txt scripts/recrawl_rail.sh \
      scripts/check_scrape_decoy.sh
    # 먼저 bushexa/web/static/media/hexaLogo.ico 가 있는지 확인한다(#45).
    # 콘텐츠(data/timetable, holidays, changelog 등)는 필요할 때만 별도로 추가.
    # 절대 포함 금지: .env, secret/, data/manager_password.txt, data/bushexa.db*,
    #                 data/logs.tsv, logs/, .venv, .git

  시크릿 검사(두 방식 모두, 출력이 없어야 함. secret/README.txt 는 안내문이라 뺀다):
    tar tf <번들> | grep -E '(^|/)\.env$|secret/.+|manager_password|\.db|logs\.tsv' | grep -v '/secret/README\.txt$'

compose 명령 (이 문서의 모든 podman 명령은 배포 루트에서, 이 형태로):
  CONTAINERS_CONF_OVERRIDE=$PWD/containers.conf podman-compose -f docker/compose.yaml <하위 명령>
  - CONTAINERS_CONF_OVERRIDE: rootless podman 의 keyring 생성(EDQUOT "Disk quota exceeded")을 끈다
    (containers.conf 머리 주석). 빠뜨리면 기동이 실패할 수 있다.
  - 아래의 pc 는 이 형태를 줄인 셸 함수다(배포 루트에서 한 번 정의):
      pc() { CONTAINERS_CONF_OVERRIDE=$PWD/containers.conf podman-compose -f docker/compose.yaml "$@"; }

서버에서 최초 빌드+기동:
  1) mkdir bushexa-deploy && tar xf bushexa-deploy.tar -C . && cd bushexa-deploy
  2) cp .env.example .env         # BUSHEXA_API_KEY, BUSHEXA_SESSION_SECRET, DATABASE_URL 채우기
  3) mkdir -p secret data logs    # secret/ 에 키 파일 배치(chmod 600)
  4) 최초 1회 스키마(SQLite, 기존 스키마 있으면 no-op):
       pc run --rm --entrypoint python app -m bushexa init-db
  5) pc up -d --build
  6) scripts/recrawl_rail.sh      # KTX·동해선 시간표 즉시 수집(안 하면 다음 새벽 02~03시)
  (docker 는 CONTAINERS_CONF_OVERRIDE 없이 docker compose -f docker/compose.yaml ...)

배포 시 1회 보안 조치 (2026-09-29 기준 미완료 — 끝나면 이 절을 지운다):
  a) 관리자 비밀번호 교체: 기동 후 http://<host>:8017/admin/password
     (예전 해시가 git 이력에 남아 있음 — docs/refactor/postmortems/PM-013)
  b) 수정(PM-016) 이전 로그에 남은 API 키 정리 — 앱을 멈춘 뒤 치환하고 다시 시작:
       pc stop app
       sudo sed -i -E "s/(service_?key=)[^&[:space:]\"'()<>]+/\\1***/Ig" logs/*.log*
       pc start app
       grep -ic "servicekey=[^*]" logs/*.log*   # 모두 0 이어야 함

갱신할 때 — build-bus-tar.sh 번들(apply-bus-tar.sh 가 든 번들):
  번들을 배포 루트 밖에 풀고 배포 루트를 인자로 준다. 적용하면 컨테이너를 내렸다 올려 컨테이너 로그가
  사라진다. 4.3.0 부터는 접근 로그가 logs/access-YYYY-MM-DD.log 에도 남지만(BUSHEXA_ACCESS_LOG_DAYS 일,
  기본 14), 그 전 버전에서 올릴 때는 컨테이너 로그(User-Agent 포함)를 먼저 남긴다.
    mkdir -p /tmp/bx && tar xzf bushexa-deploy.<버전>.tar.gz -C /tmp/bx
    cd <배포 루트>
    pc logs app > logs/container-before-$(date +%Y%m%d-%H%M).log 2>&1     # 4.3.0 이전에서 올릴 때
    DRY_RUN=1 /tmp/bx/bushexa-deploy/apply-bus-tar.sh <배포 루트>   # 미리보기
    /tmp/bx/bushexa-deploy/apply-bus-tar.sh <배포 루트>
    scripts/check_scrape_decoy.sh      # 일반 UA 는 진짜 표, HeadlessChrome·Claude UA 는 교란 표,
                                       # robots.txt·noindex·숨김 안내, AI 요청 집계(종료 코드 0)
  - apply-bus-tar.sh 순서: 백업(backups/predeploy-<시각>-v<옛 버전>.tar.gz) → bushexa/ 를 번들과 같게
    (rsync --delete) → 바뀐 빌드 파일 → data/ 는 ktx_leg_profile.json 만 덮고(/admin/rail 에서 병합 적용한
    "merged": true 프로필은 보존) 나머지는 서버에 없을 때만(서버의 시간표·변경 이력·방학 기간은 그대로 남는다) → down → up -d --build → crawl-rail →
    상태와 /lite·/board·/ktx 응답 → deploy-history.log. .env·secret/·logs/·DB 는 건드리지 않는다.
  - 되돌리기: 끝에 출력되는 tar xzf <백업> -C <배포 루트> 후 pc down && pc up -d --build.

갱신할 때 — 수동(손으로 묶은 번들, 코드만 바뀌어도 이 순서):
  새 번들의 bushexa/(와 필요한 data 파일)를 덮어쓴 뒤 컨테이너를 내렸다 올린다.
    pc down
    pc up -d --build
    scripts/recrawl_rail.sh      # 철도 수집 대상·규칙이 바뀐 배포면(예: /ktx) 즉시 재수집
  - restart app 만으로는 새 코드가 반영되지 않았다(운영 podman-compose, 2026-09-30). bushexa/ 는
    ro bind-mount 라 --build 는 캐시로 금방 끝난다.
  - data/·secret/·logs/ 는 호스트 bind-mount 라 down 해도 남는다. 덮어쓸 때 서버의 .env, secret/,
    data/, logs/ 는 건드리지 않는다(data/ 는 이번 배포에 새로 필요한 파일만 놓는다).

웹:   http://<host>:8017/        (compose 포트 매핑 8017:8000)
      http://<host>:8017/lite    (FASTER 모드 — 폰트/JS 없는 즉시 렌더 평문 HTML)
      http://<host>:8017/admin/  (관리자)
상태: pc ps
      pc exec app supervisorctl -c /app/docker/supervisord.conf status
로그: pc logs -f app     (호스트 logs/ 에도 파일로 기록)
      logs/access-YYYY-MM-DD.log  gunicorn 접근 로그(IP·User-Agent 포함, healthcheck 제외). 보관 일수는
                                  .env 의 BUSHEXA_ACCESS_LOG_DAYS(기본 14, 0 이면 쓰지 않음)
      logs/ratelimit.log          주소별 한도(초당 20회)를 넘은 요청. 기본은 429 로 거절한다.
                                  .env 에 BUSHEXA_RATE_LIMIT=log 를 넣고 down/up 하면 기록만 한다
      AI 도구 요청만: grep -E 'Claude|GPTBot|ChatGPT|Perplexity|HeadlessChrome' logs/access-*.log
참고: docker/compose.yaml 은 context: .. (= 번들 루트)로 빌드하며
      ../data(rw) ../secret(ro) ../logs 를 마운트합니다. (postgres-data 없음)
