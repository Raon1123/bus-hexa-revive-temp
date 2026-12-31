"""A/B 화면에 머무른 시간 집계 — 구간 나누기, 받는 주소, 테스트끼리 섞이지 않음, 관리자 표.

네트워크 없음. 브라우저 쪽(ab_dwell.js)은 여기서 돌리지 않고 화면에 올바로 연결됐는지만 본다.
"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest

from bushexa.services import ab_dwell, route_map_ab, timetable_ab
from bushexa.time_utils import get_now
from bushexa.web.app import create_app

NAMES = {"a": "A", "b": "B"}
DAY = date(2026, 12, 31)


@pytest.fixture
def app(app_config_test):
    return create_app(app_config_test)


def _dwell_counts(app) -> dict:
    with sqlite3.connect(route_map_ab.db_path_for(app.config["BUSHEXA_CONFIG"])) as c:
        return dict(c.execute("SELECT event, n FROM route_map_ab_counter WHERE event LIKE '%dwell%'"))


@pytest.mark.parametrize("ms,bucket", [
    ("0", "lt5"), ("4999", "lt5"), ("5000", "lt10"), ("19999", "lt20"), ("29999", "lt30"),
    ("60000", "lt120"), ("299999", "lt300"), ("300000", "ge300"), ("999999999", "ge300"),
])
def test_bucket_edges(ms, bucket):
    """경계값은 위 구간에 든다(5.000초 → 5~10초). 아주 긴 값은 마지막 구간이다."""
    assert ab_dwell.event_from_form("tt_", {"e": "dwell", "v": "a", "ms": ms}) == f"tt_dwell_a_{bucket}"


@pytest.mark.parametrize("url", ["/info/event", "/timetable/event"])
@pytest.mark.parametrize("form", [
    {"e": "dwell", "v": "c", "ms": "10"}, {"e": "dwell", "v": "a"}, {"e": "dwell", "v": "a", "ms": "-1"},
    {"e": "dwell", "v": "a", "ms": "1.5"}, {"e": "dwell", "v": "a", "ms": "1" * 10},
    {"e": "dwell", "v": "a", "ms": "١"}, {"e": "tt_view_a"}, {"e": "tt_dwell_a_lt5"}, {"e": "dwell_a_lt5"}, {},
])
def test_bad_dwell_rejected(app, url, form):
    """형식이 틀린 값, 이벤트 이름을 직접 적은 요청은 400 이고 아무것도 세지 않는다."""
    assert app.test_client().post(url, data=form).status_code == 400
    assert _dwell_counts(app) == {}


def test_two_tests_are_counted_separately(app):
    """노선도와 시간표의 머무른 시간은 따로 쌓이고, 노출·전환 요약에는 나오지 않는다."""
    c = app.test_client()
    assert c.post("/info/event", data={"e": "dwell", "v": "a", "ms": "7000"}).status_code == 204
    assert c.post("/timetable/event", data={"e": "dwell", "v": "b", "ms": "45000"}).status_code == 204
    assert _dwell_counts(app) == {"dwell_a_lt10": 1, "tt_dwell_b_lt60": 1}
    path, today = route_map_ab.db_path_for(app.config["BUSHEXA_CONFIG"]), get_now().date()
    assert route_map_ab.summary(path, today)["daily"] == []
    assert timetable_ab.summary(path, today)["daily"] == []
    assert [a["recent"]["n"] for a in ab_dwell.summary(path, "", NAMES, today)["arms"]] == [1, 0]
    assert [a["recent"]["n"] for a in ab_dwell.summary(path, "tt_", NAMES, today)["arms"]] == [0, 1]


def test_summary_median_and_shares(tmp_path):
    """중앙값은 가운데 표본이 든 구간이고, 최근 7일과 전체를 나눈다. 표본이 없으면 비운다."""
    path = tmp_path / "ab.db"
    for bucket, n in (("lt5", 1), ("lt20", 2), ("ge300", 1)):
        for _ in range(n):
            ab_dwell.record(path, "tt_", f"tt_dwell_a_{bucket}", DAY)
    for _ in range(5):
        ab_dwell.record(path, "tt_", "tt_dwell_a_lt5", DAY - timedelta(days=7))  # 최근 7일 밖
    a, b = ab_dwell.summary(path, "tt_", NAMES, DAY)["arms"]
    assert (a["recent"]["n"], a["recent"]["median"]) == (4, "10~20초")
    assert a["recent"]["shares"] == [0.25, 0, 0.5, 0, 0, 0, 0, 0.25]
    assert (a["total"]["n"], a["total"]["median"]) == (9, "5초 미만")
    assert b["recent"]["n"] == 0 and b["recent"]["median"] is None
    with pytest.raises(ValueError):
        ab_dwell.record(path, "tt_", "dwell_a_lt5", DAY)


@pytest.mark.parametrize("page,url", [("/timetable?view=b", "/timetable/event"), ("/info?view=b", "/info/event")])
def test_pages_load_dwell_script(app, page, url):
    """두 화면은 지금 보여 준 방식과 보낼 주소를 스크립트에 넘긴다."""
    html = app.test_client().get(page).get_data(as_text=True)
    assert "js/ab_dwell.js" in html and f'data-url="{url}" data-variant="b"' in html


def test_counter_failure_is_ignored(app, monkeypatch):
    """집계 DB 를 쓰지 못해도 브라우저에는 204 를 준다."""
    def boom(*a, **k):
        raise sqlite3.OperationalError("locked")
    monkeypatch.setattr(ab_dwell, "record", boom)
    for url in ("/info/event", "/timetable/event"):
        assert app.test_client().post(url, data={"e": "dwell", "v": "a", "ms": "1"}).status_code == 204


def test_admin_dashboard_shows_dwell(app):
    """관리자 화면의 두 A/B 표 아래에 머무른 시간 중앙값과 구간 비율이 있다."""
    c = app.test_client()
    c.post("/timetable/event", data={"e": "dwell", "v": "b", "ms": "45000"})
    with c.session_transaction() as s:
        s["admin_authed"] = True
    html = c.get("/admin/").get_data(as_text=True)
    assert html.count("<h3>머무른 시간</h3>") == 2
    part = html[html.index('id="timetable-ab"'):]
    assert "<td>B 노선별</td><td class=\"num\">1</td><td>30초~1분</td>" in part
