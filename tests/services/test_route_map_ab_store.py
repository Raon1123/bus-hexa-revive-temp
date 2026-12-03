"""A/B 카운터 SQLite 저장소 테스트 (PERF-01).

테스트 의도:
  test_summary_output_from_legacy_json_is_pinned — 예전 JSON 이력을 이관해도 관리자 요약이 변경 전 출력과 같다
  test_counter_table_created_idempotently_on_existing_db_without_table — 테이블 없는 기존 DB 에서 두 번 불러도 안전
  test_legacy_json_migrated_once_even_when_called_twice — 이관은 한 번만, 재호출해도 이중 집계 없음
  test_migration_adds_to_rows_recorded_before_migration — 이관 전에 쌓인 행을 덮지 않고 더한다
  test_missing_legacy_json_marks_migrated_with_zero_rows — JSON 이 없으면 0행으로 완료 표시
  test_concurrent_migration_from_two_processes_imports_history_exactly_once — 두 프로세스 동시 이관도 한 번
  test_unreadable_legacy_json_raises_and_leaves_no_migrated_mark — 깨진 JSON 이면 완료 표시 없이 예외, 고친 뒤 다시 이관
  test_two_processes_each_record_100_times_total_is_exact — 두 프로세스가 각 100회 기록해도 합계 200
  test_record_creates_table_on_db_without_it — 첫 기록이 테이블을 만든다
  test_record_does_not_touch_legacy_json — 기록은 예전 JSON 을 건드리지 않는다
  test_summary_after_migration_plus_new_records_adds_correctly — 이관 이력 + 새 기록 합산
  test_summary_ignores_rows_older_than_keep_days_like_baseline — 400일 보다 오래된 행은 요약에서 빠진다(기준선 출력과 대조)
  test_ensure_store_with_today_deletes_rows_older_than_keep_days — 기동 때 오래된 행 삭제
  test_summary_with_broken_legacy_json_still_returns_table_counts — 깨진 JSON 이어도 요약이 열린다
  test_ensure_store_without_legacy_path_leaves_no_migrated_mark — 경로가 없으면 완료 표시 없음
  test_record_safety_net_swallows_broken_legacy_json — 기록 안전망은 이관을 건너뛴다
  test_info_get_n_times_increments_stored_count_by_n_on_db_without_table — /info N 회 = 저장 노출 +N
  test_info_still_200_and_logs_when_counter_write_fails — 카운터 쓰기 실패해도 200 + 로그
  test_info_request_does_not_write_legacy_json — /info 는 JSON 을 쓰지 않는다
네트워크 없음. 파일은 tmp_path 격리.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import shutil
import sqlite3
from datetime import date
from pathlib import Path
from unittest import mock

import pytest

from bushexa.services import route_map_ab
from bushexa.web.app import create_app

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "route_map_ab"
TODAY = date(2026, 12, 3)


def _legacy_total() -> int:
    data = json.loads((FIX / "legacy.json").read_text(encoding="utf-8"))
    return sum(sum(b.values()) for b in data.values())


def _sum(db) -> int:
    with sqlite3.connect(db) as c:
        return c.execute("SELECT COALESCE(SUM(n),0) FROM route_map_ab_counter").fetchone()[0]


def _migrate_worker(db, legacy, barrier):
    barrier.wait()
    route_map_ab.ensure_store(db, legacy)


def _record_worker(db, legacy, barrier):
    barrier.wait()
    for _ in range(100):
        route_map_ab.record(db, "view_a", TODAY)


def _run_two(target, db, legacy):
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    ps = [ctx.Process(target=target, args=(str(db), str(legacy), barrier)) for _ in range(2)]
    for p in ps:
        p.start()
    for p in ps:
        p.join(60)
        assert p.exitcode == 0


def test_summary_output_from_legacy_json_is_pinned(tmp_path):
    """예전 JSON 이력을 이관한 DB 의 summary 가 변경 전 코드에서 고정한 출력과 같고, 재이관해도 같다."""
    db = tmp_path / "ab.db"
    legacy = FIX / "legacy.json"
    expected = json.loads((FIX / "summary_expected.json").read_text(encoding="utf-8"))
    got = route_map_ab.summary(db, TODAY, legacy_json=legacy)
    assert json.loads(json.dumps(got)) == expected
    route_map_ab.ensure_store(db, legacy)  # 재기동
    assert json.loads(json.dumps(route_map_ab.summary(db, TODAY, legacy_json=legacy))) == expected


def test_counter_table_created_idempotently_on_existing_db_without_table(tmp_path):
    """다른 테이블만 있는 기존 DB 에서 ensure 를 두 번 불러도 오류 없이 테이블이 생긴다."""
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE bus_timelog (idx TEXT)")
    route_map_ab.ensure_store(db)
    route_map_ab.ensure_store(db)
    with sqlite3.connect(db) as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"route_map_ab_counter", "route_map_ab_meta", "bus_timelog"} <= names


def test_legacy_json_migrated_once_even_when_called_twice(tmp_path):
    """같은 JSON 으로 ensure 를 두 번 불러도 합계는 JSON 합계 그대로다."""
    db = tmp_path / "ab.db"
    route_map_ab.ensure_store(db, FIX / "legacy.json")
    route_map_ab.ensure_store(db, FIX / "legacy.json")
    assert _sum(db) == _legacy_total()


def test_concurrent_migration_from_two_processes_imports_history_exactly_once(tmp_path):
    """두 프로세스가 동시에 ensure 를 불러도 JSON 이력은 정확히 한 번만 더해진다."""
    db = tmp_path / "ab.db"
    _run_two(_migrate_worker, db, FIX / "legacy.json")
    assert _sum(db) == _legacy_total()


def test_migration_adds_to_rows_recorded_before_migration(tmp_path):
    """이관 전에 같은 (day, event) 로 기록된 행이 있어도 JSON 값을 더한다(덮거나 무시하지 않는다)."""
    db = tmp_path / "ab.db"
    with sqlite3.connect(db) as c:
        c.executescript(
            "CREATE TABLE route_map_ab_counter(day TEXT NOT NULL, event TEXT NOT NULL,"
            " n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, event));"
            "INSERT INTO route_map_ab_counter VALUES('2026-12-03','view_a',5);")
    route_map_ab.ensure_store(db, FIX / "legacy.json")
    with sqlite3.connect(db) as c:
        n = c.execute("SELECT n FROM route_map_ab_counter WHERE day='2026-12-03' "
                      "AND event='view_a'").fetchone()[0]
    assert n == 5 + 1


def test_missing_legacy_json_marks_migrated_with_zero_rows(tmp_path):
    """JSON 이 없으면 0행으로 완료 표시만 남기고, 나중에 JSON 이 생겨도 다시 읽지 않는다."""
    db = tmp_path / "ab.db"
    legacy = tmp_path / "none.json"
    route_map_ab.ensure_store(db, legacy)
    legacy.write_text('{"2026-12-03": {"view_a": 9}}', encoding="utf-8")
    route_map_ab.ensure_store(db, legacy)
    assert _sum(db) == 0


def test_unreadable_legacy_json_raises_and_leaves_no_migrated_mark(tmp_path):
    """깨진 JSON 은 0행 이관·완료 표시로 이력을 영구히 잃게 하지 않는다. 예외를 내고 표시를 남기지 않으며, 파일을 고치면 이관된다."""
    db = tmp_path / "ab.db"
    legacy = tmp_path / "broken.json"
    legacy.write_text("{broken", encoding="utf-8")
    with pytest.raises(Exception):
        route_map_ab.ensure_store(db, legacy)
    with sqlite3.connect(db) as c:
        marks = c.execute("SELECT 1 FROM route_map_ab_meta WHERE key=?",
                          (route_map_ab.MIGRATED_KEY,)).fetchall()
    assert marks == []
    legacy.write_text('{"2026-12-03": {"view_a": 9}}', encoding="utf-8")
    route_map_ab.ensure_store(db, legacy)
    assert _sum(db) == 9


def test_two_processes_each_record_100_times_total_is_exact(tmp_path):
    """spawn 프로세스 2개가 같은 DB 파일에 각각 100회 기록하면 합계가 정확히 200, 행은 하루 하나."""
    db = tmp_path / "ab.db"
    route_map_ab.ensure_store(db)
    _run_two(_record_worker, db, tmp_path / "none.json")
    with sqlite3.connect(db) as c:
        rows = c.execute("SELECT day, event, n FROM route_map_ab_counter").fetchall()
    assert rows == [("2026-12-03", "view_a", 200)]


def test_record_creates_table_on_db_without_it(tmp_path):
    """테이블이 없는 DB 에 첫 기록을 하면 테이블을 만들고 1 이 쌓인다."""
    db = tmp_path / "ab.db"
    route_map_ab.record(db, "view_b", TODAY)
    assert _sum(db) == 1


def test_record_does_not_touch_legacy_json(tmp_path):
    """기록은 예전 JSON 의 내용과 수정 시각을 바꾸지 않는다."""
    legacy = tmp_path / "route_map_ab.json"
    shutil.copy(FIX / "legacy.json", legacy)
    before = (legacy.read_bytes(), legacy.stat().st_mtime_ns)
    route_map_ab.record(tmp_path / "ab.db", "view_a", TODAY)
    assert (legacy.read_bytes(), legacy.stat().st_mtime_ns) == before


def test_summary_after_migration_plus_new_records_adds_correctly(tmp_path):
    """이관된 이력 위에 새 기록을 하면 오늘 노출과 전체 합계가 그만큼 늘어난다."""
    db = tmp_path / "ab.db"
    legacy = FIX / "legacy.json"
    base = route_map_ab.summary(db, TODAY, legacy_json=legacy)
    route_map_ab.record(db, "view_a", TODAY)
    route_map_ab.record(db, "view_a", TODAY)
    got = route_map_ab.summary(db, TODAY, legacy_json=legacy)
    assert got["arms"][0]["total"]["views"] == base["arms"][0]["total"]["views"] + 2
    assert got["daily"][0]["view_a"] == base["daily"][0]["view_a"] + 2


def test_summary_ignores_rows_older_than_keep_days_like_baseline(tmp_path):
    """400일보다 오래된 날짜가 든 JSON 을 이관해도, 요약은 기준선(f805f8a)이 같은 입력에 기록 1회 뒤 낸 출력과 같다."""
    db = tmp_path / "ab.db"
    legacy = FIX / "legacy_old.json"
    expected = json.loads((FIX / "summary_expected_old_after_record.json").read_text(encoding="utf-8"))
    route_map_ab.summary(db, TODAY, legacy_json=legacy)
    route_map_ab.record(db, "view_a", TODAY)
    got = route_map_ab.summary(db, TODAY, legacy_json=legacy)
    assert json.loads(json.dumps(got)) == expected


def test_ensure_store_with_today_deletes_rows_older_than_keep_days(tmp_path):
    """기동 때 today 를 주면 보존 기간(400일) 밖 행은 지워지고 경계일은 남는다."""
    db = tmp_path / "ab.db"
    route_map_ab.ensure_store(db, FIX / "legacy_old.json", today=TODAY)
    with sqlite3.connect(db) as c:
        days = {r[0] for r in c.execute("SELECT DISTINCT day FROM route_map_ab_counter")}
    assert "2024-06-01" not in days and "2025-10-28" not in days
    assert "2025-10-29" in days


def test_summary_with_broken_legacy_json_still_returns_table_counts(tmp_path):
    """route_map_ab.json 이 깨져 있어도 요약은 예외 없이 카운터 테이블 값을 내고, 실패를 로그하며, 완료 표시를 남기지 않는다."""
    db = tmp_path / "ab.db"
    legacy = tmp_path / "broken.json"
    legacy.write_text("{broken", encoding="utf-8")
    route_map_ab.record(db, "view_a", TODAY)
    with mock.patch.object(route_map_ab.log, "exception") as logged:
        got = route_map_ab.summary(db, TODAY, legacy_json=legacy)
    assert got["arms"][0]["total"]["views"] == 1
    assert logged.called and "이관" in logged.call_args[0][0]
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT 1 FROM route_map_ab_meta WHERE key=?",
                         (route_map_ab.MIGRATED_KEY,)).fetchall() == []


def test_ensure_store_without_legacy_path_leaves_no_migrated_mark(tmp_path):
    """이관 원본 경로를 모르는 호출(None)은 테이블만 만들고 완료 표시를 남기지 않는다."""
    db = tmp_path / "ab.db"
    route_map_ab.ensure_store(db)
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT 1 FROM route_map_ab_meta").fetchall() == []


def test_record_safety_net_swallows_broken_legacy_json(tmp_path):
    """테이블이 없는 DB 의 첫 기록은 이관을 건너뛰고 테이블만 만들어, 깨진 JSON 에도 예외 없이 센다."""
    db = tmp_path / "ab.db"
    (tmp_path / "route_map_ab.json").write_text("{broken", encoding="utf-8")
    route_map_ab.record(db, "view_a", TODAY)
    assert _sum(db) == 1


@pytest.fixture
def app(app_config_test):
    return create_app(app_config_test)


def _db(app) -> str:
    return route_map_ab.db_path_for(app.config["BUSHEXA_CONFIG"])


def test_info_get_n_times_increments_stored_count_by_n_on_db_without_table(app):
    """테이블이 없는 DB 로 시작해 /info 를 7번 GET 하면 저장된 노출 합계가 정확히 7 늘어난다."""
    db = _db(app)
    with sqlite3.connect(db) as c:
        c.executescript("DROP TABLE route_map_ab_counter; DROP TABLE route_map_ab_meta;")
    client = app.test_client()
    for _ in range(7):
        assert client.get("/info?view=a").status_code == 200
    with sqlite3.connect(db) as c:
        n = c.execute("SELECT SUM(n) FROM route_map_ab_counter "
                      "WHERE event IN ('view_a','view_b')").fetchone()[0]
    assert n == 7


def test_info_still_200_and_logs_when_counter_write_fails(app):
    """카운터 쓰기가 실패해도 /info 는 200 이고 실패는 로그로 남는다."""
    import bushexa.web.routes.info as info_mod

    with mock.patch.object(route_map_ab, "_connect", side_effect=sqlite3.OperationalError("locked")), \
            mock.patch.object(info_mod.log, "exception") as logged:
        r = app.test_client().get("/info?view=a")
    assert r.status_code == 200
    assert logged.called and "route_map_ab 기록 실패" in logged.call_args[0][0]


def test_info_request_does_not_write_legacy_json(app):
    """/info 와 POST /info/event 는 예전 route_map_ab.json 을 만들지 않는다."""
    c = app.test_client()
    c.get("/info?view=a")
    c.post("/info/event", data={"e": "map_stop"})
    cfg = app.config["BUSHEXA_CONFIG"]
    assert not route_map_ab.default_path(cfg.data_dir).exists()
