"""CompositeLocationClient 검증: TAGO 우선 + 울산 BIS fallback(혼용).

네트워크 0건 — fake 클라이언트 주입. 기대값은 이 파일이 정의한 알려진 입력에서 정해짐(E-13).
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from bushexa.api_clients.composite_location import CompositeLocationClient
from bushexa.api_clients.errors import TagoError
from bushexa.api_clients.tago import BusLocation, TagoResponse
from bushexa.api_clients.ulsan_bis import Arrival, UlsanBisClient
from bushexa.crawler.recorder import GovtrackRecorder
from bushexa.crawler.state import VehicleTimeline
from bushexa.data.constants import ROUTEID, STOP_IDS
from bushexa.time_utils import KSTClock

_FIXTURES = Path(__file__).parent.parent / "fixtures" / "ulsan"
_QUOTA_XML = (_FIXTURES / "arrival_quota_exceeded.xml").read_bytes()   # 2027-01-01 실응답
_NO_BUS_XML = (_FIXTURES / "arrival_no_bus.xml").read_bytes()
_FAIL_XML = b"<tableInfo><resultCode>300</resultCode><resultMsg>FAIL</resultMsg></tableInfo>"

# 알려진 노선: 195000178 = 713/명촌(시내)방면. 그 경유 정류장 중 하나를 fallback 대상으로 쓴다.
_ROUTE = "195000178"
_NODE = "196040231"  # STOP_IDS[_NODE] = '울산과학기술원정문 (시내)'
_NODE_NAME = STOP_IDS[_NODE]


class _FakeTago:
    def __init__(self, *, raise_exc=None, response=None):
        self._raise = raise_exc
        self._response = response
        self.calls = 0

    def fetch_bus_locations(self, route_id, *, page=1, rows=70):
        self.calls += 1
        if self._raise is not None:
            raise self._raise
        return self._response


class _FakeUlsan:
    def __init__(self, arrivals_by_stop):
        self._by_stop = arrivals_by_stop
        self.calls: list[str] = []

    def fetch_arrivals(self, stop_id, *, page=1, rows=50):
        self.calls.append(stop_id)
        return self._by_stop.get(stop_id, [])


def test_tago_success_no_fallback():
    """TAGO가 성공하면 그 응답을 그대로 쓰고 울산은 호출하지 않는다."""
    resp = TagoResponse(result_code="00", total_count=1,
                        items=[BusLocation(node_id=_NODE, node_name=_NODE_NAME, vehicle_no="T1")])
    tago = _FakeTago(response=resp)
    ulsan = _FakeUlsan({})
    c = CompositeLocationClient(tago, ulsan)

    out = c.fetch_bus_locations(_ROUTE)

    assert out is resp
    assert ulsan.calls == [], "TAGO 성공 시 울산 fallback이 호출되면 안 됨"


def test_tago_error_falls_back_to_ulsan():
    """TAGO가 TagoError면 울산 도착정보에서 위치를 보완한다(present_stop→node_id 역매핑)."""
    tago = _FakeTago(raise_exc=TagoError("30", "SERVICE_KEY_IS_NOT_REGISTERED_ERROR"))
    ulsan = _FakeUlsan({
        _NODE: [Arrival(route_id=_ROUTE, present_stop=_NODE_NAME, vehicle_no="U1", arrival_time=120)],
    })
    c = CompositeLocationClient(tago, ulsan)

    out = c.fetch_bus_locations(_ROUTE)

    assert [i.vehicle_no for i in out.items] == ["U1"]
    assert out.items[0].node_id == _NODE  # 이름→node_id 역매핑 성공
    assert ulsan.calls, "fallback 시 울산이 호출돼야 함"


def test_fallback_ignores_other_routes_and_unmapped_names():
    """fallback은 다른 노선 도착·매핑 불가 정류장명을 건너뛴다."""
    tago = _FakeTago(raise_exc=TagoError("EMPTY", "빈 응답"))
    ulsan = _FakeUlsan({
        _NODE: [
            Arrival(route_id=_ROUTE, present_stop=_NODE_NAME, vehicle_no="U1", arrival_time=60),
            Arrival(route_id="999999999", present_stop=_NODE_NAME, vehicle_no="OTHER", arrival_time=60),
            Arrival(route_id=_ROUTE, present_stop="존재하지않는정류장", vehicle_no="U2", arrival_time=60),
        ],
    })
    c = CompositeLocationClient(tago, ulsan)

    out = c.fetch_bus_locations(_ROUTE)

    vehicles = {i.vehicle_no for i in out.items}
    assert vehicles == {"U1"}, f"매핑 가능한 해당 노선 차량만 남아야 함, got {vehicles}"


def test_fallback_caches_stop_queries():
    """같은 stop_id를 짧은 TTL 내 두 번 조회하면 울산은 1회만 호출(사이클 내 중복 방지)."""
    tago = _FakeTago(raise_exc=TagoError("EMPTY", "빈 응답"))
    ulsan = _FakeUlsan({_NODE: [Arrival(route_id=_ROUTE, present_stop=_NODE_NAME, vehicle_no="U1", arrival_time=60)]})
    c = CompositeLocationClient(tago, ulsan, cache_ttl=60.0)

    c.fetch_bus_locations(_ROUTE)
    first_calls = len(ulsan.calls)
    c.fetch_bus_locations(_ROUTE)
    # 두 번째 호출은 캐시 사용 → 동일 stop 재조회 없음
    assert len(ulsan.calls) == first_calls, "TTL 내 동일 stop 재조회는 캐시되어야 함"


# ---------------------------------------------------------------------------
# PM-019: 대체 조회가 실패하면 '차량 0대'가 아니라 실패여야 한다
# ---------------------------------------------------------------------------

class _FakeSession:
    """요청마다 같은 본문을 주는 연결 대역 — UlsanBisClient 의 실제 오류 판정을 그대로 탄다."""

    def __init__(self, body: bytes):
        self.body = body
        self.calls = 0

    def get(self, url, **_):
        self.calls += 1
        return SimpleNamespace(status_code=200, content=self.body)


def _failing_client(body: bytes, **kwargs):
    original = TagoError("99", "가용한 세션이 존재하지 않습니다. (30/30)")
    ulsan = UlsanBisClient("dummy")
    ulsan._session = session = _FakeSession(body)
    client = CompositeLocationClient(_FakeTago(raise_exc=original), ulsan, **kwargs)
    return client, session, original


def test_fallback_all_stops_failed_reraises_tago_error():
    """대체 조회가 전부 실패하면 빈 성공이 아니라 원래 위치조회 오류가 올라온다."""
    client, _, original = _failing_client(_FAIL_XML)

    with pytest.raises(TagoError) as caught:
        client.fetch_bus_locations(_ROUTE)

    assert caught.value is original


def test_fallback_stops_calling_after_quota_exceeded():
    """일일 한도 초과(코드 22)를 받으면 남은 정류장을 부르지 않는다."""
    client, session, _ = _failing_client(_QUOTA_XML)

    with pytest.raises(TagoError):
        client.fetch_bus_locations(_ROUTE)

    assert session.calls == 1


def test_fallback_caches_failed_stops_within_ttl():
    """실패한 정류장도 TTL 안에는 다시 부르지 않는다 — 장애 중에 호출이 늘지 않게."""
    client, session, _ = _failing_client(_FAIL_XML, cache_ttl=60.0)

    for _ in range(2):
        with pytest.raises(TagoError):
            client.fetch_bus_locations(_ROUTE)

    assert session.calls == len(set(ROUTEID[_ROUTE][3]))


def test_fallback_all_stops_answered_without_bus_is_success():
    """모든 정류장이 정상 응답했는데 이 노선 차량이 없으면 성공(0대)이다."""
    client, _, _ = _failing_client(_NO_BUS_XML)

    assert client.fetch_bus_locations(_ROUTE).items == []


def test_fallback_partial_failure_keeps_found_vehicles():
    """일부 정류장만 실패하면 응답한 정류장에서 찾은 차량은 그대로 쓴다."""

    class _PartlyFailing:
        def fetch_arrivals_strict(self, stop_id):
            if stop_id != _NODE:
                raise TimeoutError("read timeout")
            return [Arrival(route_id=_ROUTE, present_stop=_NODE_NAME, vehicle_no="U1", arrival_time=60)]

    client = CompositeLocationClient(_FakeTago(raise_exc=TagoError("EMPTY", "빈 응답")), _PartlyFailing())

    assert [i.vehicle_no for i in client.fetch_bus_locations(_ROUTE).items] == ["U1"]


def test_cycle_counts_route_as_failed_when_fallback_fails():
    """대체까지 실패한 노선은 수집 사이클에서 실패로 집계된다 — 상태 화면이 정상으로 보이지 않게."""
    client, _, _ = _failing_client(_QUOTA_XML)
    recorder = GovtrackRecorder(client, VehicleTimeline(), None, KSTClock(),
                                tracked_stops_by_route={_ROUTE: set(ROUTEID[_ROUTE][3])})

    cycle = recorder.run_cycle(dry_run=True)

    assert cycle.route_results[_ROUTE].api_ok is False
    assert cycle.total_errors == 1
