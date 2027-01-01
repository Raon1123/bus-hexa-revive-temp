"""TAGO(국토부) 위치조회 + 울산 BIS 도착정보 혼용 위치 소스.

govtrack 데몬은 노선별 차량 위치를 TagoClient로 조회한다. TAGO가 장애·키 미등록·
쿼터초과로 실패하면(빈/XML 응답 → TagoError) 데몬이 해당 노선을 통째로 건너뛴다.

CompositeLocationClient는 TagoClient 인터페이스(`fetch_bus_locations`)를 그대로 노출하되,
TAGO 실패 시 **울산 BIS 도착정보(present_stop)** 로부터 위치를 보완해 govtrack이 계속
수집하도록 한다(사용자 요청: "TAGO 위치조회와 울산버스 API를 적절히 혼용").

한계: 울산 도착정보의 present_stop은 정류장 '이름'이라 STOP_IDS(이름→node_id) 역매핑이
필요하다. 이름이 매칭되지 않으면(노선 외/표기 상이) 해당 항목은 건너뛴다. 즉 fallback은
best-effort 이며 TAGO 정상 동작이 1순위다. 대체 조회에서 정류장이 하나도 응답하지 않으면 원래 TAGO 오류를
다시 올린다 — 빈 결과로 돌려주면 수집 데몬이 '성공, 차량 0대'로 집계한다(PM-019).

NOTE(감사 2-2): present_stop 의미 불확실성 — 울산 BIS ``presentstopnm`` 필드가
"현재 위치 정류소"인지 "다음 도착 정류소"인지 API 문서로 확인되지 않았다. 의미가 다르면
통과 기록이 항상 1정류소 앞서거나 뒤처진다. 이 불확실성은 본 코드에서 해소할 수 없으며
API 문서 확인 시 주석 갱신 필요.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import Counter, defaultdict

import requests

from bushexa.api_clients.errors import TagoError
from bushexa.api_clients.tago import BusLocation, TagoResponse
from bushexa.data.constants import STOP_IDS, TRACKED_ROUTES, clean_stop_name as _clean

logger = logging.getLogger("bushexa.api_clients.composite_location")

_QUOTA_EXCEEDED = "22"   # data.go.kr 일일 호출 한도 초과


def _build_name_index() -> tuple[dict[str, str], dict[str, str]]:
    """STOP_IDS(node_id→name)로부터 이름→node_id 역인덱스 2종을 만든다.

    - exact: 원문 이름 → node_id (먼저 본 것 우선)
    - clean: 괄호 제거 이름 → node_id (괄호 제거 후 유일한 경우만; 모호하면 제외)

    이 전역 인덱스는 동명 정류소를 해결하지 못한다(감사 2-2). 노선 인지형 인덱스
    ``_build_route_name_index``를 우선하고 여기를 폴백으로 사용한다.
    """
    exact: dict[str, str] = {}
    for nid, nm in STOP_IDS.items():
        exact.setdefault(nm, nid)
    clean_counts = Counter(_clean(nm) for nm in STOP_IDS.values())
    clean: dict[str, str] = {}
    for nid, nm in STOP_IDS.items():
        c = _clean(nm)
        if c and clean_counts[c] == 1:
            clean.setdefault(c, nid)
    return exact, clean


def _build_route_name_index() -> dict[str, dict[str, list[str]]]:
    """노선별 이름→node_id 인덱스를 만든다(감사 2-2).

    반환: {route_id: {stop_name: [node_id, ...]}}
    노선의 tracked stop_ids(TRACKED_ROUTES[rid][3])와 STOP_IDS를 교집합해 노선에 속한 정류소만 포함.
    """
    # STOP_IDS는 node_id→name. 역인덱스 먼저 구축: name → [node_id, ...]
    name_to_nodes: dict[str, list[str]] = defaultdict(list)
    for nid, nm in STOP_IDS.items():
        name_to_nodes[nm].append(nid)

    route_idx: dict[str, dict[str, list[str]]] = {}
    for rid, meta in TRACKED_ROUTES.items():
        stop_ids_for_route: list[str] = meta[3]
        idx: dict[str, list[str]] = defaultdict(list)
        for nid in stop_ids_for_route:
            nm = STOP_IDS.get(nid)
            if nm:
                idx[nm].append(nid)
        route_idx[rid] = dict(idx)
    return route_idx


class CompositeLocationClient:
    """TAGO 우선 + 울산 BIS fallback 위치 소스. TagoClient와 동일한 호출부 인터페이스."""

    def __init__(self, tago, ulsan, *, cache_ttl: float = 8.0):
        """``tago``: TagoClient(또는 호환). ``ulsan``: UlsanBisClient(또는 호환).

        ``cache_ttl``: 한 폴링 사이클 내 여러 노선이 같은 정류장을 조회할 때 울산 호출을
        중복하지 않도록 stop_id별 도착정보를 짧게 캐시(초).
        """
        self.tago = tago
        self.ulsan = ulsan
        self.cache_ttl = cache_ttl
        self._exact, self._clean = _build_name_index()
        # 감사 2-2: 노선 인지형 이름→node_id 인덱스. route_id → {name → [node_id, ...]}
        self._route_name_idx = _build_route_name_index()
        self._cache: dict[str, tuple[float, list | Exception]] = {}
        # E3: recorder가 노선 fetch를 병렬화하면 TAGO 동시 장애 시 여러 스레드가 동시에
        # fallback으로 들어온다. check-fetch-store를 단일 락으로 묶어 (a) 캐시 경합 제거
        # (b) 울산 호출을 직렬화해 장애 중 울산 QPS가 기존 순차 루프와 동일하게 묶이도록
        # 한다. TAGO 정상 경로(fetch_bus_locations 성공)는 이 락을 지나지 않는다.
        self._cache_lock = threading.Lock()

    # -- public (TagoClient 호환) -------------------------------------------
    def fetch_bus_locations(self, route_id: str, *, page: int = 1, rows: int = 70) -> TagoResponse:
        try:
            return self.tago.fetch_bus_locations(route_id, page=page, rows=rows)
        except (TagoError, requests.exceptions.RequestException) as exc:
            logger.warning(
                "TAGO 위치조회 실패(%s) → 울산 BIS fallback: route=%s", exc, route_id
            )
            fallback = self._ulsan_fallback(route_id)
            if fallback is None:
                raise   # 대체 조회도 실패 — 원래 오류를 올려 '실패'로 집계되게 한다
            return fallback

    def fetch_route_stops(self, route_id: str, *, page: int = 1, rows: int = 70):
        # 경유 정류장 조회는 TAGO 전용(울산 대체 없음). 그대로 위임.
        return self.tago.fetch_route_stops(route_id, page=page, rows=rows)

    # -- fallback -----------------------------------------------------------
    def _arrivals_cached(self, stop_id: str) -> list | Exception:
        """정류장 도착정보. 실패는 예외 객체로 돌려주고 같이 캐시한다 — TTL 안에는 다시 부르지 않는다."""
        with self._cache_lock:  # E3: 병렬 fallback에서도 stop_id당 TTL 내 울산 호출 1회 보장
            now = time.monotonic()
            hit = self._cache.get(stop_id)
            if hit is not None and (now - hit[0]) < self.cache_ttl:
                return hit[1]
            # strict 판은 실패를 예외로 올려 '버스 없음'과 구별한다.
            fetch = getattr(self.ulsan, "fetch_arrivals_strict", None) or self.ulsan.fetch_arrivals
            try:
                arrivals = fetch(stop_id)
            except Exception as exc:
                arrivals = exc
            self._cache[stop_id] = (now, arrivals)
            return arrivals

    def _resolve_node(self, present_stop: str, route_id: str) -> str | None:
        """present_stop 이름 → node_id 역매핑(감사 2-2: 노선 인지형 우선).

        1. 노선별 인덱스에서 해당 route_id의 정류소와 교집합 시도.
           - 유일하게 매핑되면 그 node_id 반환.
           - 동명이 여럿이면 오기록보다 누락이 낫다(감사 2-2 결론): warning 로그 후 None 반환.
        2. 노선별 인덱스에 없으면 전역 exact/clean 인덱스로 폴백.

        NOTE(감사 2-2): present_stop이 "현재 정류소"인지 "다음 정류소"인지 불확실.
        API 문서 확인 전에는 1정류소 오프셋 가능성 존재.
        """
        route_idx = self._route_name_idx.get(route_id, {})
        candidates = route_idx.get(present_stop)
        if candidates:
            if len(candidates) == 1:
                return candidates[0]
            else:
                # 같은 노선 내 동명 정류소 — 오기록 방지를 위해 skip(감사 2-2)
                logger.warning(
                    "울산 BIS fallback: route=%s present_stop=%r 노선 내 동명 정류소 %d개 "
                    "— 오기록 방지를 위해 skip (감사 2-2)",
                    route_id, present_stop, len(candidates),
                )
                return None
        # 전역 인덱스 폴백
        return self._exact.get(present_stop) or self._clean.get(_clean(present_stop))

    def _ulsan_fallback(self, route_id: str) -> TagoResponse | None:
        """추적 정류장의 도착정보로 차량 위치를 만든다. 실패만 있고 응답한 정류장이 없으면 ``None``."""
        entry = TRACKED_ROUTES.get(route_id)
        if not entry:
            return TagoResponse(result_code="ULSAN", total_count=0, items=[])
        stop_ids = entry[3]
        by_vehicle: dict[str, BusLocation] = {}
        answered, failure = 0, None
        for sid in stop_ids:
            arrivals = self._arrivals_cached(sid)
            if isinstance(arrivals, Exception):
                failure = arrivals
                if getattr(arrivals, "result_code", None) == _QUOTA_EXCEEDED:
                    break   # 남은 정류장도 같은 답이므로 부르지 않는다
                continue
            answered += 1
            for arr in arrivals:
                if arr.route_id != route_id:
                    continue
                node_id = self._resolve_node(arr.present_stop, route_id)
                if node_id is None:
                    continue
                # 차량별 1건(가장 마지막 본 위치로 갱신)
                by_vehicle[arr.vehicle_no] = BusLocation(
                    node_id=node_id, node_name=arr.present_stop, vehicle_no=arr.vehicle_no,
                )
        if failure is not None:
            logger.error("울산 fallback 실패: route=%s 응답 %d/%d 정류장, 마지막 오류: %s",
                         route_id, answered, len(stop_ids), failure)
            if not answered:
                return None
        items = list(by_vehicle.values())
        if items:
            logger.info("울산 fallback: route=%s 차량 %d대 위치 보완", route_id, len(items))
        return TagoResponse(result_code="ULSAN", total_count=len(items), items=items)
