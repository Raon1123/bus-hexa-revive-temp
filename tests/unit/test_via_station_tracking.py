"""울산역 경유 버스 수집·진목회관 환승 상수(명세 docs/busan-routes/04 §2·§3.1). 네트워크 없음."""
from __future__ import annotations

import datetime
import json
from pathlib import Path

from bushexa.crawler.daemon import tracked_stops_by_route
from bushexa.data.constants import (
    JINMOK_TRUNKS,
    KTX_JINMOK_IN_FEEDERS,
    KTX_JINMOK_OUT_FEEDERS,
    KTX_LEG_LABELS,
    KTX_LEG_PROXIES,
    KTX_LEGS,
    ROUTEID,
    STOP_IDS,
    TRACKED_ROUTES,
    VIA_STATION_CLASSES,
    VIA_STATION_ROUTES,
    public_running_routes,
    serves_unist,
)
from bushexa.data.timetable import get_timetable
from bushexa.services.leg_profile import Passage, build_leg_profile

_TIMETABLE_DIR = Path(__file__).resolve().parents[2] / "data" / "timetable"


def test_via_station_buses_are_not_polled_by_tago():
    """울산역 경유 10개 방향은 govtrack(TAGO 노선별 조회)이 쫓지 않고(총 16 그대로), UNIST 게시판·시간표
    기준(ROUTEID)에도 섞이지 않는다 — 노선을 늘려 호출량이 다시 불어나는 것을 막는다(명세 §3.0)."""
    tracked = tracked_stops_by_route()
    assert len(tracked) == 16 and not set(VIA_STATION_ROUTES) & set(tracked)
    assert len(VIA_STATION_ROUTES) == 10
    assert not set(VIA_STATION_ROUTES) & set(ROUTEID)
    assert [s for meta in VIA_STATION_ROUTES.values() for s in meta[3] if not STOP_IDS.get(s)] == []


def test_running_list_hides_only_station_buses_that_skip_unist():
    """선택 목록에서 빠지는 것은 5001 양방향뿐 — 1224 처럼 울산역 버스가 아닌 노선은 남는다."""
    public = public_running_routes()
    assert set(TRACKED_ROUTES) - set(public) == {"196000455", "196000456"}
    assert {"195000247", "195000248", "196000421"} <= set(public)
    assert all(serves_unist(meta[3]) for meta in ROUTEID.values())


def test_via_station_unist_judgement():
    """표출 판정(serves_unist): 523 명촌 방면·314 율리 방면만 UNIST 에 서지 않고, 327 은 양방향 모두 선다."""
    hidden = {rid for rid, meta in VIA_STATION_ROUTES.items() if not serves_unist(meta[3])}
    assert hidden == {"196000435", "196000716"}
    assert [VIA_STATION_ROUTES[r][:3] for r in ("196900818", "196900819")] == [
        ("327", "명촌 방면", "삼남"), ("327", "삼남 방면", "명촌")]


def test_327_timetable_is_20_runs_each_way():
    """327 시간표는 요일마다 양방향 20회, 05:30~22:30 — 방향이 뒤바뀌거나 잘려 저장되는 것을 막는다(명세 §1.3)."""
    data = json.loads((_TIMETABLE_DIR / "327.json").read_text(encoding="utf-8"))
    for day in ("0", "1", "2"):
        assert {k: (len(v), v[0], v[-1]) for k, v in data[day].items()} == {
            "삼남": (20, "05:30", "22:30"), "명촌": (20, "05:30", "22:30")}


def test_every_leg_uses_tracked_stops_and_has_label():
    """구간의 두 정류장은 그 노선의 정류장 목록에 있어야 한다. 근사 구간은 있는 구간만 가리키고 표시 이름이 있다."""
    routes = {**TRACKED_ROUTES, **VIA_STATION_ROUTES}
    bad = [name for name, (rid, a, b) in KTX_LEGS.items()
           if a not in routes[rid][3] or b not in routes[rid][3]]
    assert bad == []
    assert set(KTX_LEGS) <= set(KTX_LEG_LABELS)
    assert {p for parts in KTX_LEG_PROXIES.values() for p in parts} <= set(KTX_LEGS)
    assert set(KTX_LEG_PROXIES) <= set(KTX_LEGS)


def test_jinmok_trunks_legs_and_timetable_keys():
    """환승 상대 6개 버스의 구간은 그 번호 노선에서 진목회관·울산역을 잇고, 시간표 키가 저장 파일에 요일마다 있다."""
    assert [t[0] for t in JINMOK_TRUNKS] == ["5001", "523", "318", "314", "413", "543"]
    for busno, (out_key, to_jinmok, to_station), (in_key, to_station_in, to_jinmok_in) in JINMOK_TRUNKS:
        for leg in (to_jinmok, to_station, to_station_in, to_jinmok_in):
            if leg is not None:
                assert {**TRACKED_ROUTES, **VIA_STATION_ROUTES}[KTX_LEGS[leg][0]][0] == busno, leg
        assert (KTX_LEGS[to_jinmok][2], KTX_LEGS[to_station][1]) == ("196040236", "196040236")
        assert KTX_LEGS[to_station][2] in ("196015429", "196015415")
        assert KTX_LEGS[to_jinmok_in][1] in ("196015414", "196015416")
        assert KTX_LEGS[to_jinmok_in][2] == "196040205"
        data = json.loads((_TIMETABLE_DIR / f"{busno}.json").read_text(encoding="utf-8"))
        for day in ("0", "1", "2"):
            assert data[day].get(out_key) and data[day].get(in_key), (busno, day)


def test_1413_feeders_have_legs_and_proxies():
    """1413 은 UNIST ↔ 진목회관 환승 버스 양방향에 들어가고, 753 구간으로 근사한다(꽃바위 → 진목회관은 근사 없음)."""
    assert ("1413", "UNIST", None, "unist_jinmok_1413") in KTX_JINMOK_OUT_FEEDERS
    assert ("1413", "꽃바위", "kkotbawi_jinmok_1413", "jinmok_unist_1413") in KTX_JINMOK_IN_FEEDERS
    assert KTX_LEG_PROXIES["unist_jinmok_1413"] == ("unist_jinmok_753",)
    assert KTX_LEG_PROXIES["jinmok_unist_1413"] == ("jinmok_unist_753",)
    assert "kkotbawi_jinmok_1413" not in KTX_LEG_PROXIES


def test_loop_origin_station_legs_allow_240_minutes():
    """순환 413·543 의 기점 → 울산역(시내) 은 200분 짝도 표본으로 남기고, 다른 구간은 150분에서 버린다."""
    t0 = datetime.datetime(2026, 6, 1, 6, 0)

    def ride(leg: str, vehicle: str, minutes: int) -> list[Passage]:
        rid, a, b = KTX_LEGS[leg]
        return [Passage(t0, a, rid, vehicle),
                Passage(t0 + datetime.timedelta(minutes=minutes), b, rid, vehicle)]

    passages = (ride("t413_origin_station", "A", 200) + ride("t543_origin_station", "B", 241)
                + ride("t523_origin_station", "C", 200))
    legs = build_leg_profile(passages, set(), generated_at="x", sources=[])["legs"]
    assert legs["t413_origin_station"]["by_day"]["0"]["all"]["p50"] == 200
    assert legs["t543_origin_station"]["by_day"] == {}
    assert legs["t523_origin_station"]["by_day"] == {}


def test_loop_class_keys_match_mainline_and_stored_timetables():
    """CLASS 0(본선 순환)의 키는 추적 노선의 시간표 키와 같고, 저장 파일은 요일마다 모든 운행편 키를 가진다
    (평일에만 있는 구언양은 토·일/공휴일에 빈 목록). 편수는 명세 §1.3 의 평일 값과 같다."""
    origin = {meta[0]: meta[2] for meta in VIA_STATION_ROUTES.values() if meta[0] in VIA_STATION_CLASSES}
    assert {bus: rows[0][:2] for bus, rows in VIA_STATION_CLASSES.items()} == {
        bus: ("0", key) for bus, key in origin.items()}
    weekday_counts = {"413": [15, 5, 4, 3, 4, 1], "543": [21, 3, 3]}
    for bus, rows in VIA_STATION_CLASSES.items():
        data = json.loads((_TIMETABLE_DIR / f"{bus}.json").read_text(encoding="utf-8"))
        keys = [key for _cls, key, _label, _unist in rows]
        assert [len(data["0"][k]) for k in keys] == weekday_counts[bus]
        for day in ("0", "1", "2"):
            assert list(data[day]) == keys
            assert [k for k in keys if not data[day][k]] == (["구언양"] if bus == "413" and day != "0" else [])


def test_provider_reads_spaced_loop_keys_exactly():
    """"율리 (석남사행)" 같은 공백이 든 키를 첫 단어("율리")로 줄여 읽지 않고, 라벨이 붙은 옛 표기는 첫 단어로 읽는다."""
    main = get_timetable("413", 0, "율리", dir=_TIMETABLE_DIR)
    variant = get_timetable("413", 0, "율리 (석남사행)", dir=_TIMETABLE_DIR)
    assert variant[0] == "19:30" and main[0] == "05:30"
    assert get_timetable("513", 0, "삼남 (시내방향)", dir=_TIMETABLE_DIR) == get_timetable(
        "513", 0, "삼남", dir=_TIMETABLE_DIR)
