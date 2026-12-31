#!/bin/sh
# docker/start-nginx.sh — BUSHEXA_RATE_LIMIT 에 맞춰 nginx 설정을 만들고 실행한다(supervisord 의 nginx program).
#   on = 넘친 요청 거절, log(기본) = 거절하지 않고 기록만. 그 밖의 값은 log 로 처리하고 경고한다
#   (오타 하나로 사이트가 내려가거나 사용자가 막히지 않게).
set -eu
case "${BUSHEXA_RATE_LIMIT:-log}" in
    on)  dry_run=off ;;
    log) dry_run=on ;;
    *)   dry_run=on
         echo "[nginx] 경고: BUSHEXA_RATE_LIMIT='$BUSHEXA_RATE_LIMIT' 은 on 또는 log 여야 합니다. log 로 실행합니다." >&2 ;;
esac
conf="${NGINX_CONF_OUT:-/tmp/bushexa-nginx.conf}"
sed "s/@DRY_RUN@;/$dry_run;/" "$(dirname "$0")/nginx.conf" > "$conf"
echo "[nginx] 요청 제한: $([ "$dry_run" = off ] && echo '거절' || echo '기록만')" >&2
exec nginx -c "$conf" -g 'daemon off;'
