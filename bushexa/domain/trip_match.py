"""편 맞추기 — 통과 기록의 차가 시간표의 몇 시 출발 차인가(명세 docs/busan-routes/04 §3.0). 순수 함수.

기점에는 차량 정보가 나오지 않으므로 **기점 다음 정류장의 통과**(``PASSAGE_AUX_STOPS``)와 뒤 정류장 통과 시각으로
기점 출발을 역산하고 가장 가까운 시간표 편에 맞춘다. 그 통과를 놓친 운행만 도착정보에서 **가장 먼저 본
관측**(first_seen_at, first_stops_left)으로 대신한다 — 위치 표시는 낡을 수 있고 통과는 그렇지 않다.

- 남은 정류장 수가 0 이면 차는 바로 앞 정류장에 있다(실측). 관측 때 차의 순번 = 정류장 순번 - 1 - 남은 수.
- 기준 자리의 순번이 기점~진목회관 구간의 ``KTX_TRIP_MIN_FRACTION``(75%) 이상 앞일 때만 쓴다.
- 가장 가까운 편과의 차이가 다음 편과의 차이의 절반을 넘으면 애매해서 버린다. 편이 하나뿐인 시간표(구언양
  04:50)는 이 규칙이 걸리지 않으므로 ``KTX_TRIP_MAX_DIFF_MIN`` 보다 먼 것도 버린다.
- 고른 편의 출발이 첫 관측보다 ``KTX_TRIP_MAX_WAIT_MIN`` 분 넘게 늦으면 버린다(도착정보의 낡은 위치). 그만큼
  늦은 것은 허용한다 — 순번 1 에서는 출발 전 대기가 보이고, 앞 순번에서도 조발한 차가 있다. 순번 2 이상은
  '출발이 첫 관측 이전'으로 더 좁히면 과거 기록에서 맞은 짝이 많이 버려진다(753: 맞던 723건 중 40건). 버릴 때
  같은 역산의 다른 편으로 바꿔 맞추지 않는다(그 운행의 다른 통과 기록으로는 다시 역산한다).
- 도착정보가 변형 편을 본선 route_id 로 줄 수 있어(``PASSAGE_ROUTE_ALIASES``) 허용된 시간표 키를 모두
  후보로 놓고 같은 규칙으로 고른다. 후보마다 정류장 순번이 달라 역산 시각도 따로 낸다.
- 한 번 맞춘 편은 같은 운행의 모든 통과 기록에 이어 쓴다(순환 413·543 의 오는 편).
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Callable, Iterable

from bushexa.data.constants import (
    JINMOK_STOP_IDS,
    KTX_LEG_MAX_MIN,
    KTX_TRIP_MAX_DIFF_MIN,
    KTX_TRIP_MAX_WAIT_MIN,
    KTX_TRIP_MIN_FRACTION,
    PASSAGE_ROUTE_ALIASES,
    PASSAGE_TRIP_ROUTES,
)
from bushexa.domain.rail_match import service_minutes

#: 운행일 경계(시). 새벽 03시 전 출발은 전날 시간표에 있다(rail_match 와 같은 규칙).
_SERVICE_DAY_START = datetime.timedelta(hours=3)

#: (버스번호, 시간표 키, 운행일) → ["HH:MM", …]
Departures = Callable[[str, str, datetime.date], list]


@dataclass(frozen=True)
class MatchedRun:
    busno: str
    key: str                          # 시간표 키(기점·운행편)
    departure: datetime.datetime      # 시간표의 기점 출발
    passages: tuple                   # 그 운행의 통과 기록(시각순)


def estimate_departure(passed_at: datetime.datetime, ord_target: int, first_seen_at: datetime.datetime,
                       first_position: int) -> datetime.datetime:
    """순번 ``first_position`` 에서 본 때와 순번 ``ord_target`` 을 지난 때로 순번 1(기점) 출발을 잇는다."""
    ride = (passed_at - first_seen_at) * ((ord_target - 1) / (ord_target - first_position))
    return passed_at - ride


def departure_datetimes(times: Iterable[str], day: datetime.date) -> list[datetime.datetime]:
    base = datetime.datetime.combine(day, datetime.time())
    return [base + datetime.timedelta(minutes=service_minutes(f"{t}:00")) for t in times]


def pick_departure(candidates, *, max_diff_minutes: float = KTX_TRIP_MAX_DIFF_MIN):
    """``[(표지, 역산 출발, [편 출발 datetime, …]), …]`` → ``(표지, 편 출발)``. 애매하거나 멀면 None.

    후보를 가리지 않고 모든 편 가운데 가장 가까운 것과 그다음을 비교한다.
    """
    found = sorted(((abs((dep - est).total_seconds()) / 60, str(label), dep, label)
                    for label, est, departures in candidates for dep in departures), key=lambda x: x[:3])
    if not found or found[0][0] > max_diff_minutes:
        return None
    if len(found) > 1 and found[0][0] * 2 > found[1][0]:
        return None
    return found[0][3], found[0][2]


def split_runs(passages: Iterable, trip_routes: dict = PASSAGE_TRIP_ROUTES,
               max_gap_minutes: float = KTX_LEG_MAX_MIN) -> list[list]:
    """(route_id, 차량)의 통과 기록을 운행 단위로 나눈다 — 순번이 늘지 않거나 오래 끊기면 새 운행."""
    by_vehicle: dict[tuple, list] = {}
    for p in passages:
        route = trip_routes.get(p.route_id)
        if route and p.stop_id in route[3]:
            by_vehicle.setdefault((p.route_id, p.vehicle), []).append(p)
    runs = []
    for (route_id, _vehicle), seq in by_vehicle.items():
        ords = trip_routes[route_id][3]
        seq.sort(key=lambda p: p.at)
        run = [seq[0]]
        for p in seq[1:]:
            if ords[p.stop_id] <= ords[run[-1].stop_id] or (p.at - run[-1].at).total_seconds() > max_gap_minutes * 60:
                runs.append(run)
                run = []
            run.append(p)
        runs.append(run)
    return runs


def _far_enough(position: int, jinmok: int, min_fraction: float) -> bool:
    return (jinmok - position) / (jinmok - 1) >= min_fraction


def match_run(run: list, departures_for: Departures, *, trip_routes: dict = PASSAGE_TRIP_ROUTES,
              aliases: dict = PASSAGE_ROUTE_ALIASES, min_fraction: float = KTX_TRIP_MIN_FRACTION,
              max_diff_minutes: float = KTX_TRIP_MAX_DIFF_MIN) -> MatchedRun | None:
    """운행 하나 → 시간표 편. 진목회관 통과를 먼저, 안 되면 다른 통과 기록으로 역산한다."""
    route_id = run[0].route_id
    routes = [trip_routes[r] for r in (route_id, *aliases.get(route_id, ()))
              if r in trip_routes and all(p.stop_id in trip_routes[r][3] for p in run)]
    targets = sorted(run, key=lambda p: (p.stop_id not in JINMOK_STOP_IDS, p.at))
    for target in targets:
        candidates, observed = [], {}
        for busno, key, _origin, ords in routes:
            ord_target = ords[target.stop_id]
            jinmok = min((ords[s] for s in JINMOK_STOP_IDS if s in ords), default=ord_target)
            passed = [(p.at, ords[p.stop_id]) for p in run if p.at < target.at and ords[p.stop_id] < ord_target
                      and _far_enough(ords[p.stop_id], jinmok, min_fraction)]
            seen = []
            for p in run:
                if p.first_seen_at is None or p.first_stops_left is None or p.first_seen_at >= target.at:
                    continue
                position = ords[p.stop_id] - 1 - p.first_stops_left
                if 1 <= position < ord_target:      # 1 보다 앞은 앞 바퀴에서 본 것이다
                    seen.append((p.first_seen_at, position))
            if not (passed or seen):
                continue
            first_seen_at, position = min(passed or seen)      # 기점 다음 통과가 있으면 그것이 우선
            if not _far_enough(position, jinmok, min_fraction):
                continue
            est = estimate_departure(target.at, ord_target, first_seen_at, position)
            day = (est - _SERVICE_DAY_START).date()
            observed[(busno, key)] = first_seen_at
            candidates.append(((busno, key), est, departure_datetimes(departures_for(busno, key, day), day)))
        picked = pick_departure(candidates, max_diff_minutes=max_diff_minutes)
        if picked:
            (busno, key), departure = picked
            if departure <= observed[(busno, key)] + datetime.timedelta(minutes=KTX_TRIP_MAX_WAIT_MIN):
                return MatchedRun(busno, key, departure, tuple(run))
    return None


def match_trips(passages: Iterable, departures_for: Departures, *, trip_routes: dict = PASSAGE_TRIP_ROUTES,
                aliases: dict = PASSAGE_ROUTE_ALIASES, min_fraction: float = KTX_TRIP_MIN_FRACTION,
                max_diff_minutes: float = KTX_TRIP_MAX_DIFF_MIN) -> list[MatchedRun]:
    """통과 기록(``at``·``stop_id``·``route_id``·``vehicle``·``first_seen_at``·``first_stops_left``) → 맞춘 운행."""
    out = []
    for run in split_runs(passages, trip_routes):
        matched = match_run(run, departures_for, trip_routes=trip_routes, aliases=aliases,
                            min_fraction=min_fraction, max_diff_minutes=max_diff_minutes)
        if matched:
            out.append(matched)
    return out
