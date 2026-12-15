#!/usr/bin/env bash
# scripts/check_scrape_decoy.sh — 운영 서버에서 자동 브라우저 교란이 동작하는지 확인하고,
# HeadlessChrome 요청이 얼마나 오는지 센다(docs/guide/architecture.md §6 "자동 브라우저 교란").
#
# 배포 루트(docker/compose.yaml 이 있는 곳)에서:
#   scripts/check_scrape_decoy.sh                         # http://localhost:8017
#   BASE_URL=http://127.0.0.1:8017 scripts/check_scrape_decoy.sh
#   STATS_ONLY=1 scripts/check_scrape_decoy.sh            # 배포 전: 로그 집계만(교란 확인 생략)
#
# 확인:
#   1) 일반 Chrome UA → /partial/board 에 교란 안내가 없다
#   2) HeadlessChrome UA → /partial/board·/board·/lite 에 "5초 뒤 다시 시도" 안내가 있다
#   3) 진짜 표와 교란 표의 출발 시각이 겹치지 않는다(겹치면 경고: 두 요청 사이에 표가 바뀌었을 수 있다)
#   4) 지금 컨테이너 로그(gunicorn 접근 로그, User-Agent 포함)의 HeadlessChrome 요청 수·경로·주소 상위,
#      logs/ 의 "교란 게시판 응답" 줄 수. 컨테이너 로그는 pc down 하면 사라지므로 그 뒤부터만 센다.
# 종료 코드: 0 = 1·2 통과, 1 = 실패
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BASE_URL="${BASE_URL:-http://localhost:8017}"
COMPOSE="${COMPOSE:-podman-compose}"
export CONTAINERS_CONF_OVERRIDE="${CONTAINERS_CONF_OVERRIDE:-$ROOT/containers.conf}"
HUMAN_UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36'
BOT_UA='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/156.0.0.0 Safari/537.36'
MARK='5초 뒤 다시 시도'

fail=0
ok()   { echo "[OK]   $*"; }
bad()  { echo "[FAIL] $*"; fail=1; }
warn() { echo "[WARN] $*"; }
get()  { curl -sS --max-time 10 -A "$1" "$BASE_URL$2?lang=ko"; }
times_of() { grep -oE '>[0-2][0-9]:[0-5][0-9]<' | tr -d '<>' | sort -u; }

if [ -z "${STATS_ONLY:-}" ]; then
    echo "== 교란 동작 확인: $BASE_URL"
    human="$(get "$HUMAN_UA" /partial/board)" || bad "일반 UA 요청 실패"
    bot="$(get "$BOT_UA" /partial/board)" || bad "HeadlessChrome UA 요청 실패"
    if grep -q "$MARK" <<<"${human:-}"; then
        bad "일반 UA 에 교란 안내가 나온다"
    else
        ok "일반 UA: 교란 안내 없음"
    fi
    for path in /partial/board /board /lite; do
        if get "$BOT_UA" "$path" | grep -q "$MARK"; then
            ok "HeadlessChrome UA $path: 교란 안내 있음"
        else
            bad "HeadlessChrome UA $path: 교란 안내 없음 (새 코드가 안 올라갔거나 BUSHEXA_SCRAPE_DECOY=0)"
        fi
    done
    echo "       진짜 표 시각: $(times_of <<<"${human:-}" | tr '\n' ' ')"
    echo "       교란 표 시각: $(times_of <<<"${bot:-}" | tr '\n' ' ')"
    common="$(comm -12 <(times_of <<<"${human:-}") <(times_of <<<"${bot:-}") | tr '\n' ' ')"
    if [ -n "${common// /}" ]; then
        warn "겹치는 시각: $common(두 요청 사이에 표가 바뀌었으면 그럴 수 있다. 다시 실행해 본다)"
    else
        ok "진짜 출발 시각이 교란 표에 없음"
    fi
fi

echo "== HeadlessChrome 요청 집계 (지금 컨테이너가 뜬 뒤부터)"
if command -v "$COMPOSE" >/dev/null 2>&1 && logs="$("$COMPOSE" -f "$ROOT/docker/compose.yaml" logs app 2>&1)"; then
    hc="$(grep HeadlessChrome <<<"$logs" || true)"
    echo "  접근 로그 HeadlessChrome 줄: $(grep -c . <<<"$hc" || true) / 전체 $(grep -c . <<<"$logs" || true)"
    if [ -n "$hc" ]; then
        echo "  경로 상위:"
        grep -oE '"(GET|POST|HEAD) [^ "]+' <<<"$hc" | awk '{print $2}' | sed 's/?.*//' | sort | uniq -c | sort -rn | head -10
        echo "  주소 상위(rootless podman 이면 모두 같은 내부 주소로 보일 수 있다):"
        grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3} - ' <<<"$hc" | awk '{print $1}' | sort | uniq -c | sort -rn | head -5
    fi
else
    warn "컨테이너 로그를 읽지 못함($COMPOSE logs app)"
fi
decoy_lines="$(cat "$ROOT"/logs/bushexa.log* 2>/dev/null | grep -c '교란 게시판 응답' || true)"
echo "  logs/bushexa.log* 의 '교란 게시판 응답' 줄: ${decoy_lines:-0}"

exit "$fail"
