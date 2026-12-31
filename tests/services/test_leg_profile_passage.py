"""통과 기록(stop_passage)에서 t* 구간 소요를 만든다(명세 docs/busan-routes/04 §3.0). 네트워크 없음."""
from __future__ import annotations

import datetime
import json
from types import SimpleNamespace

from bushexa import cli
from bushexa.crawler.stop_passage import StopPassage
from bushexa.data.constants import (
    BUSAN_NOPO_LEGS,
    JINMOK_TRUNKS,
    KTX_LEGS,
    KTX_PASSAGE_ORIGIN_LEGS,
    PASSAGE_TRIP_ROUTES,
)
from bushexa.data.timetable import get_timetable
from bushexa.db.connection import create_connection
from bushexa.db.repo_passage import StopPassageRepo
from bushexa.db.schema import create_schema
from bushexa.services.leg_profile import Passage, build_leg_profile, collect_passages

DAY = datetime.datetime(2026, 6, 1)        # 월요일
J, UE = "196040236", "196015429"


def at(hhmm: str) -> datetime.datetime:
    h, m = map(int, hhmm.split(":"))
    return DAY.replace(hour=h, minute=m)


def timetable_for(_day):
    def provider(busno, weekday, key):
        return {("327", "명촌"): ["07:00", "07:30"]}.get((busno, key), [])
    return provider


def make_db(tmp_path, *, passage=True):
    """327 명촌발 07:00 편 한 대의 진목회관·울산역 통과와, 513 bus_timelog 짝 하나."""
    url = f"sqlite:///{tmp_path / 'x.db'}"
    conn = create_connection(url)
    create_schema(conn)
    cur = conn.cursor()
    for idx, stop in (("20260601_07:00:00", "196040142"), ("20260601_07:50:00", J), ("20260601_08:00:00", UE)):
        cur.execute("INSERT INTO bus_timelog (idx, stop_id, route_id, route_nm, vehicle_number, stop_name) "
                    "VALUES (?, ?, '196000421', '513', 'B', '')", (idx, stop))
    if passage:
        sql = ("INSERT INTO stop_passage (passed_at, stop_id, route_id, route_name, vehicle_number, "
               "first_seen_at, first_stops_left) VALUES (?, ?, ?, ?, ?, ?, ?)")
        cur.execute(sql, ("20260601_07:40:00", J, "196900819", "327", "A", "20260601_07:00:00", 39))
        cur.execute(sql, ("20260601_07:55:00", UE, "196900819", "327", "A", "20260601_07:41:00", 13))
        # 같은 513 통과가 도착정보에도 조금 어긋난 시각으로 남는다 — 513 구간에 섞이면 안 된다.
        cur.execute(sql, ("20260601_07:00:30", "196040142", "196000421", "513", "B", "20260601_06:50:00", 3))
        cur.execute(sql, ("20260601_07:50:20", J, "196000421", "513", "B", "20260601_07:30:00", 20))
        cur.execute(sql, ("20260601_08:00:20", UE, "196000421", "513", "B", "20260601_07:51:00", 16))
    else:
        cur.execute("DROP TABLE stop_passage")
    conn.commit()
    conn.close()
    return url


def build(url, legs=KTX_LEGS):
    passages, sources = collect_passages(db_url=url, legs=legs)
    profile = build_leg_profile(passages, set(), generated_at="x", sources=sources, legs=legs,
                                timetable_for=timetable_for)
    return profile["legs"], sources


def p50(legs, name):
    return legs[name]["by_day"]["0"]["all"]["p50"]


def test_trunk_legs_come_from_stop_passage(tmp_path):
    """기점 구간은 맞춘 편의 시간표 출발 → 통과(출발 지연 포함), 짝 구간은 같은 차량의 두 정류장 통과."""
    legs, sources = build(make_db(tmp_path))
    assert p50(legs, "t327_origin_jinmok") == 40
    assert p50(legs, "t327_jinmok_station") == 15
    assert legs["t327_origin_station"]["by_day"] == {}
    assert [s["name"] for s in sources] == ["bus_timelog", "stop_passage"]


def test_existing_legs_ignore_stop_passage(tmp_path):
    """stop_passage 에 513 통과가 있어도 기존 구간 결과는 bus_timelog 만 있을 때와 똑같다."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    with_rows, _ = build(make_db(tmp_path / "a"))
    without, _ = build(make_db(tmp_path / "b", passage=False))
    existing = [n for n in KTX_LEGS if not (n.startswith("t") and n[1].isdigit())]
    assert {n: with_rows[n] for n in existing} == {n: without[n] for n in existing}
    assert p50(with_rows, "deokha_station") == 60


def test_old_database_without_table_still_builds(tmp_path):
    """stop_passage 가 없는 옛 DB 도 실패 없이 기존 구간을 만들고 t* 구간은 비운다."""
    legs, sources = build(make_db(tmp_path, passage=False))
    assert legs["t327_jinmok_station"]["by_day"] == {}
    assert [s["name"] for s in sources] == ["bus_timelog"]


def test_stop_passage_is_not_read_for_other_leg_sets(tmp_path):
    """노포 연계 구간처럼 통과 기록을 쓰지 않는 구간 집합은 stop_passage 를 읽지 않는다."""
    passages, sources = collect_passages(db_url=make_db(tmp_path), legs=BUSAN_NOPO_LEGS)
    assert passages == [] and [s["name"] for s in sources] == ["bus_timelog"]


def test_missing_timetable_leaves_origin_leg_empty(tmp_path):
    """시간표 파일이 없으면 편 맞추기 표본만 비고 나머지는 계산된다."""
    def broken(_day):
        def provider(busno, weekday, key):
            raise FileNotFoundError(busno)
        return provider

    passages = [Passage(at("07:40"), J, "196900819", "A", True, at("07:00"), 39),
                Passage(at("07:55"), UE, "196900819", "A", True, at("07:41"), 13)]
    legs = build_leg_profile(passages, set(), generated_at="x", sources=[], timetable_for=broken)["legs"]
    assert legs["t327_origin_jinmok"]["by_day"] == {} and p50(legs, "t327_jinmok_station") == 15


def make_real_db(tmp_path):
    """저장소의 327 명촌발 평일 첫 편 한 대를 실제 저장소 클래스로 적는다(진목회관 +40분, 울산역 +54분)."""
    url = f"sqlite:///{tmp_path / 'real.db'}"
    conn = create_connection(url)
    create_schema(conn)
    hour, minute = map(int, get_timetable("327", 0, "명촌")[0].split(":"))
    departed = DAY.replace(hour=hour, minute=minute)
    after = lambda m: departed + datetime.timedelta(minutes=m)
    ords = PASSAGE_TRIP_ROUTES["196900819"][3]
    StopPassageRepo(conn).insert_batch([
        StopPassage(after(40), J, "196900819", "327", "A", after(1), ords[J] - 2),
        StopPassage(after(54), UE, "196900819", "327", "A", after(41), ords[UE] - ords[J] - 1),
    ])
    conn.close()
    return url


def check_real_profile(path):
    legs = json.loads(path.read_text(encoding="utf-8"))["legs"]
    assert p50(legs, "t327_origin_jinmok") == 40 and p50(legs, "t327_jinmok_station") == 14


def test_cli_matches_trips_with_real_timetable(tmp_path, monkeypatch):
    """CLI build-leg-profile 이 실제 시간표 provider 로 편을 맞춰 기점 구간을 만든다."""
    monkeypatch.delenv("BUSHEXA_TIMETABLE_DIR", raising=False)
    monkeypatch.setattr(cli, "_load_config", lambda: SimpleNamespace(data_dir=tmp_path))
    out = tmp_path / "profile.json"
    args = SimpleNamespace(db=make_real_db(tmp_path), tsv=None, out=str(out))
    assert cli.cmd_build_leg_profile(args) == 0
    check_real_profile(out)


def test_admin_rebuild_matches_trips_with_real_timetable(tmp_path, monkeypatch):
    """관리자 재계산 작업도 같은 배선으로 통과 기록에서 후보 프로필을 만든다."""
    from bushexa.services.leg_profile import candidate_profile_path
    from bushexa.web.routes.admin_rail import _profile_fn

    monkeypatch.delenv("BUSHEXA_TIMETABLE_DIR", raising=False)
    config = SimpleNamespace(data_dir=tmp_path, database_url=make_real_db(tmp_path))
    _profile_fn(config)(vacation=False, on_progress=lambda event: None)
    check_real_profile(candidate_profile_path(tmp_path))


def test_every_passage_timetable_key_has_weekday_departures(monkeypatch):
    """편 맞추기·환승 구간이 가리키는 (번호, 시간표 키)는 저장소 시간표에 있어야 한다(오타면 조용히 빈다)."""
    monkeypatch.delenv("BUSHEXA_TIMETABLE_DIR", raising=False)
    keys = {(busno, key) for busno, key, _origin, _ords in PASSAGE_TRIP_ROUTES.values()}
    keys |= {(busno, entry[0]) for busno, outs, ins in JINMOK_TRUNKS for entry in outs + ins}
    keys |= {(busno, key) for busno, names in KTX_PASSAGE_ORIGIN_LEGS.values() for key in names}
    assert [k for k in sorted(keys) if not get_timetable(k[0], 0, k[1])] == []
