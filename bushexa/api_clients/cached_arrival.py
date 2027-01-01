"""cache 기반 도착정보 클라이언트 — 화면 서빙 경로 전용 (ADR-010 정합).

배경: 화면(`board`/`stops`/`unist_board`)이 ``UlsanBisClient``를 직접 만들어 매 요청·매 HTMX
폴링마다 느린 울산 API를 라이브 호출하던 문제를 바로잡는다. ADR-010이 의도한 대로, 화면은
arrival poller가 ``bus_arrival_cache``에 백업해 둔 스냅샷만 읽는다.

이 어댑터는 ``UlsanBisClient.fetch_arrivals(stop_id) -> list[Arrival]``과 동일한 인터페이스를
제공하는 **드롭인 대체재**다. 도메인(`get_board_data` 등)은 client 주입형이므로 시그니처 변경
없이 이 객체를 넘기기만 하면 된다. 네트워크 호출이 없어 화면 응답이 빠르다.
"""
from __future__ import annotations

import datetime
import logging
from dataclasses import fields, replace

from bushexa.api_clients.ulsan_bis import Arrival
from bushexa.data.constants import ARRIVAL_SOURCE_MOLIT, MOLIT_ARRIVAL_MAX_AGE_SECONDS
from bushexa.db.repo_arrival import BusArrivalRepo
from bushexa.time_utils import KST, Clock, KSTClock

logger = logging.getLogger("bushexa.api_clients.cached_arrival")

# Arrival 재구성 시 허용할 필드명(payload에 잉여 키가 섞여도 안전하게 필터).
_ARRIVAL_FIELDS = {f.name for f in fields(Arrival)}
# 조회 뒤 흐른 시간을 뺐을 때 도착 시각이 이만큼 지난 차는 이미 떠난 것으로 보고 내지 않는다.
_GONE_AFTER_SECONDS = 60


class CachedArrivalClient:
    """``BusArrivalRepo``의 백업본을 읽어 ``Arrival`` 목록을 돌려주는 클라이언트.

    poller가 ``[asdict(a) for a in arrivals]`` 형태로 저장하므로, payload의 dict를 그대로
    ``Arrival``로 복원한다. cache 미스(아직 폴링 전/해당 정류장 없음)는 ``[]``로 처리한다 —
    라이브 클라이언트가 오류 시 ``[]``을 반환하던 것과 동일한 graceful 동작(ADR-013).

    ``max_age_seconds`` 를 주면 그보다 오래된 스냅샷은 '지금 도착정보'로 내지 않는다(``[]``). poller 는 호출이
    실패하면 캐시를 덮지 않으므로, 이 제한이 없으면 장애 동안 지난 도착정보가 지금 것처럼 보인다.
    국토부 스냅샷(예비 출처)은 드물게 갱신되므로 ``MOLIT_ARRIVAL_MAX_AGE_SECONDS`` 까지 낸다.

    같은 때 ``arrival_time`` 에서 조회 뒤 흐른 시간을 뺀다. 화면은 이 값을 '지금부터 남은 시간'으로 쓴다.
    """

    def __init__(self, repo: BusArrivalRepo, *, max_age_seconds: float | None = None,
                 clock: Clock | None = None):
        self._repo = repo
        self._max_age = max_age_seconds
        self._clock = clock or KSTClock()

    def _age(self, stop_id: str, fetched_at: str) -> float | None:
        """스냅샷이 몇 초 전 것인지. 시각을 읽을 수 없으면 None."""
        try:
            at = datetime.datetime.fromisoformat(fetched_at)
        except (TypeError, ValueError):
            logger.warning("cache fetched_at 형식 오류 stop=%s: %r", stop_id, fetched_at)
            return None
        if at.tzinfo is None:
            at = at.replace(tzinfo=KST)
        return (self._clock.now() - at).total_seconds()

    def fetch_arrivals(self, stop_id: str, *, page: int = 1, rows: int = 50) -> list[Arrival]:
        # page/rows는 라이브 클라와 시그니처 호환을 위해 받되, cache는 전체 스냅샷이라 무시.
        snapshot = self._repo.get(stop_id)
        if snapshot is None or not snapshot.payload:
            return []
        elapsed = 0
        if self._max_age is not None:
            age = self._age(stop_id, snapshot.fetched_at)
            max_age = self._max_age
            if any(isinstance(i, dict) and i.get("source") == ARRIVAL_SOURCE_MOLIT for i in snapshot.payload):
                max_age = max(max_age, MOLIT_ARRIVAL_MAX_AGE_SECONDS)
            if age is None or age > max_age:
                return []
            elapsed = max(0, int(age))
        out: list[Arrival] = []
        for item in snapshot.payload:
            try:
                out.append(Arrival(**{k: v for k, v in item.items() if k in _ARRIVAL_FIELDS}))
            except (TypeError, AttributeError) as exc:
                logger.warning("cache payload 항목 복원 실패 stop=%s: %s", stop_id, exc)
        return [a for a in (self._remaining(a, elapsed) for a in out) if a is not None]

    @staticmethod
    def _remaining(arrival: Arrival, elapsed: int) -> Arrival | None:
        if not elapsed or arrival.arrival_time < 0:   # 음수는 '시간 모름'
            return arrival
        left = arrival.arrival_time - elapsed
        return None if left < -_GONE_AFTER_SECONDS else replace(arrival, arrival_time=max(0, left))

    def last_fetched_at(self, stop_id: str) -> str | None:
        """해당 정류장 백업본의 신선도(ISO8601 KST). 없으면 None — staleness 표시용."""
        snapshot = self._repo.get(stop_id)
        return snapshot.fetched_at if snapshot else None
