"""국토부 도착정보 파서·클라이언트(울산이 막혔을 때의 예비 출처). 독립 출처: 2027-01-01 실응답(키 없음)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bushexa.api_clients import tago_arrival
from bushexa.api_clients.errors import TagoError
from bushexa.api_clients.tago_arrival import TagoArrivalClient, parse_arrivals
from bushexa.data.constants import ROUTEID

REAL = json.loads((Path(__file__).parents[1] / "fixtures/tago/arrival_by_stop.json").read_text(encoding="utf-8"))


def _body(item, total):
    return {"response": {"header": {"resultCode": "00"}, "body": {"items": item, "totalCount": total}}}


def test_real_response_maps_to_our_routes_in_arrival_order():
    """실응답의 노선 ID 가 우리 노선표에 있는 ID 로 풀리고, 같은 노선의 여러 대가 도착이 빠른 순으로 나온다."""
    arrivals = parse_arrivals(REAL)
    assert len(arrivals) == REAL["response"]["body"]["totalCount"]
    assert all(ROUTEID[a.route_id][0] == "513" for a in arrivals)
    assert [a.arrival_time for a in arrivals] == sorted(a.arrival_time for a in arrivals)
    assert all(a.vehicle_no.startswith("울산") and a.source == "molit" for a in arrivals)


def test_position_is_stops_away_and_count_is_not_used_as_stops_left():
    """응답에 현재 위치가 없어 남은 정류장 수로 적는다. 울산의 남은 정류장 수와 같은 뜻인지 모르므로
    통과 판정이 쓰는 stops_left 에는 넣지 않는다. 한 건짜리 응답(dict)도 읽는다."""
    item = {"routeid": "USB196000422", "routeno": "513", "arrtime": "90", "arrprevstationcnt": "2",
            "vehicleno": "울산71자1"}
    [a] = parse_arrivals(_body({"item": item}, 1))
    assert (a.route_id, a.present_stop, a.arrival_time, a.stops_left) == ("196000422", "2개 정류장 전", 90, None)
    [near] = parse_arrivals(_body({"item": {**item, "arrprevstationcnt": "0"}}, 1))
    assert near.present_stop == "바로 앞 정류장"


def test_no_bus_is_empty_and_broken_item_is_skipped():
    """도착 버스가 없으면 빈 목록이고, 읽을 수 없는 항목은 그것만 건너뛴다."""
    assert parse_arrivals(_body("", 0)) == []
    good = {"routeid": "USB1", "arrtime": "10"}
    assert [a.route_id for a in parse_arrivals(_body({"item": [{"routeid": "USB2"}, good]}, 2))] == ["1"]


def test_client_asks_for_the_stop_and_raises_on_error(monkeypatch):
    """정류장 ID 에 울산 접두어를 붙여 묻고, 오류 응답은 '버스 없음'이 아니라 예외가 된다."""
    asked = {}

    def _get(url, key, params, *, timeout):
        asked.update(params)
        if params["nodeId"] == "USB2":
            raise TagoError("22", "한도 초과")
        return REAL

    monkeypatch.setattr(tago_arrival, "get_tago_json", _get)
    client = TagoArrivalClient("key")
    assert client.fetch_arrivals_strict("196040234")
    assert (asked["nodeId"], asked["cityCode"]) == ("USB196040234", 26)
    with pytest.raises(TagoError):
        client.fetch_arrivals_strict("2")
