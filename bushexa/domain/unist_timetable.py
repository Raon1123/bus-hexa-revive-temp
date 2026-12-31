"""W4 — 전체 시간표(/timetable) 도메인 서비스.

UNIST 가 기점인 노선의 출발 시각을 시(Hour)별로 묶는다(F08 §4.4). UNIST 가 기점이 아닌 노선(지금은 513)은
시간표에 다른 기점의 출발 시각만 있으므로 표에 섞지 않고 ``via_routes`` 로 따로 낸다(UNIST 통과는 예상 시각).
노선 번호로 나누지 않는다 — 기점 목록에 "UNIST" 가 있는지만 본다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, NotRequired, TypedDict

from bushexa.data.constants import (
    MAIN_VIA_STOPS, ROUTEID, VIA_UNIST_LEGS, WEEKDAY_STR, clean_stop_name,
)
from bushexa.data.timetable import get_busroute_info
from bushexa.domain.ktx_connect import leg_estimate
from bushexa.time_utils import Clock

ORIGIN = "UNIST"
UPCOMING_COUNT = 5
VIA_PASS_COUNT = 3


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

class DepartureEntry(TypedDict):
    minute: str    # "MM" 형식
    busno: str     # 예: "713"
    # 오늘 화면에서만: "past"(지난 시각) / "next"(그 노선의 다음 버스) / ""
    state: NotRequired[str]


class TimetableHourRow(TypedDict):
    hour: str                          # "HH" 형식
    departures: list[DepartureEntry]   # 해당 시(Hour)의 모든 출발 항목 (분 오름차순 정렬)
    state: NotRequired[str]            # 오늘 화면에서만: "past" / "now" / ""


@dataclass(frozen=True)
class RouteInfo:
    """표 머리글·범례에 쓰는 노선 설명."""
    dest: str                      # 종점 이름, 예: "명촌"
    via: tuple[str, ...] = ()      # 주요 경유지(constants.MAIN_VIA_STOPS)
    ended: bool = False            # 오늘 남은 출발이 없음


@dataclass(frozen=True)
class Upcoming:
    time: str       # "HH:MM"
    busno: str
    minutes: int    # 지금부터 남은 분


@dataclass(frozen=True)
class ViaPass:
    """UNIST 를 지나는 편 하나의 예상."""
    at: str         # UNIST 통과 예상 "HH:MM"
    departs: str    # 기점 출발 "HH:MM"


@dataclass(frozen=True)
class ViaRoute:
    """UNIST 가 기점이 아닌 노선의 한 방향."""
    busno: str
    origin: str
    dest: str
    via: tuple[str, ...]
    times: tuple[tuple[str, bool], ...]   # (기점 출발 "HH:MM", 지난 시각인지)
    ride_min: int | None = None           # 기점 → UNIST 소요(분, 5분 단위). 소요 자료가 없으면 None
    passes: tuple[ViaPass, ...] = ()      # 오늘 앞으로 UNIST 를 지날 편


@dataclass(frozen=True)
class FullTimetableSnapshot:
    current_time: str                       # "HH:MM"
    weekday_str: str                        # WEEKDAY_STR[weekday]
    selected_day: int                       # 0, 1, 2
    bus_legend: list[str]                   # 범례 버스번호 목록 (오름차순)
    timetable_rows: list[TimetableHourRow]  # 빈 리스트이면 데이터 없음
    is_empty: bool                          # timetable_rows가 빈 경우 True
    is_today: bool = False                  # True 면 지난 시각·다음 버스를 표시한다
    route_info: dict[str, RouteInfo] = field(default_factory=dict)
    upcoming: tuple[Upcoming, ...] = ()
    via_routes: tuple[ViaRoute, ...] = ()
    past_hours: tuple[str, str] | None = None   # 접을 수 있는 지난 시간대 (첫 시, 끝 시)


def _minute_of_day(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def _hhmm(minute: float) -> str:
    m = int(round(minute))
    return f"{m // 60 % 24:02d}:{m % 60:02d}"


def _dest(busno: str, origin: str) -> str:
    """ROUTEID 의 방면 라벨에서 종점 이름만. "명촌 (시내) 방면" → "명촌"."""
    for no, label, dep, _stops in ROUTEID.values():
        if (no, dep) == (busno, origin):
            return clean_stop_name(label).removesuffix("방면").strip()
    return ""


def _main_via(busno: str, dest: str) -> tuple[str, ...]:
    return MAIN_VIA_STOPS.get(busno, {}).get(dest, ())


def _via_route(busno: str, origin: str, times: list[str], weekday: int,
               now_min: int | None, leg_profile: dict | None) -> ViaRoute:
    dest = _dest(busno, origin)
    leg = VIA_UNIST_LEGS.get((busno, origin))
    rides = [leg_estimate(leg_profile, leg, weekday, _minute_of_day(t)) if leg else None
             for t in times]
    known = sorted(r.p50 for r in rides if r is not None)
    passes: list[ViaPass] = []
    if now_min is not None:
        for t, ride in zip(times, rides):
            if ride is None:
                continue
            at = _minute_of_day(t) + ride.p50
            if at >= now_min:
                passes.append(ViaPass(at=_hhmm(at), departs=t))
    return ViaRoute(
        busno=busno, origin=origin, dest=dest, via=_main_via(busno, dest),
        times=tuple((t, now_min is not None and _minute_of_day(t) < now_min) for t in times),
        ride_min=5 * round(known[len(known) // 2] / 5) if known else None,
        passes=tuple(passes[:VIA_PASS_COUNT]),
    )


# ---------------------------------------------------------------------------
# W4 public function
# ---------------------------------------------------------------------------

def get_full_timetable_data(
    weekday: int,
    clock: Clock,
    *,
    timetable_provider: Callable[[str, int, str], list[str]],
    is_today: bool = False,
    leg_profile: dict | None = None,
) -> FullTimetableSnapshot:
    """전체 시간표 페이지 데이터를 반환한다.

    Parameters
    ----------
    weekday : int
        요일 인덱스 (0=평일, 1=토, 2=일/공휴일). 0·1·2 범위 밖이면 0으로 보정.
    clock : Clock
        시각 공급자.
    timetable_provider :
        Callable[[busno, weekday, departure], list[str]].
    is_today :
        오늘 시간표를 보는 중이면 True. 지난 시각·다음 버스·다음 출발·UNIST 통과 예상을 채운다.
    leg_profile :
        구간 소요 프로필(ktx_leg_profile.json). 없으면 통과 예상을 비운다.

    시간표는 05~22시대뿐이고 자정을 넘는 편이 없다. 그래서 시각을 그날의 분으로만 비교한다.
    """
    if weekday not in (0, 1, 2):
        weekday = 0

    now = clock.now()
    now_min = now.hour * 60 + now.minute if is_today else None

    busnos, departure_dict = get_busroute_info()
    sorted_busnos = sorted(busnos, key=int)

    departures: list[tuple[int, str]] = []        # (그날의 분, 번호) — UNIST 출발만
    next_by_bus: dict[str, int] = {}
    route_info: dict[str, RouteInfo] = {}         # 실제로 행을 기여한 노선만(D7)
    via_routes: list[ViaRoute] = []

    for busno in sorted_busnos:
        origins = departure_dict.get(busno, [])
        for origin in ([ORIGIN] if ORIGIN in origins else origins):
            try:
                times = sorted(timetable_provider(busno, weekday, origin))
            except (FileNotFoundError, KeyError):
                continue
            if not times:
                continue
            if origin != ORIGIN:
                via_routes.append(_via_route(busno, origin, times, weekday, now_min, leg_profile))
                continue
            minutes = [_minute_of_day(t) for t in times]
            departures += [(m, busno) for m in minutes]
            if now_min is not None:
                left = [m for m in minutes if m >= now_min]
                if left:
                    next_by_bus[busno] = left[0]
            dest = _dest(busno, ORIGIN)
            route_info[busno] = RouteInfo(
                dest=dest, via=_main_via(busno, dest),
                ended=now_min is not None and busno not in next_by_bus,
            )

    departures.sort(key=lambda d: (d[0], int(d[1])))

    def dep_state(minute: int, busno: str) -> str:
        if now_min is None:
            return ""
        if minute < now_min:
            return "past"
        return "next" if next_by_bus.get(busno) == minute else ""

    rows: dict[int, list[DepartureEntry]] = {}
    for minute, busno in departures:
        rows.setdefault(minute // 60, []).append(DepartureEntry(
            minute=f"{minute % 60:02d}", busno=busno, state=dep_state(minute, busno)))

    def hour_state(hour: int) -> str:
        if now_min is None or hour > now.hour:
            return ""
        return "now" if hour == now.hour else "past"

    timetable_rows = [TimetableHourRow(hour=f"{h:02d}", departures=rows[h], state=hour_state(h))
                      for h in sorted(rows)]
    past = [r["hour"] for r in timetable_rows if r["state"] == "past"]

    return FullTimetableSnapshot(
        current_time=f"{now.hour:02d}:{now.minute:02d}",
        weekday_str=WEEKDAY_STR.get(weekday, str(weekday)),
        selected_day=weekday,
        bus_legend=list(route_info),
        timetable_rows=timetable_rows,
        is_empty=not timetable_rows,
        is_today=is_today,
        route_info=route_info,
        upcoming=tuple(
            Upcoming(time=_hhmm(m), busno=b, minutes=m - now_min)
            for m, b in departures if now_min is not None and m >= now_min
        )[:UPCOMING_COUNT],
        via_routes=tuple(via_routes),
        # 남은 시간대가 없으면(막차 뒤) 접지 않는다 — 접으면 빈 표가 된다.
        past_hours=(past[0], past[-1]) if past and len(past) < len(timetable_rows) else None,
    )
