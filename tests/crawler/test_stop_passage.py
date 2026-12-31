"""정류장 통과 판정기(명세 docs/busan-routes/04 §3.0). 시계·네트워크 없음 — 응답 열을 직접 넣는다."""
from __future__ import annotations

import datetime

from bushexa.api_clients.ulsan_bis import Arrival
from bushexa.crawler.stop_passage import StopPassageDetector

STOP = "196040236"
T0 = datetime.datetime(2026, 6, 1, 8, 0, 0)


def at(seconds: int) -> datetime.datetime:
    return T0 + datetime.timedelta(seconds=seconds)


def bus(vehicle="A", left=0, route="196000421") -> Arrival:
    return Arrival(route_id=route, present_stop="앞", vehicle_no=vehicle, arrival_time=30,
                   stops_left=left, route_name="513")


def feed(detector, seq, stop=STOP):
    """``[(초, [Arrival…]), …]`` 를 넣고 나온 사건을 모은다."""
    return [e for sec, arrivals in seq for e in detector.observe(stop, arrivals, at(sec))]


def test_normal_passage_uses_first_missing_time_and_first_observation():
    """다가오다가 두 번 연속 사라지면 통과 1건 — 시각은 처음 안 보인 응답, 처음 관측(시각·남은 수)도 싣는다."""
    d = StopPassageDetector()
    first = feed(d, [(0, [bus(left=4)]), (10, [bus(left=1)]), (20, [])])
    assert first == []                                     # 한 번 안 보인 것만으로는 적지 않는다
    (event,) = feed(d, [(30, [])])
    assert (event.passed_at, event.first_seen_at, event.first_stops_left) == (at(20), at(0), 4)
    assert (event.stop_id, event.route_id, event.vehicle_number, event.route_name) == (
        STOP, "196000421", "A", "513")


def test_single_flicker_is_not_a_passage():
    """한 번 빠졌다 다시 보이면 통과가 아니고, 처음 관측 시각도 그대로다."""
    d = StopPassageDetector()
    assert feed(d, [(0, [bus(left=3)]), (10, []), (20, [bus(left=1)])]) == []
    (event,) = feed(d, [(30, []), (40, [])])
    assert (event.passed_at, event.first_seen_at) == (at(30), at(0))


def test_far_vehicle_that_disappears_is_not_a_passage():
    """마지막으로 본 남은 정류장이 2 이상이거나 모르면(None), 사라져도 통과로 적지 않는다."""
    d = StopPassageDetector()
    assert feed(d, [(0, [bus("A", left=2), bus("B", left=None)]), (10, []), (20, [])]) == []


def test_long_gap_drops_state_without_passage():
    """성공 응답이 120초 넘게 끊기면 그 사이에 지났는지 알 수 없으므로 상태를 버리고 만들지 않는다.
    (오류 응답은 판정기에 넣지 않으므로 오류가 이어지는 것도 이 끊김이다.)"""
    d = StopPassageDetector()
    assert feed(d, [(0, [bus(left=0)]), (121, []), (131, [])]) == []
    d = StopPassageDetector()                               # 120초까지는 이어진 것으로 본다
    assert len(feed(d, [(0, [bus(left=0)]), (120, []), (130, [])])) == 1


def test_gap_does_not_apply_to_other_stops():
    """끊김은 정류장마다 따진다 — 다른 정류장 응답이 잦아도 이 정류장의 끊김을 메우지 않는다."""
    d = StopPassageDetector()
    d.observe(STOP, [bus(left=0)], at(0))
    for sec in range(0, 200, 10):
        d.observe("196015414", [], at(sec))
    assert feed(d, [(200, []), (210, [])]) == []


def test_next_vehicle_of_same_route_replaces_the_passed_one():
    """노선의 가장 가까운 차 한 대만 나오므로 같은 route_id 가 다른 차량으로 바뀌면 앞 차는 통과다."""
    d = StopPassageDetector()
    events = feed(d, [(0, [bus("A", left=0)]), (10, [bus("B", left=9)]), (20, [bus("B", left=8)])])
    assert [(e.vehicle_number, e.passed_at) for e in events] == [("A", at(10))]


def test_loop_vehicle_reappears_later_as_new_run():
    """순환 노선의 같은 차가 10분 뒤 다시 오면 새 처음 관측으로 두 번째 통과를 적는다."""
    d = StopPassageDetector()
    first = feed(d, [(0, [bus(left=0)]), (10, []), (20, [])])
    again = []
    for sec in range(80, 700, 60):                          # 끊김 없이 계속 조회
        again += feed(d, [(sec, [])])
    again += feed(d, [(700, [bus(left=20)]), (760, [bus(left=1)]), (770, []), (780, [])])
    assert [e.passed_at for e in first + again] == [at(10), at(770)]
    assert (again[0].first_seen_at, again[0].first_stops_left) == (at(700), 20)


def test_duplicate_within_ten_minutes_is_suppressed():
    """같은 (정류장, route_id, 차량)이 10분 안에 다시 나타났다 사라져도 한 번만 적는다. 상태를 버려도 기억한다."""
    d = StopPassageDetector()
    seq = [(0, [bus(left=0)]), (10, []), (20, []), (30, [bus(left=0)]), (40, []), (50, []),
           (300, [bus(left=0)]), (310, []), (320, [])]     # 300초: 끊김 뒤에도
    assert [e.passed_at for e in feed(d, seq)] == [at(10)]


def test_empty_successful_responses_count_as_disappearance():
    """빈 목록도 성공한 응답이다(막차가 지나간 정류장) — 두 번이면 통과, 처음부터 빈 것은 아무것도 아니다."""
    d = StopPassageDetector()
    assert feed(d, [(0, []), (10, []), (20, [])]) == []
    assert len(feed(d, [(30, [bus(left=1)]), (40, []), (50, [])])) == 1
