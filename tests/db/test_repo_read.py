"""W6b BusLogRepo read 검증. 시드는 통제된 (route, day, vehicle) 조합으로 구성."""
from __future__ import annotations

from datetime import date, datetime

from bushexa.db.connection import create_connection
from bushexa.db.repo import _COLS, BusLogRepo, LogRow
from bushexa.db.schema import create_schema


def _fresh() -> BusLogRepo:
    conn = create_connection("sqlite:///:memory:")
    create_schema(conn)
    return BusLogRepo(conn)


def _seeded() -> BusLogRepo:
    repo = _fresh()
    rows = []
    # route A / day 20260601 : 7건
    rows += [LogRow(idx=f"20260601_08:{i:02d}:00", stop_id=f"S{i}", route_id="A", vehicle_no="V1")
             for i in range(7)]
    # route B / day 20260601 : 3건
    rows += [LogRow(idx=f"20260601_09:{i:02d}:00", stop_id="SB", route_id="B", vehicle_no="V2")
             for i in range(3)]
    # route A / day 20260602 : 2건
    rows += [LogRow(idx=f"20260602_08:{i:02d}:00", stop_id="SC", route_id="A", vehicle_no="V1")
             for i in range(2)]
    repo.insert_batch(rows)
    return repo


def test_filter_matches_count():
    """route_id+day 필터 결과 행 수가 같은 조건 count()와 일치하는지."""
    repo = _seeded()
    page = repo.query_paged(route_id="A", day="20260601", size=1000)
    assert len(page.rows) == repo.count(route_id="A", day="20260601") == 7


def test_pagination_boundaries():
    """size=10으로 25건을 페이지 1/2/3로 나누면 10/10/5건이 나오고 total이 25인지."""
    repo = _fresh()
    repo.insert_batch([LogRow(idx=f"20260601_08:{i:02d}:00", stop_id="S", route_id="R", vehicle_no="V")
                       for i in range(25)])
    p1 = repo.query_paged(route_id="R", page=1, size=10)
    p2 = repo.query_paged(route_id="R", page=2, size=10)
    p3 = repo.query_paged(route_id="R", page=3, size=10)
    assert (len(p1.rows), len(p2.rows), len(p3.rows)) == (10, 10, 5)
    assert p1.total == 25


def test_latest_node_per_vehicle():
    """한 차량의 여러 통과 기록 중 가장 최근 stop_id가 반환되는지(H2 warm 기반)."""
    repo = _fresh()
    repo.insert_batch([
        LogRow(idx="20260601_08:00:00", stop_id="STOP1", route_id="A", vehicle_no="V1"),
        LogRow(idx="20260601_08:05:00", stop_id="STOP2", route_id="A", vehicle_no="V1"),
        LogRow(idx="20260601_08:10:00", stop_id="STOP3", route_id="A", vehicle_no="V1"),
    ])
    latest = repo.latest_node_per_vehicle(since=datetime(2026, 6, 1, 0, 0, 0))
    assert latest[("A", "V1")] == "STOP3"


def test_export_csv_has_bom():
    """export_csv 첫 청크가 UTF-8 BOM으로 시작하는지(엑셀 한글 깨짐 방지)."""
    repo = _seeded()
    chunks = list(repo.export_csv())
    assert chunks[0] == b"\xef\xbb\xbf"


def test_read_api_surface():
    """BusLogRepo에 5개 read 메서드가 모두 존재하는지."""
    for name in ("query_paged", "count", "get_by_route", "latest_node_per_vehicle", "export_csv"):
        assert callable(getattr(BusLogRepo, name))


# ---------------------------------------------------------------------------
# PERF-05 — day 필터: idx LIKE 'YYYYMMDD_%' -> 인덱스 범위식 (idx >= 'YYYYMMDD_' AND idx < 'YYYYMMDD`')
# ---------------------------------------------------------------------------
_BOUNDARY_IDX = [
    "20260531_23:59:59", "20260601_00:00:00", "20260601_12:00:00",
    "20260601_23:59:59", "20260602_00:00:00", "20260610_00:00:00",
    "20260611_08:00:00",
]


def _boundary_repo() -> BusLogRepo:
    repo = _fresh()
    rows = []
    for route in ("A", "B"):
        for i, idx in enumerate(_BOUNDARY_IDX):
            rows.append(LogRow(idx=idx, stop_id=f"S{i % 3}", route_id=route, vehicle_no=f"V{i}"))
    # 같은 idx 에 차량 여러 대(동률)
    for v in ("T1", "T2", "T3"):
        rows.append(LogRow(idx="20260601_12:00:00", stop_id="ST", route_id="A", vehicle_no=v))
    repo.insert_batch(rows)
    return repo


def _legacy(repo, where_sql: str, args: tuple):
    """변경 전 LIKE 쿼리를 그대로 실행해 LogRow 리스트로 돌려준다."""
    cur = repo.conn.cursor()
    cur.execute(f"SELECT {_COLS} FROM bus_timelog WHERE {where_sql} ORDER BY idx", args)
    return [repo._row(r) for r in cur.fetchall()]


def test_day_filter_uses_route_idx_range_scan():
    """day 필터가 (route_id, idx) 인덱스 범위 탐색을 쓰고 정렬용 임시 B-tree 를 만들지 않는지 EXPLAIN QUERY PLAN 으로 확인한다."""
    repo = _boundary_repo()
    where, args = repo._where("A", None, None, date(2026, 6, 1))
    cur = repo.conn.cursor()
    cur.execute(f"EXPLAIN QUERY PLAN SELECT {_COLS} FROM bus_timelog{where} ORDER BY idx", args)
    details = " | ".join(r[3] for r in cur.fetchall())
    assert "USING INDEX ix_bus_timelog_route_idx (route_id=? AND idx>? AND idx<?)" in details, details
    assert "USE TEMP B-TREE FOR ORDER BY" not in details, details


def test_day_filter_matches_legacy_like():
    """날짜 경계(00:00:00, 23:59:59, 20260601 대 20260610·20260611)와 동률 idx 에서 get_by_route 가 변경 전 LIKE 결과와 순서까지 같은지 확인한다."""
    repo = _boundary_repo()
    for route in ("A", "B"):
        for day in ("20260531", "20260601", "20260602", "20260610", "20260611", "20260612"):
            expected = _legacy(repo, "route_id = ? AND idx LIKE ?", (route, f"{day}_%"))
            as_str = repo.get_by_route(route, day=day)
            as_date = repo.get_by_route(
                route, day=date(int(day[:4]), int(day[4:6]), int(day[6:])))
            assert as_str == expected, (route, day)
            assert as_date == expected, (route, day)
    assert len(repo.get_by_route("A", day="20260601")) == 3 + 3  # 00:00, 12:00, 23:59 + 동률 3 -> 12:00 포함 6


def test_day_filter_admin_paths_match_legacy_like():
    """관리자 경로(query_paged 의 day 단독·route+day·stop+day·vehicle+day, count, export_csv)가 변경 전 LIKE 결과와 같은지 확인한다."""
    repo = _boundary_repo()
    day = "20260601"
    like = f"{day}_%"
    cases = [
        ({"day": day}, "idx LIKE ?", (like,)),
        ({"route_id": "A", "day": day}, "route_id = ? AND idx LIKE ?", ("A", like)),
        ({"stop_id": "S1", "day": day}, "stop_id = ? AND idx LIKE ?", ("S1", like)),
        ({"vehicle_no": "T2", "day": day}, "vehicle_number = ? AND idx LIKE ?", ("T2", like)),
    ]
    for filters, wsql, wargs in cases:
        expected = _legacy(repo, wsql, wargs)
        page = repo.query_paged(size=1000, **filters)
        assert sorted(page.rows, key=lambda r: (r.idx, r.stop_id, r.route_id, r.vehicle_no)) == \
            sorted(expected, key=lambda r: (r.idx, r.stop_id, r.route_id, r.vehicle_no)), filters
        assert page.total == repo.count(**filters) == len(expected), filters
        csv_lines = list(repo.export_csv(**filters))
        assert len(csv_lines) - 2 == len(expected), filters  # BOM·헤더 2조각 제외


def test_day_filter_excludes_malformed_idx():
    """9번째 글자가 '_' 가 아닌 비정상 idx 는 변경 전 LIKE 에는 잡히지만 새 범위식에서는 제외된다 — 의도한 차이로 고정한다."""
    repo = _fresh()
    repo.insert_batch([
        LogRow(idx="20260601X00:00:00", stop_id="S", route_id="A", vehicle_no="V1"),
        LogRow(idx="20260601_00:00:00", stop_id="S", route_id="A", vehicle_no="V2"),
    ])
    legacy = _legacy(repo, "route_id = ? AND idx LIKE ?", ("A", "20260601_%"))
    assert {r.vehicle_no for r in legacy} == {"V1", "V2"}
    assert [r.vehicle_no for r in repo.get_by_route("A", day="20260601")] == ["V2"]
