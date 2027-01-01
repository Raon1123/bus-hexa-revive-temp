"""국토부(TAGO) 정류장별 도착예정정보 클라이언트 + 순수 파서 — 울산 도착정보의 예비 출처(PM-019).

``ArvlInfo/GetSttnAcctoArvlPrearngeInfoList`` 호출 1회가 정류장 한 곳의 모든 노선을 준다.
울산 도착정보와 다른 점(2027-01-01 실응답):

- 현재 버스 위치가 없다(``nodenm`` 은 조회한 정류장 이름). 그래서 ``present_stop`` 은 남은 정류장 수로 채운다.
- 한 노선에 여러 대가 올 수 있다. 도착이 빠른 순으로 돌려준다.
- 값이 모두 문자열이다. ``vehicleno`` 는 명세에 없지만 온다.
- 남은 정류장 수가 울산의 ``PREVSTOPCNT`` 와 같은 의미인지 확인하지 못했다. ``stops_left`` 에 넣지 않는다
  (통과 판정이 이 값을 쓴다).
"""
from __future__ import annotations

import logging

from bushexa.api_clients._http import resolve_api_timeout
from bushexa.api_clients.tago import _items_as_list, get_tago_json
from bushexa.api_clients.ulsan_bis import Arrival
from bushexa.data.constants import ARRIVAL_SOURCE_MOLIT, ULSAN_CITYCODE, ULSAN_PREFIX

logger = logging.getLogger("bushexa.api_clients.tago_arrival")

_ARRIVAL_URL = "https://apis.data.go.kr/1613000/ArvlInfo/GetSttnAcctoArvlPrearngeInfoList"


def _position_text(stops_away: str) -> str:
    """남은 정류장 수 → 현재 위치 칸에 쓸 글. 영어는 ``i18n.localize_stop`` 이 바꾼다."""
    if not stops_away.isdigit():
        return ""
    return f"{int(stops_away)}개 정류장 전" if int(stops_away) > 0 else "바로 앞 정류장"


def parse_arrivals(resp_json: dict) -> list[Arrival]:
    """도착예정 응답 JSON → 도착이 빠른 순의 Arrival 목록. 읽을 수 없는 항목만 로그하고 건너뛴다."""
    out: list[Arrival] = []
    for item in _items_as_list(resp_json["response"]["body"]):
        try:
            route_id = str(item["routeid"]).removeprefix(ULSAN_PREFIX)
            seconds = int(item["arrtime"])
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("국토부 도착 항목을 읽지 못해 건너뜀: %r", exc)
            continue
        out.append(Arrival(
            route_id=route_id,
            present_stop=_position_text(str(item.get("arrprevstationcnt", "")).strip()),
            vehicle_no=str(item.get("vehicleno") or "").strip(),
            arrival_time=seconds,
            route_name=str(item.get("routeno") or "").strip() or None,
            source=ARRIVAL_SOURCE_MOLIT,
        ))
    return sorted(out, key=lambda a: a.arrival_time)


class TagoArrivalClient:
    def __init__(self, api_key: str, *, url: str = _ARRIVAL_URL, city_code: int = ULSAN_CITYCODE,
                 timeout: float | None = None):
        self.api_key = api_key
        self.url = url
        self.city_code = city_code
        self.timeout = resolve_api_timeout(timeout)

    def fetch_arrivals_strict(self, stop_id: str, *, rows: int = 100) -> list[Arrival]:
        """빈 목록은 '도착 버스 없음'이다. 오류 응답은 ``TagoError``, 네트워크 오류는 ``requests`` 예외."""
        return parse_arrivals(get_tago_json(self.url, self.api_key, {
            "pageNo": 1, "numOfRows": rows, "_type": "json",
            "cityCode": self.city_code, "nodeId": ULSAN_PREFIX + stop_id,
        }, timeout=self.timeout))
