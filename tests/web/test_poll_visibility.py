"""HTMX 폴링은 탭이 보일 때만 돌고, 다시 보이면 곧바로 한 번 갱신한다 (PERF-06, GitHub #30).

테스트 의도:
  test_stops_partial_poll_only_when_visible — 정류장 조각의 10초 폴링이 가시성 조건을 가진다
  test_unist_poller_survives_swap          — /unist 폴링 요소가 교체 대상 밖에 남아 첫 교체 뒤에도 계속 돈다
  test_unist_partial_top_element_is_target — 교체 조각의 최상위 요소가 교체 대상 id 로 다시 존재한다

네트워크 없음. 정적 HTML 구조 검사만 한다.
"""
from __future__ import annotations

from html.parser import HTMLParser
from unittest.mock import patch

import pytest

from bushexa.domain.stops import BusArrivalRow, StopSnapshot
from bushexa.domain.unist_board import BusCard, CardEntry, UnistBoardSnapshot
from bushexa.services import stop_cache as cache_mod
from bushexa.web.app import create_app

_VISIBLE = "document.visibilityState==='visible'"


def poll_trigger(seconds: int) -> str:
    """표준 폴링 트리거: 보일 때만 N초마다, 다시 보이면 즉시 1회."""
    return (
        f'every {seconds}s [{_VISIBLE}], '
        f'visibilitychange[{_VISIBLE}] from:document'
    )


class _Collector(HTMLParser):
    """요소의 (태그, 속성, 조상 id 목록) 을 모은다."""

    _VOID = {"meta", "link", "br", "img", "input", "hr", "source"}

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, str | None]] = []
        self.items: list[tuple[str, dict, list[str]]] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.items.append((tag, a, [i for _, i in self.stack if i]))
        if tag not in self._VOID:
            self.stack.append((tag, a.get("id")))

    def handle_endtag(self, tag):
        for k in range(len(self.stack) - 1, -1, -1):
            if self.stack[k][0] == tag:
                del self.stack[k:]
                break


def _parse(html: str) -> _Collector:
    c = _Collector()
    c.feed(html)
    return c


@pytest.fixture
def client(app_config_test):
    return create_app(app_config_test).test_client()


_UNIST = UnistBoardSnapshot(
    cards=[BusCard("513", "덕하 (시내) 방면", [CardEntry(text="08:30 출발 예정", source="timetable")], False)],
    bis_error=False,
)


def test_stops_partial_poll_only_when_visible(client):
    """정류장 조각의 10초 폴링은 탭이 보일 때만 돌고, 다시 보이면 곧바로 갱신한다."""
    cache_mod.clear_cache()
    snap = StopSnapshot(
        stop_id="196040234", stop_name="울산과학기술원 (경유)",
        rows=[BusArrivalRow("713", "명촌 (시내) 방면", "5분 30초", 330, "천상 (시내)", "T-1")],
        has_no_bus=False, long_gap=False, error=None, minutes_until=[5],
    )
    with patch("bushexa.web.routes.stops.get_stop_data", return_value=snap):
        html = client.get("/partial/stops?stop_id=196040234").get_data(as_text=True)
    cache_mod.clear_cache()
    pollers = [a for _, a, _ in _parse(html).items if a.get("id") == "stops-table"]
    assert len(pollers) == 1
    assert pollers[0]["hx-trigger"] == poll_trigger(10)


def test_unist_poller_survives_swap(client):
    """/unist 의 자동 갱신 요소는 교체 대상 밖에 남아 있어, 첫 교체 뒤에도 30초마다 계속 갱신한다."""
    with patch("bushexa.web.routes.unist_board.get_unist_board_data", return_value=_UNIST):
        html = client.get("/unist").get_data(as_text=True)
    items = _parse(html).items
    pollers = [(t, a, anc) for t, a, anc in items if "hx-trigger" in a and a.get("hx-get") == "/partial/unist"]
    assert len(pollers) == 1
    _, attrs, ancestors = pollers[0]
    assert attrs.get("id") != "unist-grid"
    assert "unist-grid" not in ancestors
    assert attrs["hx-target"] == "#unist-grid"
    assert attrs["hx-swap"] == "outerHTML"
    assert attrs["hx-trigger"] == poll_trigger(30)
    assert sum(1 for _, a, _ in items if a.get("id") == "unist-grid") == 1


def test_unist_partial_top_element_is_target(client):
    """/partial/unist 응답의 최상위 요소 id 는 unist-grid 라서, 교체 뒤에도 다음 교체 대상이 존재한다."""
    with patch("bushexa.web.routes.unist_board.get_unist_board_data", return_value=_UNIST):
        html = client.get("/partial/unist").get_data(as_text=True)
    items = _parse(html).items
    top = [a for _, a, anc in items if not anc and a.get("id")]
    assert top and top[0]["id"] == "unist-grid"
    assert not any("hx-trigger" in a for _, a, _ in items)
