"""W4 시간표 재크롤 (F10). 기대값은 주입한 페이지·totalCnt에서 직접 도출(E-13)."""
from __future__ import annotations

import json
import logging

import pytest
import requests

from bushexa.api_clients.ulsan_bis import TimetableRow
from bushexa.crawler.timetable_crawl import (
    ProgressEvent,
    TimetableCrawlError,
    crawl_all_timetables,
    crawl_route_day,
)

BUSNOS = {"513", "713", "743", "753", "1115", "1413", "5001", "1224", "523", "318", "314", "327", "413", "543"}   # 5001·1224·523 등: 수집 전용(EXTRA_TIMETABLE_BUSES·VIA_STATION_ROUTES)


class FakeTimetableClient:
    """page=1에 고정 행과 totalCnt를 돌려주는 시간표 client 대역. 요청 페이지를 기록한다."""

    def __init__(self, rows, total=None):
        self._rows = list(rows)
        self._total = total if total is not None else len(rows)
        self.requested: list[tuple[str, int, int]] = []

    def fetch_timetable_page(self, route_no, day_of_week, *, page=1, rows=50):
        self.requested.append((str(route_no), day_of_week, page))
        if page == 1:
            # 순환 노선(413·543)은 BIS 방향 3 — 방향 1 행을 본선 순환(CLASS 0) 방향 3 으로도 내려 준다(다른 노선은 무시).
            loop_rows = ([TimetableRow(r.time, 3, "0") for r in self._rows if r.direction == 1]
                         if str(route_no) in ("413", "543") else [])
            return list(self._rows) + loop_rows, self._total
        return [], self._total


def test_writes_five_routes(tmp_path):
    """mock 시간표 응답으로 재크롤을 돌리면 UNIST 6개 노선 + 5001·1224 JSON이 atomic하게 기록되고 각 파일이
    valid JSON(요일 키 0/1/2)인지 검증한다."""
    client = FakeTimetableClient([TimetableRow("05:30", 1), TimetableRow("06:15", 2)], total=2)

    written = crawl_all_timetables(client, out_dir=tmp_path)

    assert set(written) == BUSNOS
    for busno in BUSNOS:
        path = tmp_path / f"{busno}.json"
        assert path.exists()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert set(data.keys()) == {"0", "1", "2"}  # 평일/토/일·공휴일


def test_progress_callback():
    """on_progress에 수집 리스트를 주면 페이지마다 ProgressEvent(route, day, page)가 순서대로
    전달되는지 검증한다(2페이지 분량)."""
    events: list[ProgressEvent] = []
    client = FakeTimetableClient([TimetableRow("05:30", 1)], total=75)  # 75 > 50 → 2페이지

    crawl_route_day(client, "713", 0, rows=50, on_progress=events.append)

    assert [(e.route, e.day, e.page) for e in events] == [("713", 0, 1), ("713", 0, 2)]


def test_pagination_no_off_by_one():
    """totalCount가 페이지 크기의 정확한 배수(100/50)일 때 마지막 빈 페이지를 추가 요청하지
    않는지 검증한다 — F10 결함5 회귀."""
    client = FakeTimetableClient([TimetableRow("05:30", 1)], total=100)

    crawl_route_day(client, "713", 0, rows=50)

    pages = [p for (_r, _d, p) in client.requested]
    assert pages == [1, 2]  # 3페이지(빈 페이지)를 요청하지 않음


def test_atomic_write_on_failure(tmp_path, monkeypatch):
    """쓰기 도중 예외(os.replace 실패)를 주입하면 기존 JSON이 손상되지 않고 보존되는지 검증한다.

    크롤은 직접 open-truncate 하지 않고 fileio.atomic_write_json(임시파일+rename)에 위임하므로,
    rename 실패 시 원본이 그대로 남아야 한다.
    """
    sentinel = tmp_path / "513.json"
    sentinel.write_text('{"sentinel": true}', encoding="utf-8")

    def _boom(*a, **k):
        raise OSError("rename failed")

    monkeypatch.setattr("bushexa.fileio.os.replace", _boom)
    client = FakeTimetableClient([TimetableRow("05:30", 1)], total=1)

    try:
        crawl_all_timetables(client, out_dir=tmp_path)
    except OSError:
        pass  # 첫 노선(513) 기록에서 rename 실패가 전파된다(쓰기 오류는 격리 대상 아님)

    assert json.loads(sentinel.read_text(encoding="utf-8")) == {"sentinel": True}


class FlakyTimetableClient(FakeTimetableClient):
    """처음 ``fail_first``회 호출은 일시 네트워크 오류를 던지는 client 대역(ADR-013 재시도 검증)."""

    def __init__(self, rows, total=None, *, fail_first=0):
        super().__init__(rows, total)
        self._remaining_failures = fail_first

    def fetch_timetable_page(self, route_no, day_of_week, *, page=1, rows=50):
        if self._remaining_failures > 0:
            self._remaining_failures -= 1
            self.requested.append((str(route_no), day_of_week, page))
            raise requests.exceptions.ReadTimeout("read timed out")
        return super().fetch_timetable_page(route_no, day_of_week, page=page, rows=rows)


def test_retry_recovers_from_transient_error():
    """일시 오류 2회 후 성공하면 백오프(1s, 2s) 재시도로 결과를 얻는지 검증한다 — ADR-013 결정 4."""
    client = FlakyTimetableClient([TimetableRow("05:30", 1)], total=1, fail_first=2)
    sleeps: list[float] = []

    rows = crawl_route_day(client, "713", 0, attempts=3, sleep=sleeps.append)

    assert [r.time for r in rows] == ["05:30"]
    assert sleeps == [1, 2]  # 지수 백오프, 무한 즉시 재시도 금지


def test_retry_exhausted_raises():
    """재시도 상한(3회) 초과 시 마지막 네트워크 예외가 전파되는지 검증한다."""
    client = FlakyTimetableClient([TimetableRow("05:30", 1)], total=1, fail_first=3)

    with pytest.raises(requests.exceptions.ReadTimeout):
        crawl_route_day(client, "713", 0, attempts=3, sleep=lambda _s: None)


class OneRouteDownClient(FakeTimetableClient):
    """특정 노선만 항상 네트워크 오류를 던지는 client 대역(노선 격리 검증)."""

    def __init__(self, rows, total=None, *, down_route="513"):
        super().__init__(rows, total)
        self._down_route = down_route

    def fetch_timetable_page(self, route_no, day_of_week, *, page=1, rows=50):
        if str(route_no) == self._down_route:
            raise requests.exceptions.ConnectTimeout("connection timed out")
        return super().fetch_timetable_page(route_no, day_of_week, page=page, rows=rows)


def test_one_route_failure_isolated(tmp_path):
    """한 노선(513)이 계속 실패해도 나머지 노선은 기록되고, 실패 노선 파일은 쓰지 않으며,
    종료 시 TimetableCrawlError로 부분 실패를 집계 보고하는지 검증한다 — ADR-013 결정 2.

    2026-06-05 울산 API 간헐 무응답 실측 회귀: 기존엔 첫 실패가 전체 스윕을 중단시켰다."""
    sentinel = tmp_path / "513.json"
    sentinel.write_text('{"sentinel": true}', encoding="utf-8")
    client = OneRouteDownClient([TimetableRow("05:30", 1)], total=1, down_route="513")

    with pytest.raises(TimetableCrawlError) as excinfo:
        crawl_all_timetables(client, out_dir=tmp_path, attempts=2, sleep=lambda _s: None)

    err = excinfo.value
    assert set(err.failed) == {"513"}
    assert set(err.written) == BUSNOS - {"513"}
    for busno in BUSNOS - {"513"}:
        assert (tmp_path / f"{busno}.json").exists()
    # 실패 노선은 부분 시간표로 덮어쓰지 않는다 — 기존 파일 보존
    assert json.loads(sentinel.read_text(encoding="utf-8")) == {"sentinel": True}


def test_all_empty_crawl_preserves_existing_file(tmp_path):
    """전 요일 0행 수집(클라이언트 오류 검사를 통과한 알 수 없는 오류·빈 페이지)이면 파일을
    쓰지 않고 실패로 집계해 기존 시간표를 보존하는지 — 빈 덮어쓰기 방지(2026-06-05 리뷰)."""
    existing = tmp_path / "713.json"
    existing.write_text(json.dumps({"0": {"덕하": ["05:30"]}}), encoding="utf-8")

    client = FakeTimetableClient([], total=0)  # 모든 노선·요일이 빈 결과

    with pytest.raises(TimetableCrawlError) as exc_info:
        crawl_all_timetables(client, out_dir=tmp_path)

    assert set(exc_info.value.failed) == BUSNOS  # 전 노선 실패 집계
    assert exc_info.value.written == {}
    # 기존 713.json은 빈 데이터로 덮이지 않고 보존된다
    assert json.loads(existing.read_text(encoding="utf-8")) == {"0": {"덕하": ["05:30"]}}
    # 다른 노선 파일은 생성되지 않는다
    assert not (tmp_path / "1115.json").exists()


def test_5001_directions_map_to_station_and_kkotbawi_origins(tmp_path):
    """5001 은 작은 route_id(196000455, 울산역 기점)가 direction 1, 196000456(꽃바위 기점)이 2 로 기록된다."""
    client = FakeTimetableClient([TimetableRow("05:20", 1), TimetableRow("04:00", 2)], total=2)
    crawl_all_timetables(client, out_dir=tmp_path)
    data = json.loads((tmp_path / "5001.json").read_text(encoding="utf-8"))
    assert data["0"] == {"울산역": ["05:20"], "꽃바위": ["04:00"]}


def test_1224_directions_map_to_nongso_and_nopo_origins(tmp_path):
    """1224 는 작은 route_id(195000247, 노포 방면)가 direction 1 → 농소 기점, 195000248 이 2 → 노포 기점으로 기록된다.
    (TAGO 노선 목록의 기점·첫차 04:40/06:14 와 일치 — 2026-09-30 확인)"""
    client = FakeTimetableClient([TimetableRow("05:30", 1), TimetableRow("06:15", 2)], total=2)
    crawl_all_timetables(client, out_dir=tmp_path)
    data = json.loads((tmp_path / "1224.json").read_text(encoding="utf-8"))
    assert data["0"] == {"농소": ["05:30"], "노포": ["06:15"]}


def test_busno_directions_maps_via_station_routes_and_loop_buses():
    """523 은 방향 1·2(작은 route_id=방향 1)로, 순환 413·543 은 방향 3 한 줄로 매핑된다."""
    from bushexa.crawler.timetable_crawl import _busno_directions
    d = _busno_directions()
    assert d["523"] == [("196000434", "명촌", 1), ("196000435", "삼남", 2)]
    assert d["413"] == [("196000379", "율리", 3)]
    assert d["543"] == [("196000439", "덕하", 3)]


def test_crawl_all_timetables_only_limits_buses(tmp_path):
    """only 를 주면 지정한 노선 파일만 쓴다 — 새 노선을 더할 때 기존 시간표를 덮지 않는다."""
    client = FakeTimetableClient([TimetableRow("05:00", 1), TimetableRow("06:00", 2)])
    written = crawl_all_timetables(client, out_dir=tmp_path, only={"523"}, sleep=lambda s: None)
    assert set(written) == {"523"}
    assert {p.name for p in tmp_path.iterdir()} == {"523.json"}


# ── 순환 노선(413·543)의 운행편(CLASS) 분리 ─────────────────────────────────

class ClassClient:
    """요일별 (방향, CLASS, 시각) 행을 한 페이지로 돌려주는 시간표 client 대역."""

    def __init__(self, by_day):
        self._by_day = by_day

    def fetch_timetable_page(self, route_no, day_of_week, *, page=1, rows=50):
        out = [TimetableRow(t, d, c) for d, c, t in self._by_day.get(day_of_week, [])]
        return out, len(out)


def _capture_crawl_log():
    """``bushexa`` 로거는 propagate=False 라 caplog 대신 핸들러를 직접 단다. (기록 목록, 해제 함수)."""
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append
    log = logging.getLogger("bushexa.crawler.timetable_crawl")
    log.addHandler(handler)
    return records, lambda: log.removeHandler(handler)


def test_loop_rows_are_split_by_class_and_absent_runs_are_empty_lists(tmp_path):
    """413 방향 3 은 CLASS 마다 다른 시간표 키로 적히고(석남사 05:20 이 율리 05:20 이 되지 않게), 그날 없는 편
    (토요일 구언양)은 빈 목록으로 남아 '파일·키 없음'과 구별된다."""
    client = ClassClient({
        0: [(3, "0", "05:30"), (3, "1", "19:30"), (3, "2", "05:20"), (3, "3", "04:40"), (3, "4", "21:10"),
            (3, "5", "04:50")],
        1: [(3, "0", "05:30")],
        2: [(3, "0", "05:40")],
    })
    crawl_all_timetables(client, out_dir=tmp_path, only={"413"})
    data = json.loads((tmp_path / "413.json").read_text(encoding="utf-8"))
    assert data["0"] == {"율리": ["05:30"], "율리 (석남사행)": ["19:30"], "석남사": ["05:20"], "울산역": ["04:40"],
                         "석남사 (울산역행)": ["21:10"], "구언양": ["04:50"]}
    assert data["1"] == {"율리": ["05:30"], "율리 (석남사행)": [], "석남사": [], "울산역": [],
                         "석남사 (울산역행)": [], "구언양": []}


def test_unknown_class_is_left_out_and_warned_once(tmp_path):
    """표에 없는 CLASS 는 어느 시간표 키에도 섞지 않고, 요일이 여럿이어도 노선·CLASS 당 경고는 한 번이다."""
    rows = [(3, "0", "05:30"), (3, "9", "07:00"), (3, "9", "08:00")]
    records, detach = _capture_crawl_log()
    try:
        crawl_all_timetables(ClassClient({0: rows, 1: rows, 2: rows}), out_dir=tmp_path, only={"543"})
    finally:
        detach()
    data = json.loads((tmp_path / "543.json").read_text(encoding="utf-8"))
    assert data["0"] == {"덕하": ["05:30"], "덕하 (양우내안애행)": [], "양우내안애": []}
    warnings = [r.getMessage() for r in records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "543" in warnings[0] and "CLASS 9" in warnings[0]


def test_loop_row_without_class_fails_route_and_keeps_file(tmp_path):
    """순환 노선 행에 CLASS 가 없으면 운행편을 가를 수 없으므로 실패로 처리하고 기존 파일을 보존한다."""
    existing = tmp_path / "413.json"
    existing.write_text('{"sentinel": true}', encoding="utf-8")
    client = ClassClient({d: [(3, "0", "05:30"), (3, None, "06:00")] for d in (0, 1, 2)})
    with pytest.raises(TimetableCrawlError) as exc_info:
        crawl_all_timetables(client, out_dir=tmp_path, only={"413"})
    assert set(exc_info.value.failed) == {"413"}
    assert json.loads(existing.read_text(encoding="utf-8")) == {"sentinel": True}


def test_non_loop_route_ignores_class(tmp_path):
    """순환이 아닌 노선은 CLASS 가 없거나 섞여 있어도 지금처럼 방향만으로 나눈다."""
    client = ClassClient({d: [(1, None, "05:30"), (2, "7", "06:00"), (3, "1", "05:00")] for d in (0, 1, 2)})
    crawl_all_timetables(client, out_dir=tmp_path, only={"713"})
    data = json.loads((tmp_path / "713.json").read_text(encoding="utf-8"))
    assert data["0"] == {"명촌": ["05:30"], "UNIST": ["06:00"]}


def test_vacation_crawl_writes_only_vacation_dir(tmp_path, monkeypatch):
    """방학 크롤은 dayOfWeek 3~5 를 받아 형제 폴더 timetable_vacation 에 요일 키 0/1/2 로 쓰고,
    평상시 폴더의 파일은 바꾸지 않는다."""
    normal = tmp_path / "timetable"
    normal.mkdir()
    (normal / "513.json").write_text('{"sentinel": true}', encoding="utf-8")
    monkeypatch.setenv("BUSHEXA_TIMETABLE_DIR", str(normal))
    client = FakeTimetableClient([TimetableRow("05:30", 1), TimetableRow("06:15", 2)], total=2)

    crawl_all_timetables(client, vacation=True)

    assert {day for _r, day, _p in client.requested} == {3, 4, 5}
    assert [p.name for p in normal.iterdir()] == ["513.json"]
    assert (normal / "513.json").read_text(encoding="utf-8") == '{"sentinel": true}'
    data = json.loads((tmp_path / "timetable_vacation" / "513.json").read_text(encoding="utf-8"))
    assert set(data) == {"0", "1", "2"}


def test_vacation_crawl_all_empty_is_not_a_failure(tmp_path):
    """방학 크롤에서 전 요일 0행인 노선(327)은 '방학 표 없음'이다. 실패로 세지 않고 파일을 쓰지 않으며
    이미 있는 방학 파일은 남긴다."""
    existing = tmp_path / "713.json"
    existing.write_text('{"old": true}', encoding="utf-8")

    written = crawl_all_timetables(FakeTimetableClient([], total=0), vacation=True, out_dir=tmp_path)

    assert written == {}
    assert [p.name for p in tmp_path.iterdir()] == ["713.json"]
    assert existing.read_text(encoding="utf-8") == '{"old": true}'


def test_vacation_crawl_warns_when_an_origin_is_missing(tmp_path, caplog):
    """방학 표에 한 방향만 오면(1413 꽃바위 출발) 받은 방향은 쓰고, 빠진 출발지를 경고로 남긴다."""
    client = FakeTimetableClient([TimetableRow("05:00", 1)], total=1)
    with caplog.at_level("WARNING", logger="bushexa.crawler.timetable_crawl"):
        crawl_all_timetables(client, vacation=True, out_dir=tmp_path, only={"1413"})
    assert json.loads((tmp_path / "1413.json").read_text(encoding="utf-8"))["0"] == {"UNIST": ["05:00"]}
    assert "1413 꽃바위" in caplog.text
