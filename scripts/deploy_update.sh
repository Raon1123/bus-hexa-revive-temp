#!/usr/bin/env bash
# scripts/deploy_update.sh — 새 배포 번들의 코드를 운영 배포 루트에 반영한다.
# README.txt "갱신할 때"와 docs/deploy-plan-2026-12.md §3 의 절차를 한 번에 실행한다.
#
# 사용(서버에서. 새 번들은 배포 루트와 다른 곳에 푼다):
#   mkdir -p ~/incoming && tar xf bushexa-deploy.tar -C ~/incoming
#   bash ~/incoming/bushexa-deploy/scripts/deploy_update.sh <배포 루트>     # 예: ~/bushexa-deploy
#
# 하는 일:
#   0) 배포 루트 전체 백업 → <배포 루트의 상위>/bushexa-backup-<시각>/ (SKIP_BACKUP=1 이면 생략)
#   1) 지금 컨테이너 로그의 HeadlessChrome 요청 줄을 logs/headless-before-<시각>.log 로 저장
#      (pc down 하면 컨테이너 로그가 사라진다)
#   2) bushexa/ 를 번들 것으로 교체(옛것은 bushexa.prev-<시각>/), pyproject.toml·uv.lock·
#      .python-version·README.txt·scripts/*.sh 덮어쓰기. docker/ 는 다를 때 차이만 보여 주고
#      건드리지 않는다(바꾸려면 COPY_DOCKER=1)
#   3) pc build(지금 서비스는 그대로 둔 채 이미지 먼저 빌드 — 실패하면 여기서 멈춘다)
#      → pc down → pc up -d --build → /lite 응답 대기(최대 120초)
#   4) scripts/recrawl_rail.sh(SKIP_RECRAWL=1 이면 생략), supervisorctl status
#   5) scripts/check_scrape_decoy.sh
# 건드리지 않는 것: .env, secret/, data/, logs/(1의 파일만 더한다), containers.conf
# 중간에 실패하면 되돌리는 명령을 출력한다.
set -euo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$(cd "${1:?사용: deploy_update.sh <배포 루트>}" && pwd)"
TS="$(date +%Y%m%d-%H%M%S)"
WEB_PORT="${WEB_PORT:-8017}"
COMPOSE="${COMPOSE:-podman-compose}"

[ -f "$DEST/docker/compose.yaml" ] && [ -f "$DEST/.env" ] \
    || { echo "배포 루트가 아니다(docker/compose.yaml 또는 .env 없음): $DEST" >&2; exit 1; }
[ -d "$SRC/bushexa" ] || { echo "번들 경로가 아니다(bushexa/ 없음): $SRC" >&2; exit 1; }
[ "$SRC" != "$DEST" ] || { echo "번들을 배포 루트와 다른 곳에 풀어서 실행한다" >&2; exit 1; }

cd "$DEST"
pc() { CONTAINERS_CONF_OVERRIDE="$DEST/containers.conf" "$COMPOSE" -f "$DEST/docker/compose.yaml" "$@"; }
BACKUP="$(dirname "$DEST")/bushexa-backup-$TS"
CODE_SWAPPED=""

rollback_help() {
    echo
    echo "!! 배포가 끝나지 않았다. 되돌리려면:"
    if [ -n "$CODE_SWAPPED" ]; then
        echo "   cd '$DEST' && rm -rf bushexa && mv 'bushexa.prev-$TS' bushexa"
        [ -d "$BACKUP" ] && echo "   cp -a '$BACKUP/pyproject.toml' '$BACKUP/uv.lock' '$DEST/'"
    fi
    echo "   cd '$DEST' && CONTAINERS_CONF_OVERRIDE=\$PWD/containers.conf $COMPOSE -f docker/compose.yaml down"
    echo "   cd '$DEST' && CONTAINERS_CONF_OVERRIDE=\$PWD/containers.conf $COMPOSE -f docker/compose.yaml up -d --build"
}
trap rollback_help ERR

if [ -z "${SKIP_BACKUP:-}" ]; then
    echo "== 0) 백업: $BACKUP"
    cp -a "$DEST" "$BACKUP"
fi

echo "== 1) 지금 컨테이너 로그의 HeadlessChrome 요청 저장"
mkdir -p logs
HC_LOG="logs/headless-before-$TS.log"
{ pc logs app 2>&1 || true; } | grep HeadlessChrome > "$HC_LOG" || true
echo "   $(wc -l < "$HC_LOG") 줄 → $DEST/$HC_LOG"

echo "== 2) 코드 교체"
mv bushexa "bushexa.prev-$TS"
CODE_SWAPPED=1
cp -a "$SRC/bushexa" bushexa
for f in pyproject.toml uv.lock .python-version README.txt; do
    if [ -f "$SRC/$f" ]; then cp -a "$SRC/$f" "$f"; fi
done
mkdir -p scripts
cp -a "$SRC"/scripts/*.sh scripts/
if ! diff -rq "$SRC/docker" docker >/dev/null 2>&1; then
    if [ "${COPY_DOCKER:-}" = 1 ]; then
        cp -a "$SRC/docker/." docker/
        echo "   docker/ 를 번들 것으로 덮어씀"
    else
        echo "   [주의] docker/ 가 번들과 다르다(덮어쓰지 않음. 바꾸려면 COPY_DOCKER=1):"
        diff -rq "$SRC/docker" docker || true
    fi
fi

echo "== 3) 이미지 빌드 → 재기동 (down → up -d --build)"
pc build
pc down
pc up -d --build
echo -n "   /lite 대기"
for _ in $(seq 1 60); do
    if curl -sf -o /dev/null "http://localhost:$WEB_PORT/lite"; then break; fi
    echo -n "."
    sleep 2
done
echo
curl -sf -o /dev/null "http://localhost:$WEB_PORT/lite" || { echo "/lite 가 응답하지 않는다" >&2; false; }
echo "   /lite 응답 OK"

echo "== 4) 철도 시간표 재수집·프로세스 상태"
if [ -z "${SKIP_RECRAWL:-}" ]; then
    scripts/recrawl_rail.sh || echo "   [주의] recrawl_rail.sh 실패 — 다음 새벽 02~03시에 다시 받는다"
fi
pc exec app supervisorctl -c /app/docker/supervisord.conf status || true

trap - ERR
echo "== 5) 자동 브라우저 교란 확인"
BASE_URL="http://localhost:$WEB_PORT" scripts/check_scrape_decoy.sh || {
    echo "[주의] 교란 확인 실패 — 위 [FAIL] 줄을 본다. 서비스는 떠 있다."
    exit 1
}
echo
echo "완료. 백업: $BACKUP  옛 코드: $DEST/bushexa.prev-$TS (확인 뒤 지워도 된다)"
