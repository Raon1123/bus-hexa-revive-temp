"""정류장 ID 점검 실행·저장 — TAGO 경유정류소 조회 → domain/stop_id_check → ``data/stop_id_check.json``.

cache-refresh 워커가 주 1회, CLI ``check-stop-ids`` 가 즉시 실행한다. 관리자 대시보드는 파일만 읽는다.
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from bushexa.data.constants import PASSAGE_TRIP_ROUTES, TRACKED_ROUTES, VIA_STATION_ROUTES
from bushexa.domain.stop_id_check import compare, expected_from_constants
from bushexa.fileio import locked_update_json, read_json
from bushexa.redact import redact_secrets
from bushexa.time_utils import KSTClock

logger = logging.getLogger("bushexa.services.stop_id_check")

INTERVAL_DAYS = 7


def check_path(data_dir) -> Path:
    return Path(data_dir) / "stop_id_check.json"


def load_check(data_dir) -> dict:
    """저장된 점검 결과. 없거나 깨졌으면 빈 dict."""
    return read_json(check_path(data_dir), {}, expect=dict, warn_label="정류장 ID 점검 결과")


def is_due(data_dir, clock) -> bool:
    """마지막 성공한 점검이 없거나 7일 이상 지났는지(날짜 기준 — 새벽 실행 시각이 조금씩 달라도 주 1회).

    확인 못 한 노선이 남아 있으면 7일을 기다리지 않고 다음 날 다시 본다.
    """
    result = load_check(data_dir)
    try:
        last = datetime.fromisoformat(result["checked_at"]).date()
    except (KeyError, TypeError, ValueError):
        return True
    return (clock.now().date() - last).days >= (1 if result.get("unchecked") else INTERVAL_DAYS)


def run_check(config, *, client=None, clock=None) -> dict:
    """지금 점검하고 파일에 기록한다.

    반환 dict 의 ``ok`` 가 거짓이면 절반 넘는 노선을 조회하지 못한 것이다. 이때 직전 결과는 그대로 두고
    ``last_failed_at`` 만 남긴다.
    """
    if client is None:
        from bushexa.api_clients.tago import TagoClient
        client = TagoClient(config.api_key)
    clock = clock or KSTClock()
    # 뒤의 것이 앞을 덮는다 — PASSAGE_TRIP_ROUTES 에만 있는 것은 413·543 변형 편이다.
    routes = {**PASSAGE_TRIP_ROUTES, **TRACKED_ROUTES, **VIA_STATION_ROUTES}
    actual, failed = {}, dict.fromkeys(routes)
    for _attempt in range(2):   # TAGO 의 "가용한 세션" 오류는 곧 풀린다 — 실패한 노선만 한 번 더
        for route_id in list(failed):
            try:
                stops = client.fetch_all_route_stops(route_id)
            except Exception as exc:  # 노선 하나의 실패가 나머지를 막지 않는다(ADR-013)
                failed[route_id] = redact_secrets(f"{type(exc).__name__}: {exc}")
                continue
            if stops:
                actual[route_id] = stops
                del failed[route_id]
            else:
                failed[route_id] = "빈 목록"
    unchecked = [{"route_id": rid, "bus": routes[rid][0], "direction": routes[rid][1], "reason": reason}
                 for rid, reason in failed.items()]
    for u in unchecked:
        logger.warning("정류장 ID 점검: %s %s(%s) 확인 못 함 — %s",
                       u["bus"], u["direction"], u["route_id"], u["reason"])

    path = check_path(config.data_dir)
    now = clock.now().isoformat()
    result = {"route_count": len(routes), "unchecked": unchecked}
    if len(unchecked) * 2 > len(routes):
        logger.error("정류장 ID 점검 실패: %d개 노선 중 %d개 조회 실패(직전 결과 유지)",
                     len(routes), len(unchecked))
        locked_update_json(path, lambda old: {**(old if isinstance(old, dict) else {}),
                                              "last_failed_at": now}, default={})
        return {**result, "ok": False}

    mismatches, to_check = compare(actual, expected_from_constants(), targets=routes, route_meta=routes)
    for row in mismatches:
        logger.warning("정류장 ID 불일치: %s %s(%s) 정류장 %s %s %s 후보 %s [%s]",
                       row["bus"], row["direction"], row["route_id"], row["stop_id"], row["name"],
                       f"순번 {row['expected_order']}→{row['actual_orders']}"
                       if row["kind"] == "order" else "목록에 없음",
                       ",".join(x["stop_id"] for x in row["candidates"]) or "없음",
                       ", ".join(row["sources"]))
    result.update(checked_at=now, mismatches=mismatches, to_check=to_check)
    locked_update_json(path, lambda _old: result, default={})
    logger.info("정류장 ID 점검: %d개 노선, 확인 못 함 %d, 불일치 %d, 확인 필요 %d",
                len(routes), len(unchecked), len(mismatches), len(to_check))
    return {**result, "ok": True}
