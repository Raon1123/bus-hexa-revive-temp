"""/timetable 의 두 보기 방식(A 시간순·B 노선별)과 A/B 집계, 60초 갱신 조각, 글자색 대비.

네트워크 없음. 시간표는 라우트의 provider 를 바꿔 넣은 작은 표를 쓴다.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import bushexa.web.routes.unist_timetable as route_mod
from bushexa.services import route_map_ab, timetable_ab
from bushexa.web.app import create_app
from tests.conftest import FakeClock
from tests.domain.test_unist_timetable_today import _provider
from tests.web.test_poll_visibility import poll_trigger

_STATIC = Path(route_mod.__file__).parents[1] / "static"


@pytest.fixture
def app(app_config_test, monkeypatch):
    clock = FakeClock(datetime(2026, 6, 1, 8, 30, tzinfo=ZoneInfo("Asia/Seoul")))  # 월요일
    monkeypatch.setattr(route_mod, "KSTClock", lambda: clock)
    monkeypatch.setattr(route_mod, "timetable_provider_for", lambda *a: _provider)
    monkeypatch.setattr(route_mod, "regular_timetable_provider", lambda *a: _provider)
    return create_app(app_config_test)


def _get(client, url):
    r = client.get(url)
    assert r.status_code == 200, url
    return r.get_data(as_text=True)


def _counts(app) -> dict:
    with sqlite3.connect(route_map_ab.db_path_for(app.config["BUSHEXA_CONFIG"])) as c:
        return dict(c.execute("SELECT event, SUM(n) FROM route_map_ab_counter GROUP BY event"))


def test_first_visit_random_then_cookie(app, monkeypatch):
    """첫 방문은 무작위로 정하고 쿠키로 유지한다. 보여 줄 때마다 노출을 센다."""
    monkeypatch.setattr(route_mod.secrets, "choice", lambda seq: "b")
    c = app.test_client()
    r = c.get("/timetable")
    assert "timetable_view=b" in "".join(r.headers.getlist("Set-Cookie"))
    assert "tt-cols" in r.get_data(as_text=True)
    monkeypatch.setattr(route_mod.secrets, "choice", lambda seq: "a")
    assert "tt-cols" in _get(c, "/timetable?day=1")
    assert _counts(app) == {"tt_view_b": 2}


def test_switch_counted_once_and_keeps_day(app):
    """다른 방식으로 넘어갈 때만 전환 1회를 센다. 전환 링크는 고른 요일을 유지한다."""
    c = app.test_client()
    html = _get(c, "/timetable?day=1&view=a")
    assert 'href="/timetable?day=1&amp;view=b"' in html
    _get(c, "/timetable?day=1&view=b")
    _get(c, "/timetable?day=1&view=b")
    _get(c, "/timetable?view=<x>")  # 모르는 값은 쿠키를 따른다
    assert _counts(app) == {"tt_view_a": 1, "tt_view_b": 3, "tt_switch_to_b": 1}


def test_refresh_fragment_is_not_an_exposure(app):
    """60초 갱신 조각은 페이지와 같은 방식을 그리되 노출로 세지 않고 방식 쿠키도 남기지 않는다."""
    c = app.test_client()
    html = _get(c, "/timetable?view=b")
    assert 'hx-get="/partial/timetable?view=b"' in html and poll_trigger(60) in html.replace("&#39;", "'")
    r = app.test_client().get("/partial/timetable?view=b")
    frag = r.get_data(as_text=True)
    assert "tt-cols" in frag and "<html" not in frag
    assert "timetable_view" not in "".join(r.headers.getlist("Set-Cookie"))
    assert _counts(app) == {"tt_view_b": 1}


def test_fold_switch_outside_refreshed_area(app):
    """지난 시간 펼침 스위치는 갱신되는 영역 앞에 있어 갱신 뒤에도 상태가 남는다."""
    html = _get(app.test_client(), "/timetable?view=a")
    assert html.index('id="tt-fold"') < html.index('id="tt-live"')
    assert 'id="tt-fold"' not in _get(app.test_client(), "/partial/timetable?view=a")


@pytest.mark.parametrize("view", ["a", "b"])
def test_both_views_show_same_departures(app, view):
    """두 방식 모두 같은 출발 5편을 보이고, 다음 버스는 노선마다 하나씩 강조하며 글자로도 알린다."""
    html = _get(app.test_client(), f"/timetable?view={view}")
    table = html[html.index("<tbody>"):html.index("</tbody>")]
    assert len(re.findall(r'class="tt-dep[ "]', table)) == 5
    assert table.count("is-next") == 2 and table.count("다음 버스") == 2
    assert table.count('class="tt-dep is-past"') + len(re.findall(r'tt-dep route-\d+ is-past', table)) == 2
    assert "오늘 운행 끝" in html  # 1413 은 07:00 한 편뿐
    assert 'style="' not in table


def test_other_day_is_static(app):
    """요일을 고른 화면은 자동 갱신·다음 출발이 없고, 오늘 요일 칩은 day 없는 주소로 돌아간다."""
    html = _get(app.test_client(), "/timetable?day=1&view=a")
    assert "/partial/timetable" not in html and "tt-upcoming" not in html
    assert '<a href="/timetable" class="day-btn">평일 · 오늘</a>' in html


def test_english_page_has_no_korean_in_timetable(app):
    """영어 화면의 시간표 영역에는 번역되지 않은 한글이 남지 않는다."""
    c = app.test_client()
    for view in ("a", "b"):
        _get(c, "/timetable?lang=en")
        assert not re.findall(r"[가-힣]+", re.sub(r"\{#.*?#\}", "", _get(c, f"/partial/timetable?view={view}")))


def test_counters_do_not_mix_with_route_map(app):
    """같은 표를 써도 /info 집계에 섞이지 않고, 브라우저가 /info/event 로 시간표 노출을 부풀릴 수 없다."""
    c = app.test_client()
    _get(c, "/timetable?view=a")
    assert c.post("/info/event", data={"e": "tt_view_a"}).status_code == 400
    path, today = route_map_ab.db_path_for(app.config["BUSHEXA_CONFIG"]), date(2026, 6, 1)
    info = route_map_ab.summary(path, today)
    assert info["daily"] == [] and {r["event"] for r in info["rows"]} == set(route_map_ab.EVENTS)
    assert [a["recent"]["views"] for a in timetable_ab.summary(path, today)["arms"]] == [1, 0]
    with pytest.raises(ValueError):
        timetable_ab.record(path, "view_a", today)


def test_counter_failure_does_not_break_page(app, monkeypatch):
    """집계 DB 를 쓰지 못해도 시간표는 보인다."""
    def boom(*a):
        raise sqlite3.OperationalError("locked")
    monkeypatch.setattr(timetable_ab, "record", boom)
    assert "timetable-grid" in _get(app.test_client(), "/timetable")


def test_admin_dashboard_shows_timetable_ab(app):
    """관리자 화면에 시간표 방식별 노출·전환 표가 있다."""
    c = app.test_client()
    _get(c, "/timetable?view=a")
    _get(c, "/timetable?view=b")
    with c.session_transaction() as s:
        s["admin_authed"] = True
    html = _get(c, "/admin/")
    part = html[html.index('id="timetable-ab"'):]
    assert "A 시간순" in part and "tt_switch_to_b" in part


def _contrast(a: str, b: str) -> float:
    def lum(h):
        ch = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        ch = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in ch]
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_ink_colors_are_readable():
    """작은 노선 번호까지 읽히도록 글자색은 흰 바탕·지금 시 행에서 모두 대비 4.5 이상, 표식 색은 노선색과 같다."""
    css = (_STATIC / "css" / "timetable.css").read_text(encoding="utf-8")
    base = (_STATIC / "style.css").read_text(encoding="utf-8")
    inks = dict(re.findall(r"\.route-(\d+)\s*\{ --route-ink: (#\w{6}); \}", css))
    marks = dict(re.findall(r"\.bus-(\d+)\s*\{ background-color: (#\w{6}); \}", css))
    now_bg = re.search(r"tr\.is-now \{ background: (#\w{6});", css).group(1)
    assert set(inks) == set(marks) == {"513", "713", "743", "753", "1115", "1413"}
    assert marks == dict(re.findall(r"\.route-(\d+)\s*\{ --route: (#\w{6}); \}", base))
    for busno, ink in inks.items():
        for bg in ("#ffffff", "#fafafa", now_bg):
            assert _contrast(ink, bg) >= 4.5, (busno, bg)
    assert _contrast("#666666", now_bg) >= 4.5  # 지난 시각
