"""전체 시간표의 오늘 표시(지난 시각·다음 버스·다음 출발)와 UNIST 를 거쳐 가는 노선 분리.

기대값은 아래 작은 시간표에서 손으로 계산했다. 네트워크·파일 없음.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from bushexa.data.constants import KTX_LEGS, MAIN_VIA_STOPS, ROUTEID, VIA_STOPS, VIA_UNIST_LEGS
from bushexa.domain.unist_timetable import get_full_timetable_data
from tests.conftest import FakeClock

KST = ZoneInfo("Asia/Seoul")

TABLE = {
    ("713", "UNIST"): ["08:30", "09:10"],
    ("743", "UNIST"): ["08:20", "08:50"],
    ("1413", "UNIST"): ["07:00"],
    ("513", "덕하"): ["07:20", "08:10", "09:00"],
    ("513", "삼남"): ["08:00"],
}
PROFILE = {"legs": {"deokha_unist": {"by_day": {"0": {"all": {"p10": 50, "p50": 61.3, "p90": 70}}}}}}


def _provider(busno, _weekday, origin):
    if (busno, origin) not in TABLE:
        raise FileNotFoundError(busno)
    return list(TABLE[busno, origin])


def _snap(h=8, m=30, **kw):
    kw.setdefault("is_today", True)
    kw.setdefault("leg_profile", PROFILE)
    clock = FakeClock(datetime(2026, 6, 1, h, m, tzinfo=KST))
    return get_full_timetable_data(0, clock, timetable_provider=_provider, **kw)


def _cells(snap):
    return {(r["hour"], d["minute"], d["busno"]): d["state"]
            for r in snap.timetable_rows for d in r["departures"]}


def test_route_not_starting_at_unist_is_separate():
    """UNIST 가 기점이 아닌 513 은 표에 섞지 않고 방향별로 따로 낸다(덕하 출발을 UNIST 출발로 읽지 않게)."""
    snap = _snap()
    assert snap.bus_legend == ["713", "743", "1413"]
    assert "513" not in {busno for _, _, busno in _cells(snap)}
    assert [(v.busno, v.origin, v.dest) for v in snap.via_routes] == [
        ("513", "덕하", "삼남"), ("513", "삼남", "덕하")]
    assert snap.via_routes[0].times == (("07:20", True), ("08:10", True), ("09:00", False))


def test_states_and_upcoming():
    """08:30 에 정각인 버스는 아직 떠나지 않은 '다음 버스'다. 노선마다 다음 버스는 하나, 다음 출발은 시각순."""
    snap = _snap()
    assert _cells(snap) == {
        ("07", "00", "1413"): "past", ("08", "20", "743"): "past",
        ("08", "30", "713"): "next", ("08", "50", "743"): "next", ("09", "10", "713"): "",
    }
    assert [(u.time, u.busno, u.minutes) for u in snap.upcoming] == [
        ("08:30", "713", 0), ("08:50", "743", 20), ("09:10", "713", 40)]
    assert [r["state"] for r in snap.timetable_rows] == ["past", "now", ""]
    assert snap.past_hours == ("07", "07")
    assert {b: i.ended for b, i in snap.route_info.items()} == {"713": False, "743": False, "1413": True}


def test_via_pass_estimate():
    """기점 출발 + 소요 중앙값(61.3분)이 아직 지나지 않은 편만 통과 예상으로 낸다. 자료 없는 방향은 비운다."""
    deokha, samnam = _snap().via_routes
    # 07:20+61=08:21(지남), 08:10+61=09:11, 09:00+61=10:01
    assert [(p.at, p.departs) for p in deokha.passes] == [("09:11", "08:10"), ("10:01", "09:00")]
    assert deokha.ride_min == 60
    assert samnam.passes == () and samnam.ride_min is None


def test_after_last_bus_rows_are_not_folded():
    """막차 뒤에는 접을 시간대를 주지 않는다. 접으면 표가 빈다."""
    snap = _snap(23, 0)
    assert snap.upcoming == () and snap.past_hours is None
    assert all(r["state"] == "past" for r in snap.timetable_rows)


def test_other_day_has_no_live_marks():
    """요일을 직접 고른 화면에는 지난 시각·다음 버스·통과 예상이 없다."""
    snap = _snap(is_today=False)
    assert set(_cells(snap).values()) == {""}
    assert snap.upcoming == () and snap.past_hours is None
    assert snap.via_routes[0].passes == () and snap.via_routes[0].ride_min == 60
    assert not any(past for v in snap.via_routes for _, past in v.times)


def test_main_via_names_come_from_via_stops():
    """머리글의 주요 경유지는 게시판 경유 문구(VIA_STOPS)에 있는 이름이고, UNIST 를 지나는 모든 노선에 있다."""
    for busno, by_dest in MAIN_VIA_STOPS.items():
        for dest, names in by_dest.items():
            for name in names:
                assert name in VIA_STOPS[busno][dest], (busno, dest, name)
    assert set(MAIN_VIA_STOPS) == {row[0] for row in ROUTEID.values()}


@pytest.mark.parametrize("key,leg", VIA_UNIST_LEGS.items())
def test_via_unist_legs_exist(key, leg):
    """통과 예상에 쓰는 구간은 그 노선의 기점에서 시작하는 실제 구간이다."""
    route_id = KTX_LEGS[leg][0]
    assert (ROUTEID[route_id][0], ROUTEID[route_id][2]) == key
