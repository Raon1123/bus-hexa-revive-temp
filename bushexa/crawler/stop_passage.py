"""정류장 통과 판정기 — 도착정보 응답 열 → 통과 사건(명세 docs/busan-routes/04 §3.0). 시계·IO 없음.

규칙
- 열쇠는 (정류장, route_id, 차량)이다. **성공한** 응답 ``PASSAGE_MISSES`` 번 연속으로 안 보이고, 마지막
  관측에서 남은 정류장 수가 ``PASSAGE_MAX_STOPS_LEFT`` 이하였으면 통과. 시각은 처음 안 보인 응답의 시각이다.
- 실패한 호출은 ``observe`` 에 넣지 않는다(호출자 책임). 성공 응답이 ``PASSAGE_MAX_GAP_SECONDS`` 보다 오래
  끊기면 그 정류장의 상태를 버리고 통과를 만들지 않는다.
- 같은 (정류장, route_id, 차량)은 ``PASSAGE_DEDUPE_SECONDS`` 안에 다시 적지 않는다.

상태는 인스턴스에만 있다. 재시작하면 처음 관측 정보(first_seen_at·first_stops_left)가 사라진다.
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Iterable

from bushexa.data.constants import (
    PASSAGE_DEDUPE_SECONDS,
    PASSAGE_MAX_GAP_SECONDS,
    PASSAGE_MAX_STOPS_LEFT,
    PASSAGE_MISSES,
)


@dataclass(frozen=True)
class StopPassage:
    """한 차가 한 정류장을 지난 사건."""
    passed_at: datetime.datetime
    stop_id: str
    route_id: str
    route_name: str | None
    vehicle_number: str
    first_seen_at: datetime.datetime      # 이 정류장 응답에 처음 나타난 때
    first_stops_left: int | None          # 그때 남은 정류장 수


@dataclass
class _Track:
    route_name: str | None
    first_seen_at: datetime.datetime
    first_stops_left: int | None
    last_stops_left: int | None
    missing_since: datetime.datetime | None = None
    misses: int = 0


class StopPassageDetector:
    def __init__(self, *, max_stops_left: int = PASSAGE_MAX_STOPS_LEFT, misses: int = PASSAGE_MISSES,
                 max_gap_seconds: float = PASSAGE_MAX_GAP_SECONDS,
                 dedupe_seconds: float = PASSAGE_DEDUPE_SECONDS):
        self.max_stops_left = max_stops_left
        self.misses = misses
        self.max_gap_seconds = max_gap_seconds
        self.dedupe_seconds = dedupe_seconds
        self._last_ok: dict[str, datetime.datetime] = {}
        self._tracks: dict[str, dict[tuple[str, str], _Track]] = {}
        # 중복 억제 기억은 정류장 상태를 버려도 남는다.
        self._emitted: dict[tuple[str, str, str], datetime.datetime] = {}

    def observe(self, stop_id: str, arrivals: Iterable, at: datetime.datetime) -> list[StopPassage]:
        """정류장 하나의 성공한 응답(``Arrival`` 목록, 빈 목록도 정상)을 반영하고 새 통과 사건을 돌려준다."""
        last = self._last_ok.get(stop_id)
        if last is not None and (at - last).total_seconds() > self.max_gap_seconds:
            self._tracks.pop(stop_id, None)
        self._last_ok[stop_id] = at
        tracks = self._tracks.setdefault(stop_id, {})

        seen = set()
        for arr in arrivals:
            if not arr.route_id or not arr.vehicle_no:
                continue
            key = (arr.route_id, arr.vehicle_no)
            seen.add(key)
            track = tracks.get(key)
            if track is None:
                tracks[key] = _Track(arr.route_name, at, arr.stops_left, arr.stops_left)
            else:
                track.last_stops_left = arr.stops_left
                track.missing_since, track.misses = None, 0   # 한 번 깜박인 것

        out: list[StopPassage] = []
        for key in [k for k in tracks if k not in seen]:
            track = tracks[key]
            track.misses += 1
            if track.missing_since is None:
                track.missing_since = at
            if track.misses < self.misses:
                continue
            del tracks[key]
            if track.last_stops_left is None or track.last_stops_left > self.max_stops_left:
                continue
            route_id, vehicle = key
            emitted = (stop_id, route_id, vehicle)
            prev = self._emitted.get(emitted)
            if prev is not None and (track.missing_since - prev).total_seconds() < self.dedupe_seconds:
                continue
            self._emitted[emitted] = track.missing_since
            out.append(StopPassage(track.missing_since, stop_id, route_id, track.route_name, vehicle,
                                   track.first_seen_at, track.first_stops_left))
        return out
