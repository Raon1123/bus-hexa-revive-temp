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
    VIA_STATION_ROUTES,
    public_running_routes,
    serves_unist,
)
from bushexa.services.leg_profile import Passage, build_leg_profile

_TIMETABLE_DIR = Path(__file__).resolve().parents[2] / "data" / "timetable"


def test_via_station_buses_are_tracked_but_not_unist_routes():
    """울산역 경유 8개 방향은 govtrack 이 따라가고(총 24), UNIST 게시판·시간표 기준(ROUTEID)에는 섞이지 않는다."""
    tracked = tracked_stops_by_route()
    assert len(tracked) == 24 and set(VIA_STATION_ROUTES) <= set(tracked)
    assert not set(VIA_STATION_ROUTES) & set(ROUTEID)
    assert [s for meta in VIA_STATION_ROUTES.values() for s in meta[3] if not STOP_IDS.get(s)] == []


def test_running_list_hides_only_station_buses_that_skip_unist():
    """선택 목록에서 빠지는 것은 523 명촌 방면·314 율리 방면·5001 양방향뿐 — 1224 처럼 울산역 버스가 아닌 노선은 남는다."""
    public = public_running_routes()
    assert set(TRACKED_ROUTES) - set(public) == {"196000435", "196000716", "196000455", "196000456"}
    assert {"195000247", "195000248", "196900710"} <= set(public)
    assert all(serves_unist(meta[3]) for meta in ROUTEID.values())


def test_every_leg_uses_tracked_stops_and_has_label():
    """구간의 두 정류장은 그 노선의 추적 정류장이어야 통과기록이 쌓인다. 근사 구간은 있는 구간만 가리키고 표시 이름이 있다."""
    bad = [name for name, (rid, a, b) in KTX_LEGS.items()
           if a not in TRACKED_ROUTES[rid][3] or b not in TRACKED_ROUTES[rid][3]]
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
                assert TRACKED_ROUTES[KTX_LEGS[leg][0]][0] == busno, leg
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
