"""요일별 KTX 연계표 배선 — 로컬 파일(철도 시간표·513 시간표·구간 소요 프로필)만 읽어 표를 만든다.

공개 화면(/ktx)과 CLI ``bushexa ktx-connections`` 가 같이 쓴다. 외부 API 를 부르지 않는다(ADR-010).
"""
from __future__ import annotations

import datetime

from bushexa.data.constants import (
    JINMOK_TRUNKS,
    KTX_CONNECT_DESTS,
    KTX_LEG_SPREAD_LEGS,
    KTX_LEG_SPREAD_MIN_N,
    KTX_IN_513_ORIGIN,
    KTX_OUT_513_ORIGIN,
    RAIL_ULSAN,
    VIA_STATION_CLASSES,
    VIA_STATION_ROUTES,
    serves_unist,
)
from bushexa.domain.ktx_connect import (
    BusStatus,
    ConnectTable,
    Transfers,
    bus_statuses,
    build_inbound,
    build_outbound,
    excluded_buses,
    feeder_entries,
    reference_date,
    trunk_entries,
)
from bushexa.services.board_support import timetable_provider_for
from bushexa.services.leg_profile import default_profile_path, load_profile
from bushexa.services.rail_timetable import (
    default_rail_path,
    load_rail_store,
    pair_key,
    trains_on,
)
from bushexa.time_utils import get_weekday


def rail_pair(direction: str, dest: str) -> tuple[str, str]:
    """(출발역, 도착역) — 가는 편은 울산역 출발, 오는 편은 울산역 도착."""
    other = KTX_CONNECT_DESTS[dest]
    return (RAIL_ULSAN, other) if direction == "out" else (other, RAIL_ULSAN)


def _stored_dates(store: dict, dep_id: str, arr_id: str) -> list[datetime.date]:
    pairs = (store.get("trains") or {}).get("pairs") or {}
    out = []
    for ds in ((pairs.get(pair_key(dep_id, arr_id)) or {}).get("dates") or {}):
        try:
            out.append(datetime.date.fromisoformat(ds))
        except ValueError:
            continue
    return out


def _same_kind_days(store: dict, dep_id: str, arr_id: str, ref: datetime.date, day: int,
                    holiday_set: set[str]) -> list[dict]:
    """기준일이 아닌, 요일구분이 같은 저장 날짜 항목들(가까운 날짜 먼저)."""
    others = sorted((d for d in _stored_dates(store, dep_id, arr_id)
                     if d != ref and get_weekday(d, holiday_set) == day), key=lambda d: abs((d - ref).days))
    return [e for e in (trains_on(store, dep_id, arr_id, d) for d in others) if e]


def borrow_stops(train_day: dict, others: list[dict]) -> dict:
    """정차역을 모르는 열차에 같은 요일구분 다른 날짜의 같은 번호·같은 시각 열차 정차역을 빌려 준다.

    KTX 는 같은 요일구분이면 편성·정차가 거의 같다. 번호와 출발·도착 시각(HH:MM)이 모두 같을 때만
    빌린다. 원본 dict 는 바꾸지 않는다.
    """
    def key(t):
        return (str(t.get("no", "")), str(t.get("dep", ""))[11:16], str(t.get("arr", ""))[11:16])
    pool: dict[tuple, list] = {}
    for entry in others:
        for t in entry.get("trains") or []:
            if isinstance(t, dict) and t.get("stops") is not None:
                pool.setdefault(key(t), t["stops"])
    trains = []
    for t in train_day.get("trains") or []:
        if isinstance(t, dict) and t.get("stops") is None and key(t) in pool:
            t = {**t, "stops": pool[key(t)]}
        trains.append(t)
    return {**train_day, "trains": trains}


def _bus_times(provider, busno: str, day: int, key: str) -> list[str]:
    """``provider`` 로 읽은 시각 목록. 시간표에 그 키가 없으면 KeyError.

    ``get_timetable`` 은 없는 키를 첫 단어로 대신 읽는다("덕하 (양우내안애행)" → "덕하"). 본선 시각을 변형 편의
    것으로 세지 않도록, 첫 단어 키와 같은 목록이 나오면 키가 없는 것으로 본다.
    """
    times = list(provider(busno, day, key))
    base = key.split()[0]
    if base != key and times and times == list(provider(busno, day, base)):
        raise KeyError(key)
    return times


def jinmok_timetables(provider, day: int, direction: str) -> tuple[dict, list[str]]:
    """② 안의 시간표 {(번호, 키): 시각 목록}(환승 상대 + 환승 버스)과 오류 문구. 없는 키는 싣지 않는다."""
    timetables: dict = {}
    errors: list[str] = []
    for busno, key, *_legs in (*trunk_entries(direction), *feeder_entries(direction)):
        try:
            timetables[(busno, key)] = _bus_times(provider, busno, day, key)
        except (FileNotFoundError, KeyError) as exc:
            errors.append(f"{busno} {key} 시간표 없음: {exc}")
    return timetables, errors


def jinmok_bus_statuses(config, today: datetime.date, holiday_set: set[str], profile: dict | None,
                        day: int, direction: str) -> tuple[BusStatus, ...]:
    """열차 시간표 없이 ② 안의 버스 상태만 — 관리자 화면용."""
    timetables, _errors = jinmok_timetables(
        timetable_provider_for(config, today, holiday_set), day, direction)
    return bus_statuses(direction, timetables, profile, day)


def excluded_text(statuses, state: str) -> str:
    """``state`` 인 버스의 한국어 나열(CLI·관리자 화면). 일부 편만이면 기점을 함께 적는다. 없으면 ""."""
    return ", ".join(busno if not keys else f"{busno}({'·'.join(keys)} 출발 편만)"
                     for busno, keys in excluded_buses(statuses, state))


def build_connect_table(config, today: datetime.date, holiday_set: set[str], *,
                        direction: str, dest: str, day: int,
                        transfers: Transfers | None = None,
                        ) -> tuple[ConnectTable, list[str], dict | None]:
    """(표, 오류 문구 목록(시간표 파일 없음 등), 구간 소요 프로필 — 출처·기간 표시용)."""
    errors: list[str] = []
    store = load_rail_store(default_rail_path(config.data_dir))
    dep_id, arr_id = rail_pair(direction, dest)
    ref = reference_date(today, day, holiday_set, _stored_dates(store, dep_id, arr_id))
    train_day = trains_on(store, dep_id, arr_id, ref) if ref else None
    if train_day:
        train_day = borrow_stops(train_day, _same_kind_days(store, dep_id, arr_id, ref, day, holiday_set))

    # 버스 시간표도 기준일의 것(특별편 지정일이면 그 편성)을 쓴다. 기준일이 없으면 오늘 기준 provider.
    provider = timetable_provider_for(config, ref or today, holiday_set)
    origin = KTX_OUT_513_ORIGIN if direction == "out" else KTX_IN_513_ORIGIN
    try:
        bus_times = list(provider("513", day, origin))
    except (FileNotFoundError, KeyError) as exc:
        errors.append(f"513 {origin} 시간표 없음: {exc}")
        bus_times = []

    # ② 진목회관 환승 안의 시간표. 없는 노선은 그 안에서 빠지고 표의 버스 상태에 남는다.
    timetables, missing = jinmok_timetables(provider, day, direction)
    errors += missing

    profile = load_profile(default_profile_path(config.data_dir))
    build = build_outbound if direction == "out" else build_inbound
    table = build(day, ref, dest=dest, train_day=train_day, bus_times=bus_times, profile=profile,
                  pair=(dep_id, arr_id), timetables=timetables, transfers=transfers)
    return table, errors, profile


def _via_directions() -> list[tuple[str, str, str]]:
    """UNIST 정류장에 서는 울산역 경유 방향 [(번호, 방면, 시간표 키)].

    순환 노선(413·543)은 BIS 방향이 하나뿐이라 운행편(``VIA_STATION_CLASSES``)의 UNIST 여부로 가른다.
    """
    out: list[tuple[str, str, str]] = []
    for busno, label, key, stops in VIA_STATION_ROUTES.values():
        if busno in VIA_STATION_CLASSES:
            out += [(busno, toward, k) for _cls, k, toward, unist in VIA_STATION_CLASSES[busno] if unist]
        elif serves_unist(stops):
            out.append((busno, label, key))
    return out


def build_via_buses(config, today: datetime.date, holiday_set: set[str], day: int) -> list[dict]:
    """울산역을 지나는 다른 버스 가운데 UNIST 에 서는 방향의 시간표(기점 시각) — 화면 하단 참고 구역용.

    [{busno, loop, legs: [{key, label, times}]}] 를 번호순으로 돌려준다(label 은 방면). 파일이 없거나 키가 없는
    방향은 times=[] 로 두어 화면이 '시간표 없음'을 보이게 한다(빈 결과로 오류를 숨기지 않는다).
    시각은 모두 기점(key) 출발 시각이며 UNIST·진목회관·울산역 통과 시각이 아니다.
    """
    provider = timetable_provider_for(config, today, holiday_set)
    by_bus: dict[str, list[dict]] = {}
    for busno, label, key in _via_directions():
        try:
            times = _bus_times(provider, busno, day, key)
        except (FileNotFoundError, KeyError):
            times = []
        by_bus.setdefault(busno, []).append({"key": key, "label": label, "times": times})
    return [{"busno": b, "loop": b in VIA_STATION_CLASSES, "legs": legs}
            for b, legs in sorted(by_bus.items())]


def _spread_legs() -> tuple[str, ...]:
    """분포 표의 구간: ``KTX_LEG_SPREAD_LEGS`` + 환승 상대의 울산역 ↔ 진목회관 구간."""
    legs = list(KTX_LEG_SPREAD_LEGS)
    for _busno, outs, ins in JINMOK_TRUNKS:
        legs += [leg for _key, _origin, leg in ins + outs]
    return tuple(dict.fromkeys(legs))


def leg_spread_rows(profile: dict | None, day: int) -> list[dict]:
    """구간 소요 분포 표(분): 가장 빠른(min)·중앙값(p50)·가장 늦은(max)과 표본 수(n), 하위·상위 10% 지점(p10·p90).

    프로필에 min·max 가 없으면(옛 프로필) 그 칸만 None 으로 두어 화면이 '–' 를 보이게 한다. 해당 요일 표본이 없는 구간은 뺀다.
    표본이 KTX_LEG_SPREAD_MIN_N 미만이면 few=True — 화면은 중앙값과 표본 수만 보인다(#21 표기 규칙).
    """
    rows: list[dict] = []
    for name in _spread_legs():
        leg = ((profile or {}).get("legs") or {}).get(name) or {}
        s = ((leg.get("by_day") or {}).get(str(day)) or {}).get("all")
        if not s:
            continue
        rows.append({"key": name, "n": s.get("n"), "min": s.get("min"), "p10": s.get("p10"),
                     "p50": s.get("p50"), "p90": s.get("p90"), "max": s.get("max"),
                     "few": (s.get("n") or 0) < KTX_LEG_SPREAD_MIN_N})
    return rows
