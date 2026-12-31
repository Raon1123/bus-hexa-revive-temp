"""통과 기록(stop_passage)에서 t* 구간 소요를 만든다(명세 docs/busan-routes/04 §3.0). 네트워크 없음."""
from __future__ import annotations

import datetime

from bushexa.data.constants import BUSAN_NOPO_LEGS, KTX_LEGS
from bushexa.db.connection import create_connection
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
