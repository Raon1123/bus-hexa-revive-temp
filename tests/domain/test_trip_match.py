"""편 맞추기(명세 docs/busan-routes/04 §3.0). 시간표와 통과 기록을 직접 넣는 순수 테스트."""
from __future__ import annotations

import datetime
from typing import NamedTuple

from bushexa.domain.trip_match import match_trips, pick_departure, split_runs

DAY = datetime.date(2026, 6, 1)
J, UE, U, JC = "196040236", "196015429", "196015414", "196040205"
AUX = "193040422"


class Rec(NamedTuple):
    at: datetime.datetime
    stop_id: str
    route_id: str
    vehicle: str
    first_seen_at: datetime.datetime | None = None
    first_stops_left: int | None = None


def t(hhmm: str, day: datetime.date = DAY) -> datetime.datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime.datetime.combine(day, datetime.time(h, m))


def timetable(**by_key):
    def departures(busno, key, day):
        return by_key.get(key, [])
    return departures


# 시험용 노선: 순번 1(기점) … 진목회관 41.
ROUTES = {"R": ("9", "기점", "O", {AUX: 5, J: 41, UE: 55})}


def one(records, departures, **kw):
    out = match_trips(records, departures, trip_routes=ROUTES, aliases={}, **kw)
    return [(r.key, r.departure) for r in out]


def test_departure_is_back_calculated_from_first_observation():
    """진목회관(순번 41)에서 남은 수 30 으로 처음 본 차는 순번 10. 10→41 을 31분에 갔으면 순번 1 은 9분 전."""
    rec = Rec(t("07:40"), J, "R", "A", t("07:09"), 30)
    assert one([rec], timetable(기점=["06:40", "07:00", "07:20"])) == [("기점", t("07:00"))]


def test_first_seen_too_close_to_jinmok_is_dropped():
    """기점~진목회관 구간의 75% 이상 앞(순번 11 이하)에서 처음 본 것만 쓴다 — 경계 바로 뒤는 버린다."""
    tt = timetable(기점=["07:00"])
    at_boundary = Rec(t("07:40"), J, "R", "A", t("07:10"), 29)      # 순번 11: (41-11)/40 = 75%
    just_past = Rec(t("07:40"), J, "R", "A", t("07:11"), 28)        # 순번 12
    assert one([at_boundary], tt) and one([just_past], tt) == []


def test_ambiguous_between_two_departures_is_dropped():
    """가까운 편과의 차이가 다음 편과의 차이의 절반을 넘으면 버린다(역산 07:07 이 07:00·07:20 사이)."""
    rec = Rec(t("07:47"), J, "R", "A", t("07:07"), 39)              # 순번 1 에서 봄 → 역산 07:07
    assert one([rec], timetable(기점=["07:00", "07:20"])) == []
    assert one([rec], timetable(기점=["07:00", "07:30"])) == [("기점", t("07:00"))]


def test_far_from_the_only_departure_is_dropped():
    """편이 하나뿐인 시간표(04:50)는 비교할 다음 편이 없다 — 20분 넘게 멀면 버려 낮 시간 차가 붙지 않게 한다."""
    assert pick_departure([("k", t("14:00"), [t("04:50")])]) is None
    assert pick_departure([("k", t("05:05"), [t("04:50")])]) == ("k", t("04:50"))


def test_earliest_observation_across_stops_of_the_run_is_used():
    """앞쪽 보조 정류장에서 먼저 본 관측을 쓴다 — 진목회관에서는 너무 늦게 처음 보여도 맞춰진다."""
    records = [Rec(t("07:08"), AUX, "R", "A", t("07:00"), 3),        # 순번 1 (5-1-3)
               Rec(t("07:40"), J, "R", "A", t("07:35"), 3)]
    assert one(records, timetable(기점=["06:40", "07:00", "07:20"])) == [("기점", t("07:00"))]


def test_matched_trip_carries_over_the_whole_run():
    """한 번 맞춘 편은 같은 운행의 뒤 통과(순환의 오는 편)에도 이어 쓴다. 순번이 다시 줄면 새 운행이다."""
    records = [Rec(t("07:40"), J, "R", "A", t("07:09"), 30), Rec(t("07:55"), UE, "R", "A"),
               Rec(t("09:40"), J, "R", "A")]
    assert [len(r) for r in split_runs(records, ROUTES)] == [2, 1]
    (run,) = match_trips(records, timetable(기점=["07:00"]), trip_routes=ROUTES, aliases={})
    assert [p.stop_id for p in run.passages] == [J, UE]


def test_service_day_wraps_after_midnight():
    """자정 지난 통과는 전날 시간표의 편에 맞춘다(03시 전은 전날 운행일)."""
    asked = []

    def departures(busno, key, day):
        asked.append(day)
        return ["00:00"]

    next_day = DAY + datetime.timedelta(days=1)
    rec = Rec(t("00:41", next_day), J, "R", "A", t("00:10", next_day), 30)
    assert one([rec], departures) == [("기점", t("00:00", next_day))]
    assert asked == [DAY]


def test_variant_reported_as_mainline_is_told_apart_by_time():
    """도착정보가 석남사 출발 변형을 본선 route_id(196000379)로 줘도, 허용된 키 가운데 역산 시각에 맞는 편을 고른다."""
    records = [Rec(t("07:00"), U, "196000379", "A", t("06:30"), 29),    # 석남사(순번 1) 기점에서 처음 봄
               Rec(t("07:17"), JC, "196000379", "A")]
    (run,) = match_trips(records, timetable(율리=["05:30", "08:10"], 석남사=["05:20", "06:30"]))
    assert (run.busno, run.key, run.departure) == ("413", "석남사", t("06:30"))


def test_variant_and_mainline_both_plausible_is_dropped():
    """본선과 변형 편 양쪽에 비슷하게 맞으면 어느 편인지 모르므로 버린다."""
    records = [Rec(t("06:00"), J, "196000379", "A", t("05:31"), 27)]   # 순번 1 에서 본 것
    both = timetable(**{"율리": ["05:30"], "율리 (석남사행)": ["05:32"]})
    assert match_trips(records, both) == []
    only = timetable(율리=["05:30"])
    assert [r.key for r in match_trips(records, only)] == ["율리"]


def test_stale_origin_position_does_not_pick_a_much_later_departure():
    """실측(2026-12-31) 314 2406 호: 이미 달리던 차가 18:33 에 순번 1(남은 21)로 처음 보이고 81초 뒤 순번 9 로
    뛰었다. 진목회관 18:51:50 통과. 첫 관측보다 12분 뒤 출발(18:45)에 맞춰 6.8분짜리 표본을 만들면 안 된다."""
    rec = Rec(t("18:51"), J, "196000715", "2406", t("18:33"), 21)
    assert match_trips([rec], timetable(율리=["18:00", "18:45"])) == []


def test_bus_waiting_at_origin_may_leave_shortly_after_first_seen():
    """순번 1 에서는 출발 전 대기가 보이므로 첫 관측 뒤 5분 안의 출발은 맞춘다(523 실측 4분). 넘으면 버린다."""
    rec = Rec(t("07:40"), J, "R", "A", t("06:56"), 39)              # 순번 1
    assert one([rec], timetable(기점=["07:00", "08:00"])) == [("기점", t("07:00"))]
    assert one([rec], timetable(기점=["07:01", "07:02"])) == []      # 두 편이 붙어 애매
    assert one([rec], timetable(기점=["07:01"])) == [("기점", t("07:01"))]
    assert one([rec], timetable(기점=["07:02"])) == []


def test_early_departure_seen_past_origin_is_allowed_only_within_the_wait():
    """앞 순번에서 처음 본 차도 조발이면 편 시각이 첫 관측보다 늦다 — 5분까지만 맞춘다."""
    rec = Rec(t("07:40"), J, "R", "A", t("07:09"), 30)              # 순번 10, 역산 07:00
    assert one([rec], timetable(기점=["07:14"])) == [("기점", t("07:14"))]
    assert one([rec], timetable(기점=["07:15"])) == []


def test_passage_right_after_origin_beats_stale_first_sighting():
    """기점 다음 정류장(순번 5)을 07:05 에 지난 기록이 있으면, 낡은 첫 관측(역산 06:40 쪽)보다 그 통과를 믿는다."""
    stale = (t("06:41"), 39)
    near_origin = Rec(t("07:05"), AUX, "R", "A", t("07:01"), 3)
    at_jinmok = Rec(t("07:41"), J, "R", "A", *stale)
    tt = timetable(기점=["06:40", "07:00", "07:20"])
    assert one([near_origin, at_jinmok], tt) == [("기점", t("07:00"))]
    assert one([at_jinmok], tt) == [("기점", t("06:40"))]            # 통과를 놓치면 첫 관측으로 대신한다


def test_passage_right_after_origin_rescues_late_first_sighting():
    """진목회관에서는 너무 가까워져서야 처음 보인 차(75% 규칙에 걸림)도 기점 다음 통과가 있으면 맞춘다."""
    near_origin = Rec(t("07:05"), AUX, "R", "A")
    late = Rec(t("07:41"), J, "R", "A", t("07:30"), 8)
    assert one([late], timetable(기점=["07:00"])) == []
    assert one([near_origin, late], timetable(기점=["07:00", "07:30"])) == [("기점", t("07:00"))]


def test_every_trip_route_has_a_stop_right_after_its_origin():
    """울산역 경유 버스의 모든 운행편에 기점 다음 정류장(순번 7 이하, 75% 조건 충족)이 하나는 있어야 한다."""
    from bushexa.data.constants import JINMOK_STOP_IDS, KTX_TRIP_MIN_FRACTION, PASSAGE_AUX_STOPS, PASSAGE_TRIP_ROUTES
    for rid, (_bus, _key, _origin, ords) in PASSAGE_TRIP_ROUTES.items():
        first = min(ords[s] for s in PASSAGE_AUX_STOPS if s in ords)
        jinmok = min(ords[s] for s in JINMOK_STOP_IDS if s in ords)
        assert first <= 7 and (jinmok - first) / (jinmok - 1) >= KTX_TRIP_MIN_FRACTION, rid
