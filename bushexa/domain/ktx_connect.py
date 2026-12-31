"""요일별 KTX 연계표(/ktx) — 열차마다 이어 타는 버스를 짝짓는다(순수 함수).

열차마다 두 안을 계산한다.

① 513 직행
- 가는 편(out): 울산역 출발 KTX(부산·서울·수서행)마다 "최소한 타야 하는 버스", 즉 울산역에
  열차 출발 ``transfers.station`` 분 전까지 닿는(예상) 가장 늦은 513.
  A = 덕하 출발(시간표) → B = UNIST(경유) 통과(예상) → C = 울산역(언양 방면) 도착(예상).
- 오는 편(in): 울산역 도착 KTX 마다 도착 ``transfers.station`` 분 뒤 이후 울산역(시내 방면)에
  오는(예상) 첫 513. A = 삼남 출발(시간표) → C = 울산역 → B = UNIST.

② 진목회관 환승 (진목회관이 고정점, 명세 04 §3.0)
- 울산역 쪽 버스(``JINMOK_TRUNKS``: 5001·523·318·314·327·413·543)와 UNIST 쪽 버스(``KTX_JINMOK_*_FEEDERS``)의
  진목회관 통과 예상 시각 목록을 각각 만들고(``trunk_passes``·``feeder_passes``) 진목회관에서 잇는다.
- 가는 편: UNIST → 진목회관(시내 방면) → 길 건너 ``transfers.jinmok`` 분 → 진목회관(UNIST 방면) → 울산역 → KTX.
  열차에 닿는 조합 가운데 UNIST 를 가장 늦게 떠나는 것. 같으면 울산역 환승 여유가 큰 쪽, 그다음 번호순.
- 오는 편: KTX → ``transfers.station`` 분 → 울산역 → 진목회관(시내 방면) → 길 건너 ``transfers.jinmok`` 분
  → 진목회관(UNIST 방면) → UNIST. UNIST 에 가장 먼저 닿는 조합. 같으면 진목회관 환승 여유가 큰 쪽,
  그다음 번호순.

두 안이 모두 없는 열차(첫차 전·막차 뒤)는 표에서 뺀다. 소요는 구간 소요 프로필(``services/leg_profile``,
요일구분·시간대별 중앙값)로 계산한다. ② 안의 구간은 요일구분과 평일의 표본이 모두 ``KTX_LEG_REAL_MIN_N``
미만이면 ``KTX_LEG_PROXIES`` 의 근사 구간을 이어 붙이고, 근사도 없으면 모르는 값이다. 그래서 계산에 못 넣은 버스는 ``BusStatus`` 로
남긴다(조용히 숨기지 않는다). 중앙값으로 짝짓되, 늦는 날(p90)·이른 날(p10)에 환승 최소 시간이 모자라는
짝은 ``tight`` 로 표시한다. 입력은 모두 주입한다 — 파일·API·DB 를 읽지 않는다.
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Iterable

from bushexa.data.constants import (
    JINMOK_TRUNKS,
    KTX_CONNECT_TRANSFER_MIN,
    KTX_JINMOK_IN_FEEDERS,
    KTX_JINMOK_OUT_FEEDERS,
    KTX_JINMOK_TRANSFER_MIN,
    KTX_LEG_PROXIES,
    KTX_LEG_REAL_MIN_N,
    RAIL_STATIONS,
    RAIL_STOP_CANDIDATES,
    RAIL_STRIP_LAYOUT,
)
from bushexa.domain.rail_match import service_minutes
from bushexa.time_utils import get_weekday

DAYS = (0, 1, 2)
DIRECTIONS = ("out", "in")
PASS = "レ"            # 통과(일본 시각표 관례)
OTHER_ROUTE = "‖"      # 다른 갈래로 달려 이 역을 지나지 않음(고속선 ↔ 수원 경유)

Timetables = dict  # {(버스번호, 시간표 키): ["HH:MM", ...]}


@dataclass(frozen=True)
class Transfers:
    """환승마다 지켜야 할 최소 시간(분). 기본 5분."""
    station: int = KTX_CONNECT_TRANSFER_MIN   # 울산역 버스 정류장 ↔ KTX
    jinmok: int = KTX_JINMOK_TRANSFER_MIN     # 진목회관 길 건너 버스 ↔ 버스


@dataclass(frozen=True)
class LegEstimate:
    p10: float
    p50: float
    p90: float


@dataclass(frozen=True)
class TransferOut:
    """가는 편 ② 안: UNIST → (환승 버스) → 진목회관 → (환승 상대 버스) → 울산역."""
    feeder_no: str          # UNIST 에서 타는 버스 번호
    unist_dep: str          # UNIST 출발(713·743·753·1413 은 시간표, 513 은 예상)
    jinmok_arr: str         # 진목회관(시내 방면) 도착(예상)
    trunk_no: str           # 진목회관에서 갈아타는 버스 번호
    bus_dep: str            # 그 버스의 진목회관(UNIST 방면) 통과(예상)
    station_at: str         # 그 버스의 울산역 도착(예상)
    margin_min: int         # 열차 출발 − 울산역 도착
    tight: bool
    proxied: bool           # 근사 구간으로 계산한 짝
    unist_min: float        # 비교용(UNIST 출발, 운행일 분)


@dataclass(frozen=True)
class TransferIn:
    """오는 편 ② 안: 울산역 → (환승 상대 버스) → 진목회관 → (환승 버스) → UNIST."""
    trunk_no: str           # 울산역에서 타는 버스 번호
    bus_dep: str            # 그 버스의 울산역 출발(5001 은 시간표, 나머지는 예상)
    wait_min: int           # 버스 출발 − 열차 도착
    jinmok_arr: str         # 진목회관(시내 방면) 도착(예상)
    feeder_no: str          # 진목회관(UNIST 방면)에서 타는 버스 번호
    feeder_dep: str         # 환승 버스 진목회관 통과(예상)
    unist_at: str           # UNIST 도착(예상)
    tight: bool
    proxied: bool
    unist_min: float


# 버스 상태: 계산에 넣음 / 근사 구간으로 넣음 / 구간 소요를 몰라 뺌 / 시간표가 없어 뺌
BUS_STATES = ("ok", "proxied", "no_profile", "no_timetable")


@dataclass(frozen=True)
class BusStatus:
    """진목회관 환승에 쓰는 버스의 (번호, 시간표 키)별 상태. 열차와 무관하다."""
    busno: str
    key: str                # 시간표 키(기점). 한 번호가 한 방향에 여럿일 수 있다(413·543 변형 편)
    side: str               # trunk(진목회관↔울산역) / feeder(UNIST↔진목회관)
    state: str              # BUS_STATES


def excluded_buses(statuses: Iterable[BusStatus], state: str) -> list[tuple[str, tuple[str, ...]]]:
    """``state`` 인 버스를 번호 단위로 모은다 — [(번호, 해당 시간표 키)] (번호순).

    그 번호의 (그날 운행하는) 키가 모두 ``state`` 면 키는 빈 튜플, 일부만이면 그 키들을 싣는다.
    """
    by_bus: dict[str, list[BusStatus]] = {}
    for s in statuses:
        by_bus.setdefault(s.busno, []).append(s)
    out = []
    for busno in sorted(by_bus, key=int):
        hit = tuple(s.key for s in by_bus[busno] if s.state == state)
        if hit:
            out.append((busno, () if len(hit) == len(by_bus[busno]) else hit))
    return out


@dataclass(frozen=True)
class OutboundRow:
    train_no: tuple[str, ...]   # 열차번호(중련이면 둘)
    train_dep: str          # 울산역 출발 "HH:MM"
    train_arr: str          # 부산·서울·수서 도착 "HH:MM"
    arr_next_day: bool
    grade: str
    origin_dep: str | None  # ① A: 513 덕하 출발(시간표). ① 안이 없으면 None
    unist_at: str | None    # ① B: UNIST(경유) 통과(예상)
    station_at: str | None  # ① C: 울산역 도착(예상)
    margin_min: int | None  # ① 열차 출발 − C
    tight: bool             # ① 늦는 날(p90)엔 여유가 최소 환승 시간 미만
    via: tuple[str, ...] = ()   # 중간역 칸(ConnectTable.stations 순서): "HH:MM" 도착 / レ / ‖ / ""(모름)
    alt: TransferOut | None = None
    best: str | None = None     # "513" / "transfer" — UNIST 를 더 늦게 떠나도 되는 안


@dataclass(frozen=True)
class InboundRow:
    train_no: tuple[str, ...]
    train_dep: str          # 부산·서울·수서 출발 "HH:MM"
    train_arr: str          # 울산역 도착 "HH:MM"
    arr_next_day: bool
    grade: str
    origin_dep: str | None  # ① A: 513 삼남 출발(시간표)
    station_at: str | None  # ① C: 울산역(시내 방면) 도착(예상)
    unist_at: str | None    # ① B: UNIST(경유) 도착(예상)
    wait_min: int | None    # ① C − 열차 도착
    tight: bool             # ① 일찍 오는 날(p10)엔 여유가 최소 환승 시간 미만
    via: tuple[str, ...] = ()
    alt: TransferIn | None = None
    best: str | None = None     # "513" / "transfer" — UNIST 에 먼저 닿는 안


@dataclass(frozen=True)
class ConnectTable:
    direction: str                          # out / in
    dest: str                               # busan / seoul / suseo
    day: int                                # 0 평일 / 1 토 / 2 일·공휴일
    ref_date: datetime.date | None          # 열차 시간표를 가져온 날짜
    rows: list = field(default_factory=list)
    skipped: int = 0                        # 이어 탈 버스가 없어 뺀 열차 수
    rail_state: str = "missing"             # ok / suspect / missing
    bus_state: str = "missing"              # ok / missing (513)
    profile_state: str = "missing"          # ok / missing
    transfer_min: int = KTX_CONNECT_TRANSFER_MIN   # = transfers.station (호환)
    stations: tuple[str, ...] = ()          # 중간역(운행 순서) — 없으면 직행 구간(울산↔부산)
    stops_unknown: int = 0                  # 정차역을 모르는 열차 수(조회 안 된 날짜·조회 실패)
    transfers: Transfers = field(default_factory=Transfers)
    alt_state: str = "missing"              # ok / missing (② 를 만들 버스가 양쪽에 있는가)
    alt_proxied: bool = False               # 표에 실린 ② 안에 근사 구간이 쓰였는가
    buses: tuple[BusStatus, ...] = ()       # ② 에 쓰는 버스의 상태(열차와 무관)


# ── 입력 정리 ────────────────────────────────────────────────────────────────

def _hhmm(minutes: float) -> str:
    m = int(round(minutes)) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


def _day_entry(profile: dict | None, leg: str, day: int) -> dict | None:
    try:
        by_day = profile["legs"][leg]["by_day"]
    except (KeyError, TypeError):
        return None
    return by_day.get(str(day)) or by_day.get("0")


def leg_estimate(profile: dict | None, leg: str, day: int, minute: float) -> LegEstimate | None:
    """``minute``(운행일 분)에 출발 정류장을 지나는 차의 구간 소요. 시간대 → 요일구분 전체 → 평일 순."""
    entry = _day_entry(profile, leg, day)
    if not entry:
        return None
    s = (entry.get("hours") or {}).get(str(int(minute // 60) % 24)) or entry.get("all")
    if not s:
        return None
    return LegEstimate(float(s["p10"]), float(s["p50"]), float(s["p90"]))


def leg_or_proxy(profile: dict | None, leg: str, day: int,
                 minute: float) -> tuple[LegEstimate | None, bool]:
    """실측 표본이 ``KTX_LEG_REAL_MIN_N`` 이상이면 그 구간, 아니면 근사 구간을 이어 붙인 값.

    실측은 요일구분 → 평일 순으로 찾는다(요일 표본이 1~19건 쌓였다고 평일 값을 버리지 않는다). 근사가 없는 구간은 표본이 모자라면 값 없음(None)이다. 근사에 쓰는 구간에도 같은 기준을 적용한다.
    반환: (소요, 근사 여부). 근사 구간은 앞 구간 중앙값만큼 시각을 옮겨 가며 더한다.
    """
    for d in (day, 0):
        entry = _day_entry(profile, leg, d)
        if entry and (entry.get("all") or {}).get("n", 0) >= KTX_LEG_REAL_MIN_N:
            return leg_estimate(profile, leg, d, minute), False
    parts = KTX_LEG_PROXIES.get(leg)
    if not parts:
        return None, False
    p10 = p50 = p90 = 0.0
    at = minute
    for part in parts:
        est, _ = leg_or_proxy(profile, part, day, at)
        if est is None:
            return None, True
        p10, p50, p90 = p10 + est.p10, p50 + est.p50, p90 + est.p90
        at += est.p50
    return LegEstimate(p10, p50, p90), True


def _minutes(times: Iterable[str]) -> list[float]:
    return sorted(service_minutes(f"{t}:00") for t in times)


def _train_no(value) -> str:
    """TAGO 열차번호("00069") → 표기("69"). 숫자가 아니면 그대로."""
    text = str(value or "").strip()
    return str(int(text)) if text.isdigit() else text


def _trains(day_entry: dict | None, ref_date: datetime.date | None,
            ) -> list[tuple[float, float, dict, tuple[str, ...]]]:
    """날짜 항목 → (출발 분, 도착 분, 원본, 열차번호들) — 기준일 자정부터의 분.

    중련(같은 출발·도착 시각에 번호 둘)은 한 편으로 합치고 번호를 모두 싣는다.
    """
    if not day_entry or not ref_date:
        return []
    merged: dict[tuple, list] = {}
    for t in day_entry.get("trains") or []:
        try:
            dep = datetime.datetime.fromisoformat(t["dep"])
            arr = datetime.datetime.fromisoformat(t["arr"])
        except (KeyError, ValueError, TypeError):
            continue
        slot = merged.setdefault((dep, arr), [t, []])
        no = _train_no(t.get("no"))
        if no and no not in slot[1]:
            slot[1].append(no)

    def rel(x: datetime.datetime) -> float:
        return (x.date() - ref_date).days * 1440 + x.hour * 60 + x.minute
    out = [(rel(dep), rel(arr), t, tuple(nos)) for (dep, arr), (t, nos) in merged.items()]
    out.sort(key=lambda x: x[0])
    return out


def station_layout(pair: tuple[str, str] | None) -> tuple[tuple[str, ...], tuple[frozenset, ...]]:
    """구간의 중간역 행(운행 순서)과 갈래별 역 집합.

    갈래가 있는 구간(서울행: 대전 뒤 고속선 / 수원 경유)은 줄기 → 갈래 순으로 늘어놓는다.
    반대 방향은 같은 배치를 뒤집어 쓴다.
    """
    if not pair or pair not in RAIL_STOP_CANDIDATES:
        return (), ()
    dep_id, arr_id = pair
    layout, reverse = RAIL_STRIP_LAYOUT.get(pair), False
    if layout is None and (arr_id, dep_id) in RAIL_STRIP_LAYOUT:
        layout, reverse = RAIL_STRIP_LAYOUT[(arr_id, dep_id)], True
    if layout is None:
        return tuple(RAIL_STATIONS.get(c, c) for c in RAIL_STOP_CANDIDATES[pair]), ()
    order = layout["trunk"] + [c for b in layout["branches"] for c in b]
    names = tuple(RAIL_STATIONS.get(c, c) for c in (order[::-1] if reverse else order))
    branches = tuple(frozenset(RAIL_STATIONS.get(c, c) for c in b) for b in layout["branches"])
    return names, branches


def via_cells(stops, names: tuple[str, ...], branches: tuple[frozenset, ...]) -> tuple[str, ...]:
    """열차의 ``stops``(``[{"name", "arr"}]`` 또는 None=모름) → 중간역 칸.

    선다 → 도착 "HH:MM", 같은 갈래를 지나며 서지 않는다 → ``PASS``, 다른 갈래 역 → ``OTHER_ROUTE``.
    갈래는 열차가 서는 역이 있는 갈래, 없으면 첫 갈래(고속선)로 본다. 모르면 빈 칸.
    """
    if stops is None:
        return ("",) * len(names)
    at = {s.get("name"): s.get("arr") for s in stops if isinstance(s, dict)}
    route = next((b for b in branches if any(n in at for n in b)), branches[0] if branches else None)
    out = []
    for n in names:
        if at.get(n):
            out.append(at[n])
        elif route is not None and any(n in b for b in branches) and n not in route:
            out.append(OTHER_ROUTE)
        else:
            out.append(PASS)
    return tuple(out)


def _profile_state(profile: dict | None) -> str:
    return "ok" if profile and profile.get("legs") else "missing"


def _rail_state(day_entry: dict | None) -> str:
    if not day_entry or not day_entry.get("trains"):
        return "missing"
    return "suspect" if day_entry.get("suspect") else "ok"


def reference_date(today: datetime.date, day: int, holiday_set: set[str],
                   available: Iterable[datetime.date]) -> datetime.date | None:
    """``available``(열차 시간표가 있는 날짜) 중 오늘 이후 요일구분이 ``day`` 인 첫 날."""
    for d in sorted(x for x in available if x >= today):
        if get_weekday(d, holiday_set) == day:
            return d
    return None



# ── ① 513 직행 ──────────────────────────────────────────────────────────────
# 513 구간은 근사가 없는 원래 표라 표본 수와 무관하게 저장된 값을 쓴다(``leg_estimate``).

@dataclass(frozen=True)
class _BusOut:
    a: float
    b: float
    c: float
    c_late: float        # 늦는 날(p90) 울산역 도착


def _outbound_buses(bus_times: list[str], profile: dict | None, day: int) -> list[_BusOut]:
    out = []
    for a in _minutes(bus_times):
        to_unist = leg_estimate(profile, "deokha_unist", day, a)
        if to_unist is None:
            continue
        b = a + to_unist.p50
        to_station = leg_estimate(profile, "unist_station", day, b)
        if to_station is None:
            continue
        c = b + to_station.p50
        direct = leg_estimate(profile, "deokha_station", day, a)
        late = a + direct.p90 if direct else b + (to_unist.p90 - to_unist.p50) + to_station.p90
        out.append(_BusOut(a, b, c, max(c, late)))
    return out


@dataclass(frozen=True)
class _BusIn:
    a: float
    c: float
    c_early: float       # 일찍 오는 날(p10) 울산역 도착
    b: float


def _inbound_buses(bus_times: list[str], profile: dict | None, day: int) -> list[_BusIn]:
    out = []
    for a in _minutes(bus_times):
        to_station = leg_estimate(profile, "samnam_station", day, a)
        if to_station is None:
            continue
        c = a + to_station.p50
        to_unist = leg_estimate(profile, "station_unist", day, c)
        if to_unist is None:
            continue
        out.append(_BusIn(a, c, a + to_station.p10, c + to_unist.p50))
    return out


# ── ② 진목회관 환승 ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class JinmokPass:
    """한 버스 편의 진목회관 통과(예상)와 반대쪽 끝(UNIST 또는 울산역) 시각. 운행일 분.

    ``jinmok``·``end`` 는 중앙값, ``*_early``·``*_late`` 는 p10·p90. ``end`` 는 가는 편이면 UNIST 출발(환승
    버스) 또는 울산역 도착(환승 상대), 오는 편이면 울산역 출발(환승 상대) 또는 UNIST 도착(환승 버스).
    """
    busno: str
    key: str
    jinmok: float
    jinmok_early: float
    jinmok_late: float
    end: float
    end_early: float
    end_late: float
    proxied: bool        # 근사 구간으로 계산 — 퍼짐(p10·p90)을 믿을 수 없어 빠듯 판정을 하지 않는다


def _reach(profile: dict | None, leg: str | None, day: int,
           a: float) -> tuple[float, float, float, bool] | None:
    """``a`` 에 떠난 차가 ``leg`` 끝에 닿는 (중앙값, p10, p90, 근사 여부). ``leg`` 가 None 이면 ``a`` 그대로."""
    if leg is None:
        return a, a, a, False
    est, proxied = leg_or_proxy(profile, leg, day, a)
    if est is None:
        return None
    return a + est.p50, a + est.p10, a + est.p90, proxied


def _collect(timetables: Timetables, side: str, entries, one) -> tuple[list[JinmokPass], list[BusStatus]]:
    """``entries``((번호, 시간표 키, 구간…))의 편마다 ``one`` 으로 통과를 만들고 (번호, 키)별 상태를 남긴다.

    시간표에 키가 없으면 no_timetable. 키는 있는데 편이 없으면(그날 운행 없음) 상태를 남기지 않는다.
    """
    passes: list[JinmokPass] = []
    statuses: list[BusStatus] = []
    for busno, key, *legs in entries:
        times = timetables.get((busno, key))
        if times is None:
            statuses.append(BusStatus(busno, key, side, "no_timetable"))
            continue
        if not times:
            continue
        made = [p for p in (one(busno, key, a, *legs) for a in _minutes(times)) if p is not None]
        passes += made
        state = "no_profile" if not made else "proxied" if any(p.proxied for p in made) else "ok"
        statuses.append(BusStatus(busno, key, side, state))
    return passes, statuses


def trunk_entries(direction: str) -> list[tuple]:
    """``JINMOK_TRUNKS`` 의 한 방향 — (번호, 시간표 키, 두 구간)."""
    return [(busno, *entry) for busno, outs, ins in JINMOK_TRUNKS
            for entry in (outs if direction == "out" else ins)]


def feeder_entries(direction: str) -> tuple[tuple, ...]:
    """환승 버스의 한 방향 — (번호, 시간표 키, 두 구간)."""
    return KTX_JINMOK_OUT_FEEDERS if direction == "out" else KTX_JINMOK_IN_FEEDERS


def trunk_passes(direction: str, timetables: Timetables, profile: dict | None,
                 day: int) -> tuple[list[JinmokPass], list[BusStatus]]:
    """울산역 쪽 버스의 진목회관 통과 목록과 상태."""
    def out_pass(busno, key, a, origin_leg, station_leg):
        """기점 → 진목회관(UNIST 방면) → 울산역."""
        to_j = _reach(profile, origin_leg, day, a)
        if to_j is None:
            return None
        j, j_early, j_late, px1 = to_j
        est, px2 = leg_or_proxy(profile, station_leg, day, j)
        if est is None:
            return None
        return JinmokPass(busno, key, j, j_early, j_late,
                          j + est.p50, j_early + est.p10, j_late + est.p90, px1 or px2)

    def in_pass(busno, key, a, origin_leg, jinmok_leg):
        """(기점 →) 울산역 → 진목회관(시내 방면)."""
        to_s = _reach(profile, origin_leg, day, a)
        if to_s is None:
            return None
        d, d_early, d_late, px1 = to_s
        est, px2 = leg_or_proxy(profile, jinmok_leg, day, d)
        if est is None:
            return None
        return JinmokPass(busno, key, d + est.p50, d_early + est.p10, d_late + est.p90,
                          d, d_early, d_late, px1 or px2)

    return _collect(timetables, "trunk", trunk_entries(direction),
                    out_pass if direction == "out" else in_pass)


def feeder_passes(direction: str, timetables: Timetables, profile: dict | None,
                  day: int) -> tuple[list[JinmokPass], list[BusStatus]]:
    """UNIST 쪽 버스의 진목회관 통과 목록과 상태."""
    def out_pass(busno, key, a, origin_leg, jinmok_leg):
        """(기점 →) UNIST → 진목회관(시내 방면)."""
        to_u = _reach(profile, origin_leg, day, a)
        if to_u is None:
            return None
        u, u_early, u_late, px1 = to_u
        ride, px2 = leg_or_proxy(profile, jinmok_leg, day, u)
        if ride is None:
            return None
        return JinmokPass(busno, key, u + ride.p50, u + ride.p10, u_late + ride.p90,
                          u, u_early, u_late, px1 or px2)

    def in_pass(busno, key, a, origin_leg, unist_leg):
        """기점 → 진목회관(UNIST 방면) → UNIST."""
        to_j = _reach(profile, origin_leg, day, a)
        if to_j is None:
            return None
        j, j_early, j_late, px1 = to_j
        ride, px2 = leg_or_proxy(profile, unist_leg, day, j)
        if ride is None:
            return None
        return JinmokPass(busno, key, j, j_early, j_late,
                          j + ride.p50, j_early + ride.p10, j_late + ride.p90, px1 or px2)

    return _collect(timetables, "feeder", feeder_entries(direction),
                    out_pass if direction == "out" else in_pass)


def bus_statuses(direction: str, timetables: Timetables, profile: dict | None,
                 day: int) -> tuple[BusStatus, ...]:
    """② 안에 쓰는 버스의 상태 — 화면·CLI·관리자 화면이 빠진 버스를 알릴 때 쓴다."""
    return tuple(trunk_passes(direction, timetables, profile, day)[1]
                 + feeder_passes(direction, timetables, profile, day)[1])


Pairs = list  # [(환승 상대 통과, 환승 버스 통과)]


def pair_out(trunks: list[JinmokPass], feeders: list[JinmokPass], tr: Transfers) -> Pairs:
    """환승 상대 편마다 진목회관에서 갈아탈 수 있는 가장 늦은 UNIST 출발을 붙인다(열차와 무관).

    출발·도착이 모두 같으면 ``KTX_JINMOK_OUT_FEEDERS`` 순서(시간표 출발 버스가 예상 출발인 513 보다 앞)다.
    """
    out = []
    for run in trunks:
        ok = [f for f in feeders if f.jinmok + tr.jinmok <= run.jinmok]
        if ok:
            out.append((run, max(ok, key=lambda f: (f.end, -f.jinmok))))
    return out


def pair_in(trunks: list[JinmokPass], feeders: list[JinmokPass], tr: Transfers) -> Pairs:
    """환승 상대 편마다 길 건너에서 UNIST 에 가장 먼저 닿는 환승 버스를 붙인다(열차와 무관)."""
    out = []
    for run in trunks:
        ok = [f for f in feeders if f.jinmok >= run.jinmok + tr.jinmok]
        if ok:
            out.append((run, min(ok, key=lambda f: (f.end, f.jinmok, int(f.busno)))))
    return out


def join_out(dep: float, pairs: Pairs, tr: Transfers) -> TransferOut | None:
    """열차 출발 ``dep`` 에 닿는 짝 가운데 UNIST 를 가장 늦게 떠나는 것.

    같은 번호 안에서는 진목회관을 가장 늦게 지나는 편을 고르고(환승 버스를 기다릴 여유가 크다), 번호끼리는
    UNIST 출발 → 울산역 환승 여유 → 번호순으로 비교한다.
    """
    best: dict[str, tuple[JinmokPass, JinmokPass]] = {}
    for run, f in pairs:
        if run.end + tr.station > dep:
            continue
        if run.busno not in best or run.jinmok > best[run.busno][0].jinmok:
            best[run.busno] = (run, f)
    if not best:
        return None
    run, f = max(best.values(), key=lambda p: (p[1].end, dep - p[0].end, -int(p[0].busno)))
    proxied = run.proxied or f.proxied
    return TransferOut(
        feeder_no=f.busno, unist_dep=_hhmm(f.end), jinmok_arr=_hhmm(f.jinmok),
        trunk_no=run.busno, bus_dep=_hhmm(run.jinmok), station_at=_hhmm(run.end),
        margin_min=int(dep - round(run.end)),
        # 환승 상대가 늦으면 열차를, 일찍 오면 환승 상대를 놓친다(환승 버스는 중앙값으로 본다).
        # 근사 구간이면 퍼짐을 믿을 수 없어 판정하지 않는다(화면이 근사 안내를 따로 띄움).
        tight=not proxied and (run.end_late + tr.station > dep
                               or run.jinmok_early < f.jinmok + tr.jinmok),
        proxied=proxied, unist_min=f.end,
    )


def join_in(arr: float, pairs: Pairs, tr: Transfers) -> TransferIn | None:
    """열차 도착 ``arr`` 뒤에 탈 수 있는 짝 가운데 UNIST 에 가장 먼저 닿는 것.

    같으면 진목회관 환승 여유가 큰 쪽, 그다음 번호순.
    """
    ok = [(run, f) for run, f in pairs if run.end >= arr + tr.station]
    if not ok:
        return None
    run, f = min(ok, key=lambda p: (p[1].end, p[0].jinmok - p[1].jinmok, int(p[0].busno), p[0].end))
    proxied = run.proxied or f.proxied
    return TransferIn(
        trunk_no=run.busno, bus_dep=_hhmm(run.end), wait_min=int(round(run.end - arr)),
        jinmok_arr=_hhmm(run.jinmok), feeder_no=f.busno, feeder_dep=_hhmm(f.jinmok),
        unist_at=_hhmm(f.end),
        # 환승 상대가 늦으면(p90) 환승 버스를 놓치고, 일찍 오면(p10) 울산역에서 놓친다. 근사면 판정 안 함.
        tight=not proxied and (run.jinmok_late + tr.jinmok > f.jinmok
                               or run.end_early < arr + tr.station),
        proxied=proxied, unist_min=f.end,
    )


# ── 표 만들기 ─────────────────────────────────────────────────────────────────

def _transfers(transfers: Transfers | None, transfer_min: int | None) -> Transfers:
    tr = transfers or Transfers()
    return Transfers(station=transfer_min, jinmok=tr.jinmok) if transfer_min is not None else tr


def build_outbound(day: int, ref_date: datetime.date | None, *, dest: str,
                   train_day: dict | None, bus_times: list[str] | None,
                   profile: dict | None, pair: tuple[str, str] | None = None,
                   timetables: Timetables | None = None,
                   transfers: Transfers | None = None,
                   transfer_min: int | None = None) -> ConnectTable:
    """울산역 출발 열차마다 ① 제시간에 닿는 가장 늦은 513, ② 진목회관 환승 안을 붙인다.

    ``bus_times`` 는 513 덕하 출발, ``timetables`` 는 환승 상대·환승 버스 시간표(없으면 ② 생략).
    ``pair`` (울산, 도착역) 를 주면 중간역 시각(``via``)도 채운다. ``transfer_min`` 은
    ``transfers.station`` 의 단축 인자다.
    """
    tr = _transfers(transfers, transfer_min)
    tts = timetables or {}
    buses = _outbound_buses(list(bus_times or []), profile, day)
    trunks, trunk_status = trunk_passes("out", tts, profile, day)
    feeders, feeder_status = feeder_passes("out", tts, profile, day)
    pairs = pair_out(trunks, feeders, tr)
    names, branches = station_layout(pair)
    rows, skipped = [], 0
    for dep, arr, t, nos in _trains(train_day, ref_date):
        ok = [b for b in buses if b.c + tr.station <= dep]
        bus = max(ok, key=lambda b: b.a) if ok else None
        alt = join_out(dep, pairs, tr)
        if bus is None and alt is None:
            skipped += 1                       # 어느 버스로도 닿지 못하는 이른 열차
            continue
        best = None
        if bus and alt:
            best = "transfer" if alt.unist_min > bus.b else "513"
        rows.append(OutboundRow(
            train_no=nos,
            train_dep=_hhmm(dep), train_arr=_hhmm(arr), arr_next_day=arr >= 1440,
            grade=t.get("grade", ""),
            origin_dep=_hhmm(bus.a) if bus else None, unist_at=_hhmm(bus.b) if bus else None,
            station_at=_hhmm(bus.c) if bus else None,
            margin_min=int(dep - round(bus.c)) if bus else None,
            tight=bool(bus) and bus.c_late + tr.station > dep,
            via=via_cells(t.get("stops"), names, branches) if names else (),
            alt=alt, best=best,
        ))
    return ConnectTable(
        direction="out", dest=dest, day=day, ref_date=ref_date, rows=rows, skipped=skipped,
        rail_state=_rail_state(train_day), bus_state="ok" if bus_times else "missing",
        profile_state=_profile_state(profile),
        transfer_min=tr.station, stations=names,
        stops_unknown=sum(1 for r in rows if names and not any(r.via)),
        transfers=tr, alt_state="ok" if trunks and feeders else "missing",
        alt_proxied=any(r.alt and r.alt.proxied for r in rows),
        buses=tuple(trunk_status + feeder_status),
    )


def build_inbound(day: int, ref_date: datetime.date | None, *, dest: str,
                  train_day: dict | None, bus_times: list[str] | None,
                  profile: dict | None, pair: tuple[str, str] | None = None,
                  timetables: Timetables | None = None,
                  transfers: Transfers | None = None,
                  transfer_min: int | None = None) -> ConnectTable:
    """울산역 도착 열차마다 ① 도착 뒤 울산역에 오는 첫 513, ② 진목회관 환승 안을 붙인다."""
    tr = _transfers(transfers, transfer_min)
    tts = timetables or {}
    buses = _inbound_buses(list(bus_times or []), profile, day)
    trunks, trunk_status = trunk_passes("in", tts, profile, day)
    feeders, feeder_status = feeder_passes("in", tts, profile, day)
    pairs = pair_in(trunks, feeders, tr)
    names, branches = station_layout(pair)
    rows, skipped = [], 0
    for dep, arr, t, nos in sorted(_trains(train_day, ref_date), key=lambda x: (x[1], x[0])):
        ok = [b for b in buses if b.c >= arr + tr.station]
        bus = min(ok, key=lambda b: b.c) if ok else None
        alt = join_in(arr, pairs, tr)
        if bus is None and alt is None:
            skipped += 1                       # 막차 뒤에 도착하는 열차
            continue
        best = None
        if bus and alt:
            best = "transfer" if alt.unist_min < bus.b else "513"
        rows.append(InboundRow(
            train_no=nos,
            train_dep=_hhmm(dep), train_arr=_hhmm(arr), arr_next_day=arr >= 1440,
            grade=t.get("grade", ""),
            origin_dep=_hhmm(bus.a) if bus else None, station_at=_hhmm(bus.c) if bus else None,
            unist_at=_hhmm(bus.b) if bus else None,
            wait_min=int(round(bus.c) - arr) if bus else None,
            tight=bool(bus) and bus.c_early < arr + tr.station,
            via=via_cells(t.get("stops"), names, branches) if names else (),
            alt=alt, best=best,
        ))
    return ConnectTable(
        direction="in", dest=dest, day=day, ref_date=ref_date, rows=rows, skipped=skipped,
        rail_state=_rail_state(train_day), bus_state="ok" if bus_times else "missing",
        profile_state=_profile_state(profile),
        transfer_min=tr.station, stations=names,
        stops_unknown=sum(1 for r in rows if names and not any(r.via)),
        transfers=tr, alt_state="ok" if trunks and feeders else "missing",
        alt_proxied=any(r.alt and r.alt.proxied for r in rows),
        buses=tuple(trunk_status + feeder_status),
    )


# 시각표 한 판에 싣는 시간대(울산역 기준 시각의 시). 열이 수십 개라 판을 나눠 가로 스크롤을 줄인다.
BLOCKS = (("morning", 0, 12), ("afternoon", 12, 18), ("evening", 18, 48))


def split_blocks(rows: list, direction: str) -> list[tuple[str, list]]:
    """행을 오전·오후·저녁 판으로 나눈다. 기준은 울산역 시각(가는 편 출발, 오는 편 도착)."""
    out = []
    for key, lo, hi in BLOCKS:
        part = [r for r in rows
                if lo * 60 <= service_minutes(f"{r.train_dep if direction == 'out' else r.train_arr}:00")
                < hi * 60]
        if part:
            out.append((key, part))
    return out
