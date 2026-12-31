"""1413 신설과 정류장 ID 교체(명세 docs/busan-routes/04 §1.1·§1.2). 네트워크 없음."""
from __future__ import annotations

import json
from pathlib import Path

from bushexa.data.constants import (
    KTX_LEGS,
    RETIRED_STOP_IDS,
    ROUTEID,
    STOP_IDS,
    TRACKED_ROUTES,
    clean_stop_name,
)
from bushexa.db.repo import LogRow
from bushexa.domain.board import _UNIST_BUSNOS
from bushexa.domain.running import explain_runs
from bushexa.services.leg_profile import collect_passages, leg_samples

_TIMETABLE_DIR = Path(__file__).resolve().parents[2] / "data" / "timetable"


def test_1413_both_directions_skip_unserved_places():
    """1413 양방향은 UNIST 기점·종점 노선이고, 서지 않는 곳(천상·울산역·태화강역·시청)을 추적 정류장에 넣지 않는다."""
    assert (ROUTEID["196000780"][0], ROUTEID["196000780"][2]) == ("1413", "UNIST")
    assert (ROUTEID["196000781"][0], ROUTEID["196000781"][2]) == ("1413", "꽃바위")
    assert ROUTEID["196000780"][3][0] == "196040233" and ROUTEID["196000781"][3][-1] == "999000145"
    names = {clean_stop_name(STOP_IDS.get(s, "")) for rid in ("196000780", "196000781") for s in ROUTEID[rid][3]}
    assert not names & {"천상", "울산역", "태화강역", "시청", "시청앞"}
    assert "1413" in _UNIST_BUSNOS      # 게시판은 UNIST 출발 방향만 보인다


def test_1413_timetable_counts():
    """저장한 1413 시간표가 평일 16·토 14·일/공휴일 14회(양방향)인지 — 수집본이 잘려 저장되는 것을 막는다."""
    data = json.loads((_TIMETABLE_DIR / "1413.json").read_text(encoding="utf-8"))
    assert {d: {k: len(v) for k, v in t.items()} for d, t in data.items()} == {
        d: {"UNIST": n, "꽃바위": n} for d, n in (("0", 16), ("1", 14), ("2", 14))}


def test_retired_ids_are_not_used_any_more():
    """옛 정류장 ID 는 노선·구간·이름 상수 어디에도 남지 않고, 바꿀 새 ID 는 모두 이름이 있다."""
    used = {s for meta in TRACKED_ROUTES.values() for s in meta[3]}
    used |= {s for _rid, a, b in KTX_LEGS.values() for s in (a, b)}
    used |= set(STOP_IDS)
    assert not used & set(RETIRED_STOP_IDS)
    assert all(STOP_IDS.get(new) for new in RETIRED_STOP_IDS.values())


def test_passages_with_retired_ids_are_read_as_current(tmp_path):
    """옛 ID(삼남 기점 196015417)로 남은 TSV·DB 기록도 새 ID 구간(삼남→울산역)의 표본이 된다. 두 곳에 겹치면 한 번만."""
    from bushexa.db.connection import create_connection
    from bushexa.db.schema import create_schema

    tsv = tmp_path / "logs.tsv"
    tsv.write_text("time\tstop_id\troute_id\tvehicle_number\n"
                   "20260601_07:00:00\t196015417\t196000422\tA\n"
                   "20260601_07:20:00\t196015414\t196000422\tA\n", encoding="utf-8")
    db_url = f"sqlite:///{tmp_path / 'log.db'}"
    conn = create_connection(db_url)
    create_schema(conn)
    conn.cursor().execute(
        "INSERT INTO bus_timelog (idx, stop_id, route_id, route_nm, vehicle_number, stop_name) "
        "VALUES ('20260601_07:00:00', '196015417', '196000422', '513', 'A', '삼남 (기점)')")
    conn.commit()
    conn.close()

    passages, _sources = collect_passages(db_url=db_url, tsv_paths=[tsv])
    assert sorted(p.stop_id for p in passages) == ["196015414", "199000127"]
    _rid, a, b = KTX_LEGS["samnam_station"]
    assert [m for _at, m in leg_samples(passages, "196000422", a, b)] == [20.0]


def test_running_reads_retired_ids_as_current():
    """운행 재구성은 옛 ID 기록을 버리지 않고 새 ID 행에 싣는다(513 삼남 기점)."""
    rows = [LogRow(idx="20260601_07:00:00", stop_id="196015417", route_id="196000422",
                   route_nm="513", vehicle_no="A", stop_name="삼남 (기점)"),
            LogRow(idx="20260601_07:20:00", stop_id="196015414", route_id="196000422",
                   route_nm="513", vehicle_no="A", stop_name="울산역 (시내 방면)")]
    ex = explain_runs(rows, "196000422")
    assert ex.dropped_stops == []
    assert [r.stops for r in ex.runs] == [{"199000127": "07:00", "196015414": "07:20"}]
