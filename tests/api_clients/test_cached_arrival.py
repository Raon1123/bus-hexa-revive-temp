"""CachedArrivalClient 검증 — 화면 서빙 경로가 cache(bus_arrival_cache)를 읽는지.

UlsanBisClient.fetch_arrivals와 동일 인터페이스로 BusArrivalRepo 백업본을 Arrival로 복원한다.
독립 출처: ADR-010(화면은 백업본을 읽는다) + Arrival/poller payload 계약(asdict 직렬화).
"""
from __future__ import annotations

import datetime
from dataclasses import asdict, replace

from bushexa.api_clients.cached_arrival import CachedArrivalClient
from bushexa.api_clients.ulsan_bis import Arrival
from bushexa.db.connection import create_connection
from bushexa.db.repo_arrival import BusArrivalRepo
from bushexa.db.schema import create_schema


def _repo() -> BusArrivalRepo:
    conn = create_connection("sqlite:///:memory:")
    create_schema(conn)
    return BusArrivalRepo(conn)


def test_fetch_arrivals_restores_arrival_objects():
    """poller가 asdict로 저장한 payload를 Arrival 객체로 복원해 돌려준다."""
    repo = _repo()
    arrivals = [
        Arrival(route_id="R1", present_stop="명촌", vehicle_no="123", arrival_time=180),
        Arrival(route_id="R2", present_stop="굴화", vehicle_no="456", arrival_time=60),
    ]
    repo.upsert("S1", [asdict(a) for a in arrivals], "2026-06-01T08:00:00+09:00")

    client = CachedArrivalClient(repo)
    result = client.fetch_arrivals("S1")

    assert result == arrivals  # 동일 구조로 복원 (frozen dataclass 동등성)


def test_fetch_arrivals_cache_miss_returns_empty():
    """cache 행이 없으면 [] (라이브 클라가 오류 시 [] 반환하는 것과 동일, ADR-013)."""
    client = CachedArrivalClient(_repo())
    assert client.fetch_arrivals("nope") == []


def test_fetch_arrivals_ignores_extra_payload_keys():
    """payload에 잉여 키가 섞여도 Arrival 필드만 추려 안전하게 복원한다."""
    repo = _repo()
    repo.upsert(
        "S2",
        [{"route_id": "R1", "present_stop": "명촌", "vehicle_no": "1", "arrival_time": 30, "junk": 1}],
        "T1",
    )
    result = CachedArrivalClient(repo).fetch_arrivals("S2")
    assert result == [Arrival(route_id="R1", present_stop="명촌", vehicle_no="1", arrival_time=30)]


def test_last_fetched_at():
    """staleness 표시용 fetched_at 노출. 없으면 None."""
    repo = _repo()
    repo.upsert("S3", [], "2026-06-01T09:00:00+09:00")
    client = CachedArrivalClient(repo)
    assert client.last_fetched_at("S3") == "2026-06-01T09:00:00+09:00"
    assert client.last_fetched_at("absent") is None


class _At:
    def __init__(self, iso):
        self.iso = iso

    def now(self):
        return datetime.datetime.fromisoformat(self.iso)


def test_stale_snapshot_is_not_served_as_current():
    """poller 가 실패해 캐시를 덮지 못하면 옛 스냅샷이 남는다 — max_age 를 넘으면 '지금 도착정보'로 내지 않는다
    (경계: 180초는 보이고 181초는 숨김). fetched_at 은 그대로 읽힌다. max_age 를 안 주면 종전과 같다."""
    repo = _repo()
    arrival = Arrival(route_id="R1", present_stop="명촌", vehicle_no="1", arrival_time=600)
    repo.upsert("S", [asdict(arrival)], "2026-06-01T08:00:00+09:00")

    def client(now):
        return CachedArrivalClient(repo, max_age_seconds=180, clock=_At(now))

    assert client("2026-06-01T08:03:00+09:00").fetch_arrivals("S") == [replace(arrival, arrival_time=420)]
    assert client("2026-06-01T08:03:01+09:00").fetch_arrivals("S") == []
    assert client("2026-06-01T08:03:01+09:00").last_fetched_at("S") == "2026-06-01T08:00:00+09:00"
    assert CachedArrivalClient(repo).fetch_arrivals("S") == [arrival]


def test_arrival_time_counts_down_since_fetch():
    """조회한 뒤 흐른 시간을 빼서 낸다 — 45초 전에 '3분'이던 차는 2분 15초다. 막 도착할 차는 0으로 두고,
    도착 시각이 1분 넘게 지난 차는 떠난 것으로 보고 뺀다. '시간 모름'(-1)은 그대로 둔다."""
    repo = _repo()
    for stop, seconds in (("A", 180), ("B", 20), ("C", -1)):
        repo.upsert(stop, [asdict(Arrival("R1", "명촌", "1", seconds))], "2026-06-01T08:00:00+09:00")

    def left(stop, now):
        client = CachedArrivalClient(repo, max_age_seconds=180, clock=_At(now))
        return [a.arrival_time for a in client.fetch_arrivals(stop)]

    assert left("A", "2026-06-01T08:00:45+09:00") == [135]
    assert left("B", "2026-06-01T08:00:45+09:00") == [0]
    assert left("B", "2026-06-01T08:01:21+09:00") == []
    assert left("C", "2026-06-01T08:00:45+09:00") == [-1]


def test_molit_snapshot_is_served_longer():
    """국토부로 채운 정류장은 갱신이 드물어 5분까지 보인다. 울산 정보는 3분이 지나면 숨는다."""
    repo = _repo()
    repo.upsert("U", [asdict(Arrival("R1", "명촌", "1", 900))], "2026-06-01T08:00:00+09:00")
    repo.upsert("M", [asdict(Arrival("R1", "3개 정류장 전", "1", 900, source="molit"))],
                "2026-06-01T08:00:00+09:00")

    def count(stop, now):
        return len(CachedArrivalClient(repo, max_age_seconds=180, clock=_At(now)).fetch_arrivals(stop))

    assert (count("U", "2026-06-01T08:04:00+09:00"), count("M", "2026-06-01T08:04:00+09:00")) == (0, 1)
    assert count("M", "2026-06-01T08:05:01+09:00") == 0
