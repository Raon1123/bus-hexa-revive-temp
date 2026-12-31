"""방학 기간 관리 화면과 공개 시간표 화면의 방학 표 표시. 네트워크 없음."""
from __future__ import annotations

import datetime
import json
from zoneinfo import ZoneInfo

import pytest

from bushexa.config import AppConfig
from bushexa.services.vacation_periods import VacationPeriodStore, default_vacation_path
from bushexa.time_utils import KSTClock
from bushexa.web.app import create_app

_CSRF = "test-csrf-token"
NOTICE = '<p class="vacation-notice">'


class _NoHolidays:
    def fetch(self, year, month):
        return []


def _table(time):
    return {day: {"UNIST": [time], "덕하": [time], "삼남": [time], "명촌": [time]} for day in ("0", "1", "2")}


@pytest.fixture
def env(tmp_path, monkeypatch):
    tt = tmp_path / "timetable"
    vac = tmp_path / "timetable_vacation"
    tt.mkdir()
    vac.mkdir()
    (tt / "513.json").write_text(json.dumps(_table("07:11")), encoding="utf-8")
    (tt / "713.json").write_text(json.dumps(_table("07:22")), encoding="utf-8")
    (vac / "713.json").write_text(json.dumps(_table("08:44")), encoding="utf-8")
    monkeypatch.setenv("BUSHEXA_TIMETABLE_DIR", str(tt))
    config = AppConfig(
        api_key="k", database_url=f"sqlite:///{tmp_path / 'x.db'}", session_secret="s",
        manager_password_path=tmp_path / "pw.txt", data_dir=tmp_path / "data",
        tz=ZoneInfo("Asia/Seoul"), log_level="DEBUG", log_dir=tmp_path / "logs",
    )
    return create_app(config), config


def _authed(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["admin_authed"] = True
        sess["csrf_token"] = _CSRF
    return client


def _store(config):
    return VacationPeriodStore(default_vacation_path(config.data_dir))


def _today_period(config):
    today = KSTClock().now().date()
    _store(config).add(today.isoformat(), (today + datetime.timedelta(days=1)).isoformat())


@pytest.mark.parametrize("url", ["/busno?bus=713&day=0&dep=UNIST", "/busno?bus=713&dep=UNIST",
                                 "/timetable?day=0", "/timetable"])
def test_public_timetable_shows_vacation_table_and_notice(env, url):
    """방학 기간에는 요일 탭을 골라도 방학 표를 보이고 '방학 시간표' 한 줄을 ko·en 으로 단다."""
    app, config = env
    client = app.test_client()
    assert NOTICE not in client.get(url).get_data(as_text=True)
    _today_period(config)
    ko = client.get(url).get_data(as_text=True)
    assert "44" in ko and NOTICE + "방학 시간표</p>" in ko
    assert NOTICE + "Vacation timetable</p>" in client.get(url + "&lang=en" if "?" in url else url + "?lang=en"
                                                           ).get_data(as_text=True)


def test_route_without_vacation_table_has_no_notice(env):
    """방학 표가 없는 노선의 화면에는 방학 표라고 적지 않는다."""
    app, config = env
    _today_period(config)
    html = app.test_client().get("/busno?bus=513&day=0&dep=덕하").get_data(as_text=True)
    assert NOTICE not in html


def test_admin_adds_and_deletes_period(env):
    """관리자 폼으로 기간을 추가·삭제하면 파일과 화면에 반영되고 감사 기록이 남는다."""
    app, config = env
    client = _authed(app)
    today = KSTClock().now().date().isoformat()
    form = {"csrf_token": _CSRF, "start": today, "end": today}

    html = client.get("/admin/timetable").get_data(as_text=True)
    assert "오늘 적용: 평상시 시간표" in html and "방학 표 받기" in html
    assert client.post("/admin/timetable/vacation/add", data=form).status_code == 302
    assert _store(config).load() == [{"start": today, "end": today}]
    html = client.get("/admin/timetable").get_data(as_text=True)
    assert "오늘 적용: 방학 시간표" in html
    assert "방학 기간입니다" in client.get("/admin/timetable/713").get_data(as_text=True)

    html = client.post("/admin/timetable/vacation/add", data=form, follow_redirects=True).get_data(as_text=True)
    assert "겹칩니다" in html and len(_store(config).load()) == 1

    assert client.post("/admin/timetable/vacation/delete", data=form).status_code == 302
    assert _store(config).load() == []
    audit = (config.data_dir / "audit_log.json").read_text(encoding="utf-8")
    assert "vacation.add" in audit and "vacation.delete" in audit


def test_admin_period_form_requires_login_and_csrf(env):
    """로그인하지 않았거나 CSRF 토큰이 틀리면 기간이 저장되지 않는다."""
    app, config = env
    form = {"start": "2026-07-01", "end": "2026-07-02"}
    anon = app.test_client()
    anon.post("/admin/timetable/vacation/add", data=form)
    assert _authed(app).post("/admin/timetable/vacation/add", data=form).status_code in (400, 403)
    assert _store(config).load() == []


def test_admin_preview_uses_vacation_table_for_the_date(env, no_network):
    """관리자의 날짜 미리보기도 그 날짜가 방학이면 방학 표를 보인다."""
    app, config = env
    app.config["_HOLIDAY_CLIENT"] = _NoHolidays()     # 미리보기는 공휴일 API 를 부르므로 대역을 넣는다
    _store(config).add("2026-07-01", "2026-07-31")
    client = _authed(app)
    assert "08:44" in client.get("/admin/special/preview?date=20260701").get_data(as_text=True)
    assert "08:44" not in client.get("/admin/special/preview?date=20260630").get_data(as_text=True)
