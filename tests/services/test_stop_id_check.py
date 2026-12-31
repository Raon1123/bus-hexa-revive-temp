"""정류장 ID 점검 — 비교 함수, 저장 규칙, 주 1회 간격, 워커 격리, CLI, 관리자 화면 (네트워크 없음)."""
from __future__ import annotations

import json
from datetime import datetime

import pytest

from bushexa.api_clients.errors import ParseError, TagoError
from bushexa.api_clients.tago import RouteStop, TagoClient
from bushexa.data.constants import (
    PASSAGE_TRIP_ROUTES,
    STOP_CHECK_UNSERVED,
    STOP_IDS,
    TRACKED_ROUTES,
    VIA_STATION_ROUTES,
)
from bushexa.domain.stop_id_check import Expected, compare, expected_from_constants
from bushexa.services.stop_id_check import check_path, is_due, load_check, run_check
from bushexa.time_utils import KST

ROUTES = {**PASSAGE_TRIP_ROUTES, **TRACKED_ROUTES, **VIA_STATION_ROUTES}
OLD, NEW, ROUTE = "194019014", "199000122", "194000106"   # 옛 꽃바위(기점) → 새 ID, 1115 UNIST 방면


class _Clock:
    def __init__(self, day=1):
        self._now = datetime(2026, 12, day, 2, 30, tzinfo=KST)

    def now(self):
        return self._now


def _matching_lists() -> dict:
    """constants 의 기대와 정확히 맞는 가짜 TAGO 목록(지금 서지 않는 정류장은 넣지 않는다)."""
    lists: dict[str, dict] = {rid: {} for rid in ROUTES}
    expected = [e for e in expected_from_constants()
                if e.route_id in lists and (e.route_id, e.stop_id) not in STOP_CHECK_UNSERVED]
    for e in expected:
        if e.order is not None:
            lists[e.route_id][e.order] = e.stop_id
    for e in expected:
        if e.stop_id not in lists[e.route_id].values():
            lists[e.route_id][1000 + len(lists[e.route_id])] = e.stop_id
    # 노선과 짝이 없는 목록의 정류장은 어느 노선에든 있으면 된다.
    used = {s for stops in lists.values() for s in stops.values()} | {s for _r, s in STOP_CHECK_UNSERVED}
    for n, stop in enumerate(sorted(set(STOP_IDS) - used)):
        lists[ROUTE][5000 + n] = stop
    return {rid: [RouteStop(order, stop, STOP_IDS.get(stop, stop)) for order, stop in sorted(stops.items())]
            for rid, stops in lists.items()}


def _replaced(lists, old, new) -> dict:
    return {rid: [RouteStop(s.node_ord, new if s.node_id == old else s.node_id, s.node_name) for s in stops]
            for rid, stops in lists.items()}


class _Client:
    def __init__(self, lists, fail=()):
        self.lists, self.fail, self.calls = lists, set(fail), []

    def fetch_all_route_stops(self, route_id):
        self.calls.append(route_id)
        if route_id in self.fail:
            raise TagoError("99", "요청 실패 http://x?serviceKey=SECRET123&a=1")
        return self.lists[route_id]


def _cmp(lists, expected=None, names=None):
    return compare(lists, expected or expected_from_constants(), targets=ROUTES, route_meta=ROUTES,
                   names=names)


def test_matching_lists_produce_nothing():
    """실제 목록이 constants 와 맞으면 불일치도 확인 필요도 0건이어야 한다(거짓 경고 방지)."""
    assert _cmp(_matching_lists()) == ([], [])


def test_retired_id_reports_mismatch_with_candidate():
    """옛 꽃바위 ID 를 기대하는데 목록에는 새 ID 만 있으면 불일치 한 줄과 새 ID 후보가 나와야 한다."""
    lists = {ROUTE: [RouteStop(1, NEW, "꽃바위"), RouteStop(2, "1", "다른 곳")]}
    mismatches, to_check = _cmp(
        lists, [Expected(ROUTE, OLD, "ROUTEID"), Expected(ROUTE, OLD, "KTX_LEGS[x]")],
        names={OLD: "꽃바위 (기점)"})
    assert to_check == []                     # 조회하지 않은 노선이 있으면 짝 없는 목록은 보지 않는다
    [row] = mismatches
    assert (row["stop_id"], row["kind"], row["sources"]) == (OLD, "missing", ["ROUTEID", "KTX_LEGS[x]"])
    assert [c["stop_id"] for c in row["candidates"]] == [NEW]


def test_order_shift_is_a_mismatch_and_repeated_stop_is_not():
    """통과 기록 상수의 순번과 실제 순번이 다르면 불일치, 같은 정류장이 두 번 서고 한 번이 맞으면 정상."""
    lists = {ROUTE: [RouteStop(5, "A", "가"), RouteStop(9, "A", "가")]}
    assert _cmp(lists, [Expected(ROUTE, "A", "PASSAGE_TRIP_ROUTES", 9)])[0] == []
    [row] = _cmp(lists, [Expected(ROUTE, "A", "PASSAGE_TRIP_ROUTES", 4)])[0]
    assert (row["kind"], row["expected_order"], row["actual_orders"]) == ("order", 4, [5, 9])


def test_unpaired_stop_missing_everywhere_is_only_to_check():
    """노선과 짝이 없는 목록의 정류장이 어느 노선에도 없으면 '확인 필요'이고 불일치가 아니다."""
    mismatches, to_check = _cmp(_matching_lists(),
                                [*expected_from_constants(), Expected(None, "555", "SERACH_STOPS")])
    assert mismatches == [] and [r["stop_id"] for r in to_check] == ["555"]


def test_failed_route_is_unchecked_not_a_mismatch(app_config_test):
    """노선 하나의 조회 실패는 '확인 못 함'으로만 남고, 저장 파일에 API 키가 들어가지 않는다."""
    client = _Client(_matching_lists(), fail={ROUTE})
    result = run_check(app_config_test, client=client, clock=_Clock())
    assert result["ok"] and result["mismatches"] == [] and result["to_check"] == []
    assert [u["route_id"] for u in result["unchecked"]] == [ROUTE]
    assert client.calls == [*ROUTES, ROUTE]        # 실패한 노선만 한 번 더 부른다
    saved = check_path(app_config_test.data_dir).read_text(encoding="utf-8")
    assert "SECRET123" not in saved and load_check(app_config_test.data_dir)["route_count"] == len(ROUTES)


def test_majority_failure_keeps_previous_result(app_config_test):
    """절반 넘게 실패하면 직전 결과를 덮지 않고 실패 시각만 더한다."""
    lists = _replaced(_matching_lists(), NEW, "888")
    run_check(app_config_test, client=_Client(lists), clock=_Clock(1))
    before = load_check(app_config_test.data_dir)
    assert before["mismatches"]
    result = run_check(app_config_test, clock=_Clock(9),
                       client=_Client(lists, fail=list(ROUTES)[: len(ROUTES) // 2 + 1]))
    after = load_check(app_config_test.data_dir)
    assert not result["ok"]
    assert after.pop("last_failed_at").startswith("2026-12-09") and after == before


def test_runs_again_only_after_seven_days(app_config_test):
    """마지막 성공에서 6일이면 건너뛰고 7일이면 다시 점검한다."""
    from bushexa.crawler.cache_refresh import refresh_stop_ids

    client = _Client(_matching_lists())
    assert is_due(app_config_test.data_dir, _Clock(1))
    for day, runs in ((1, 1), (7, 1), (8, 2)):
        refresh_stop_ids(app_config_test, client=client, clock=_Clock(day))
        assert len(client.calls) == runs * len(ROUTES)


def test_unchecked_route_is_checked_again_the_next_day(app_config_test):
    """확인 못 한 노선이 남은 점검은 7일을 기다리지 않고 다음 날 다시 한다(같은 날에는 하지 않는다)."""
    run_check(app_config_test, client=_Client(_matching_lists(), fail={ROUTE}), clock=_Clock(1))
    assert not is_due(app_config_test.data_dir, _Clock(1)) and is_due(app_config_test.data_dir, _Clock(2))


def test_check_failure_is_isolated_from_other_refreshes(monkeypatch):
    """정류장 점검이 터져도 refresh_all 은 예외를 올리지 않고 시간표는 갱신하며, 부팅 때는 점검하지 않는다."""
    from bushexa.crawler import cache_refresh

    calls = []
    monkeypatch.setattr(cache_refresh, "refresh_holidays", lambda *a, **k: set())
    monkeypatch.setattr(cache_refresh, "refresh_rail", lambda *a, **k: None)
    monkeypatch.setattr(cache_refresh, "refresh_timetables", lambda *a, **k: calls.append("tt") or {})

    def bad(*a, **k):
        calls.append("stop")
        raise RuntimeError("boom")

    monkeypatch.setattr(cache_refresh, "refresh_stop_ids", bad)
    cache_refresh.refresh_all(None, do_timetable=False)
    cache_refresh.refresh_all(None, do_timetable=True)
    assert calls == ["tt", "stop"]


def _page(total, *stops):
    items = [{"nodeid": f"USB{i}", "nodenm": str(i), "nodeord": i} for i in stops]
    return {"response": {"header": {"resultCode": "00"},
                         "body": {"totalCount": total, "items": {"item": items} if items else ""}}}


def test_client_pages_until_total_and_rejects_truncated_list(monkeypatch):
    """경유 정류장이 한 페이지를 넘으면 이어 받고, 끝내 모자라면 잘린 목록 대신 오류를 올린다."""
    client = TagoClient("k")
    pages = iter([_page(3, 1, 2), _page(3, 3)])
    monkeypatch.setattr(client, "_get_json", lambda url, params: next(pages))
    assert [s.node_ord for s in client.fetch_all_route_stops("1", rows=2)] == [1, 2, 3]
    pages = iter([_page(3, 1, 2), _page(3, 1, 2)])
    with pytest.raises(ParseError):
        client.fetch_all_route_stops("1", rows=2)


@pytest.mark.parametrize("case, code", [("match", 0), ("mismatch", 1), ("partial", 2), ("down", 2)])
def test_cli_exit_codes(app_config_test, monkeypatch, capsys, case, code):
    """CLI 는 일치 0, 불일치 1, 조회 실패(일부·대부분) 2 로 끝나고 결과를 파일에도 남긴다."""
    from bushexa import cli

    lists = _replaced(_matching_lists(), NEW, "888") if case == "mismatch" else _matching_lists()
    fail = {"partial": [ROUTE], "down": list(ROUTES)}.get(case, [])
    client = _Client(lists, fail=fail)
    monkeypatch.setattr(cli, "_load_config", lambda: app_config_test)
    monkeypatch.setattr("bushexa.api_clients.tago.TagoClient", lambda key: client)
    monkeypatch.setattr("bushexa.logging_setup.setup_logging", lambda **k: None)
    assert cli.main(["check-stop-ids"]) == code
    out = capsys.readouterr().out
    assert "SECRET123" not in out
    assert ("888" in out) == (case == "mismatch")
    assert check_path(app_config_test.data_dir).exists()


def test_admin_dashboard_shows_result_and_public_pages_do_not(tmp_path, app_config_test):
    """관리자 대시보드에 점검 시각·불일치 수·후보가 보이고, 점검 기록이 없으면 그렇게 적는다."""
    from bushexa.web.app import create_app

    app = create_app(app_config_test)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["admin_authed"] = True
    assert "기록 없음" in client.get("/admin/").data.decode()
    row = {"route_id": ROUTE, "bus": "1115", "direction": "UNIST 방면", "stop_id": OLD,
           "name": "꽃바위 (기점)", "kind": "missing", "expected_order": None, "actual_orders": [],
           "candidates": [{"stop_id": NEW, "name": "꽃바위", "order": 1}], "sources": ["ROUTEID"]}
    path = check_path(app_config_test.data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"checked_at": "2026-12-01T02:30:00+09:00", "route_count": 26,
                                "unchecked": [], "mismatches": [row], "to_check": []}), encoding="utf-8")
    html = client.get("/admin/").data.decode()
    assert "2026-12-01T02:30" in html and OLD in html and NEW in html and "ROUTEID" in html
    assert OLD not in client.get("/lite").data.decode()
