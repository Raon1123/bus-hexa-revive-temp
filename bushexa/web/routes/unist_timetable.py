"""W7 — 전체 시간표 라우트 (F08, TP-005).

GET /timetable?day=&view=   day=0 평일, 1=토, 2=일/공휴일. 없으면 오늘(지난 시각·다음 버스를 표시하고 60초마다 갱신).
                            보기 방식은 A(시간순)·B(노선별 열) 중 하나: ?view=a|b > 쿠키 > 무작위.
                            노출·전환을 센다(services/timetable_ab).
POST /timetable/event        브라우저가 보내는 머무른 시간(services/ab_dwell).
GET /partial/timetable      HTMX 60초 갱신 조각(오늘만). A/B 노출로 세지 않고 쿠키도 건드리지 않는다.

도메인 호출: bushexa.domain.unist_timetable.get_full_timetable_data(weekday, clock, timetable_provider=...)
노선 색은 .route-{N}(글자)·.bus-{N}(색 표식) CSS 클래스로 적용; 인라인 style="color:" 금지.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3

from flask import Blueprint, abort, current_app, make_response, render_template, request

from bushexa.domain.unist_timetable import get_full_timetable_data
from bushexa.services import ab_dwell, timetable_ab
from bushexa.services.board_support import regular_timetable_provider, timetable_provider_for
from bushexa.services.holiday_service import read_effective_holidays
from bushexa.services.leg_profile import default_profile_path, load_profile
from bushexa.time_utils import KSTClock, get_weekday

log = logging.getLogger("bushexa.web.routes.unist_timetable")

bp = Blueprint("unist_timetable", __name__)

VIEW_COOKIE = "timetable_view"
_VIEW_COOKIE_MAX_AGE = 60 * 60 * 24 * 90


def _context(raw_day: str | None) -> dict:
    """템플릿 변수. raw_day 가 None 이면 오늘 시간표."""
    clock = KSTClock()
    today = clock.now().date()
    config = current_app.config["BUSHEXA_CONFIG"]

    # 공휴일 집합: 읽기 경로는 외부 API 미호출 — 영속 캐시 + admin 지정만 읽는다
    # (cache-refresh 워커가 새벽에 갱신).
    holiday_set = read_effective_holidays(config.data_dir)
    today_day = get_weekday(today, holiday_set)

    if raw_day is None:
        day = today_day
    else:
        try:
            day = int(raw_day)
        except ValueError:
            day = 0  # 범위 오류는 도메인이 0으로 보정

    # 특별 시간표: ?day 미지정(오늘)에 배정된 에디션이 있으면 provider 교체.
    # 리뷰 E6: 기존 복제 래퍼를 board_support.timetable_provider_for로 단일화.
    # raw_day 지정 시 특별편을 적용하지 않고, 방학 여부만 오늘 날짜로 정한다.
    if raw_day is None:
        timetable_provider = timetable_provider_for(config, today, holiday_set)
    else:
        timetable_provider = regular_timetable_provider(config, today)

    snapshot = get_full_timetable_data(
        weekday=day,
        clock=clock,
        timetable_provider=timetable_provider,
        is_today=raw_day is None,
        leg_profile=load_profile(default_profile_path(config.data_dir)),
    )
    return {
        "snapshot": snapshot,
        "today_day": today_day,
        "vacation_shown": bool(getattr(timetable_provider, "vacation_hits", None)),
    }


@bp.route("/timetable", methods=["GET"])
def timetable_page():
    """전체 시간표 페이지. 요일·보기 방식 전환은 GET 링크."""
    config = current_app.config["BUSHEXA_CONFIG"]
    today = KSTClock().now().date()

    asked = request.args.get("view")
    remembered = request.cookies.get(VIEW_COOKIE)
    if asked in timetable_ab.VARIANTS:
        variant = asked
        if remembered in timetable_ab.VARIANTS and remembered != asked:
            _count(config, f"tt_switch_to_{asked}", today)
    elif remembered in timetable_ab.VARIANTS:
        variant = remembered
    else:
        variant = secrets.choice(timetable_ab.VARIANTS)
    _count(config, f"tt_view_{variant}", today)

    resp = make_response(render_template(
        "unist_timetable.html", variant=variant, **_context(request.args.get("day"))))
    resp.set_cookie(VIEW_COOKIE, variant, max_age=_VIEW_COOKIE_MAX_AGE,
                    samesite="Lax", secure=config.session_cookie_secure)
    return resp


@bp.route("/partial/timetable", methods=["GET"])
def timetable_partial() -> str:
    """오늘 시간표 조각. 방식은 페이지가 ?view= 로 알려 준다(쿠키가 없어도 방식이 바뀌지 않게)."""
    view = request.args.get("view")
    variant = view if view in timetable_ab.VARIANTS else timetable_ab.VARIANTS[0]
    return render_template("partial/timetable.html", variant=variant, **_context(None))


@bp.route("/timetable/event", methods=["POST"])
def timetable_event():
    """머무른 시간 1건(sendBeacon). 형식이 틀리면 400, 기록 실패는 로그 후 204."""
    event = ab_dwell.event_from_form(ab_dwell.TIMETABLE, request.form)
    if event is None:
        abort(400)
    _count(current_app.config["BUSHEXA_CONFIG"], event, KSTClock().now().date(), _record_dwell)
    return "", 204


def _record_dwell(db_path, event: str, today) -> None:
    ab_dwell.record(db_path, ab_dwell.TIMETABLE, event, today)


def _count(config, event: str, today, record=None) -> None:
    # 카운터는 부가 기능이다. DB·파일 오류로 페이지를 깨뜨리지 않되 반드시 로그한다.
    try:
        (record or timetable_ab.record)(timetable_ab.db_path_for(config), event, today)
    except (OSError, sqlite3.Error):
        log.exception("timetable_ab 기록 실패: %s", event)
