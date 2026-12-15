"""W2 — 출발 게시판 라우트 (F01, TP-001).

GET /board        전체 페이지 (board.html extends _base.html)
GET /partial/board  HTMX 폴링 조각 (partial/board_table.html — <html> 없음)

자동 브라우저·AI 에이전트(User-Agent 표지, web/scrape_guard.ai_agent_marker)에는 교란 게시판을 보낸다 — _maybe_decoy.

도메인 호출: bushexa.domain.board.get_board_data(stop_id, clock, client=…, timetable_provider=…)
외부 API 실패는 도메인이 BoardSnapshot.error 필드로 처리 — 500 회피 (TP-001 §6).
"""

from __future__ import annotations

import logging

from flask import Blueprint, current_app, render_template, request

from bushexa.data.constants import UNIST_VIA_STOP_ID
from bushexa.domain.board import BoardSnapshot, get_board_data
from bushexa.domain.board_decoy import decoy_snapshot
from bushexa.services.board_support import arrival_client, timetable_provider_for
from bushexa.services.holiday_service import read_effective_holidays
from bushexa.services.via_editor import ViaEditor, default_via_path
from bushexa.time_utils import KSTClock
from bushexa.web.scrape_guard import ai_agent_marker, decoy_seed
from bushexa.web.timing import span

log = logging.getLogger("bushexa.web.routes.board")

# F01 §4.2 (TP-001): URL은 /board 와 /partial/board — url_prefix 사용 안 함
bp = Blueprint("board", __name__)

# F01 §3.1 / TP-001: 정류소 ID 고정 (UNIST 경유 정류장) — constants.py 단일 상수(E7)
_STOP_ID = UNIST_VIA_STOP_ID


def _build_snapshot():
    """도메인 get_board_data 호출. 의존성은 이 함수에서만 생성(테스트에서 이 함수 자체 또는
    get_board_data를 mock해 네트워크 없이 검증 가능)."""
    config = current_app.config["BUSHEXA_CONFIG"]
    clock = KSTClock()
    now = clock.now()
    today = now.date()

    # 공휴일 집합: 읽기 경로는 외부 API를 호출하지 않고 영속 캐시(holiday_cache.json) +
    # admin 지정(holidays.json)만 읽는다(로컬 파일 2회). API 갱신은 cache-refresh 워커 담당.
    # `holiday` 구간은 이제 파일 읽기뿐이라 cold/warm 모두 ~0ms 여야 한다.
    with span("holiday"):
        holiday_set = read_effective_holidays(config.data_dir)

    # 특별 시간표 적용: 오늘에 특별 에디션이 배정되어 있으면 provider를 교체.
    # 리뷰 E6: 기존 3벌의 복제 래퍼를 board_support.timetable_provider_for로 단일화.
    # D8 수정: board_support 내에서 FileNotFoundError도 잡아 부분 edition 폴백 보장.
    with span("special_tt"):
        timetable_provider = timetable_provider_for(config, today, holiday_set)

    with span("via"):
        via_overrides = ViaEditor(default_via_path(config.data_dir)).load()
    # ADR-010: 화면은 울산 API를 라이브 호출하지 않고 arrival poller가 채운 cache만 읽는다.
    # 리뷰 #8/E6: 매 요청 새 연결+PRAGMA 대신 워커 수명 재사용 연결 사용(board_support).
    with span("db_connect"):
        client = arrival_client(config)
    with span("domain"):
        return get_board_data(
            _STOP_ID,
            clock,
            client=client,
            timetable_provider=timetable_provider,
            via_overrides=via_overrides,
            holiday_set=holiday_set,
        )


def _maybe_decoy(snapshot: BoardSnapshot) -> tuple[BoardSnapshot, bool]:
    """자동 브라우저·AI 에이전트 요청이면 (교란 스냅샷, True), 아니면 (그대로, False).

    /board·/partial/board·/lite 가 함께 쓴다. HTMX 폴링도 같은 User-Agent 를 싣고 오므로
    조각 응답도 교란해야 15초 뒤 진짜 행이 돌아오지 않는다. seed 는 분 단위라 같은 분의
    새로고침·폴링은 같은 표를 본다.
    """
    config = current_app.config["BUSHEXA_CONFIG"]
    marker = ai_agent_marker(request.headers.get("User-Agent")) if config.scrape_decoy else None
    if marker is None:
        return snapshot, False
    with span("decoy"):
        seed = decoy_seed(config.session_secret, KSTClock().now())
        decoy = decoy_snapshot(snapshot, seed)
    # 쿼리까지 남긴다 — scripts/check_scrape_decoy.sh 가 자기 점검 요청(_probe=)을 집계에서 뺀다.
    log.info("자동 브라우저 요청(%s)에 교란 게시판 응답: %s", marker, request.full_path.rstrip("?"))
    return decoy, True


@bp.route("/board", methods=["GET"])
def departure_board() -> str:
    """출발 게시판 전체 페이지."""
    snapshot, scrape_decoy = _maybe_decoy(_build_snapshot())
    with span("render"):
        return render_template("board.html", snapshot=snapshot, scrape_decoy=scrape_decoy)


@bp.route("/partial/board", methods=["GET"])
def departure_board_partial():
    """HTMX 폴링 대상 — 테이블 조각만 반환. <html> 태그 없음 (TP-001 §8)."""
    snapshot, scrape_decoy = _maybe_decoy(_build_snapshot())
    with span("render"):
        return render_template(
            "partial/board_table.html", snapshot=snapshot, scrape_decoy=scrape_decoy,
        )
