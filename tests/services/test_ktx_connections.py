"""KTX 연계표 배선 검증 — 같은 요일구분 다른 날짜에서 정차역 빌려 오기(순수 dict, 파일·네트워크 없음)."""
from __future__ import annotations

import datetime
import json
import shutil
from pathlib import Path

import pytest

from bushexa.config import AppConfig
from bushexa.domain.ktx_connect import excluded_buses
from bushexa.services.ktx_connections import (
    borrow_stops,
    build_connect_table,
    build_via_buses,
    jinmok_timetables,
    leg_spread_rows,
)
from bushexa.time_utils import KST

ROOT = Path(__file__).resolve().parents[2]
TODAY = datetime.date(2026, 12, 31)


@pytest.fixture
def real_config(tmp_path, monkeypatch):
    """저장소의 실제 시간표, 통과 기록이 쌓이기 전 소요 프로필(고정 사본), 매시 열차가 있는 가짜 철도 시간표."""
    monkeypatch.setenv("BUSHEXA_TIMETABLE_DIR", str(ROOT / "data" / "timetable"))
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    shutil.copy(ROOT / "tests" / "fixtures" / "ktx" / "leg_profile_before_passages.json",
                data_dir / "ktx_leg_profile.json")
    day = TODAY.isoformat()
    pairs = {}
    for key, minute in (("NATH13717-NAT014445", 5), ("NAT014445-NATH13717", 35)):
        trains = [{"no": f"{h}", "grade": "KTX", "dep": f"{day}T{h:02d}:{minute:02d}:00+09:00",
                   "arr": f"{day}T{h:02d}:{minute + 20:02d}:00+09:00"} for h in range(6, 23)]
        pairs[key] = {"dates": {day: {"trains": trains}}}
    (data_dir / "rail_timetable.json").write_text(
        json.dumps({"version": 1, "metro": {}, "trains": {"pairs": pairs}}), encoding="utf-8")
    return AppConfig(api_key="k", database_url="sqlite:///:memory:", session_secret="s",
                     manager_password_path=tmp_path / "pw.txt", data_dir=data_dir,
                     tz=KST, log_level="INFO", log_dir=tmp_path / "logs")


def _computed(table, side):
    return {(s.busno, s.state) for s in table.buses if s.side == side and s.state in ("ok", "proxied")}


@pytest.mark.parametrize("direction, trunks", [("out", {"5001"}), ("in", {"5001", "327"})])
def test_repo_data_computes_only_buses_with_known_legs(real_config, direction, trunks):
    """배포 직후(통과 기록 없음)에는 환승 상대가 가는 편 5001, 오는 편 5001·327 뿐이고 모두 근사다.
    나머지는 조용히 빠지지 않고 no_profile 로 남으며, 시간표 누락은 없다(명세 04 §3.2)."""
    table, errors, _ = build_connect_table(real_config, TODAY, set(), direction=direction,
                                           dest="busan", day=0)
    assert errors == []
    assert _computed(table, "trunk") == {(b, "proxied") for b in trunks}
    waiting = {b for b, _keys in excluded_buses(table.buses, "no_profile")}
    assert {"523", "318", "314", "413", "543"} <= waiting and not (trunks - {"327"}) & waiting
    assert excluded_buses(table.buses, "no_timetable") == []
    used = [r.alt for r in table.rows if r.alt]
    assert len(used) >= 10 and {a.trunk_no for a in used} <= trunks
    assert table.alt_state == "ok" and table.alt_proxied


def test_missing_variant_key_is_not_read_as_main_route(tmp_path):
    """시간표에 변형 편 키가 없으면 get_timetable 이 본선 키로 대신 읽어도 '시간표 없음'으로 다룬다."""
    def provider(busno, day, key):
        return ["05:30", "06:30"] if key.split()[0] == "덕하" else ["07:00"]

    timetables, errors = jinmok_timetables(provider, 0, "out")
    assert ("543", "덕하") in timetables and ("543", "덕하 (양우내안애행)") not in timetables
    assert any("양우내안애행" in e for e in errors)


def test_via_section_lists_only_directions_that_stop_at_unist(real_config):
    """하단 시간표는 UNIST 에 서는 방향만 싣는다. 327 은 양방향, 413·543 은 순환과 행선 변형 편이다."""
    legs = {b["busno"]: [leg["key"] for leg in b["legs"]]
            for b in build_via_buses(real_config, TODAY, set(), 0)}
    assert legs == {
        "314": ["율리"], "318": ["언양", "명촌"], "327": ["삼남", "명촌"],
        "413": ["율리", "율리 (석남사행)"], "523": ["명촌"],
        "543": ["덕하", "덕하 (양우내안애행)"],
    }


def test_spread_table_includes_transfer_partner_legs_once_sampled():
    """환승 상대의 진목회관↔울산역 구간은 표본이 생기면 분포 표에 보인다."""
    stats = {"n": 25, "p10": 11.0, "p50": 12.0, "p90": 13.0}
    profile = {"legs": {"t523_jinmok_station": {"by_day": {"0": {"all": stats}}}}}
    assert [r["key"] for r in leg_spread_rows(profile, 0)] == ["t523_jinmok_station"]


def _t(no, dep, arr, stops=None, day="2026-10-03", with_key=True):
    row = {"no": no, "dep": f"{day}T{dep}:00+09:00", "arr": f"{day}T{arr}:00+09:00"}
    if with_key:
        row["stops"] = stops
    return row


def test_borrow_stops_matches_number_and_times_only():
    """번호·출발·도착 시각이 모두 같은 열차에서만 빌리고, 이미 아는 정차역과 원본은 건드리지 않는다."""
    known = [{"name": "대전", "arr": "08:30"}]
    day = {"trains": [_t("12", "07:21", "09:43"), _t("14", "07:45", "10:16", with_key=False),
                      _t("16", "08:11", "10:33", stops=[{"name": "오송", "arr": "09:40"}])]}
    other = {"trains": [_t("12", "07:21", "09:43", known, day="2026-10-04"),
                        _t("14", "07:46", "10:16", known, day="2026-10-04"),
                        _t("16", "08:11", "10:33", known, day="2026-10-04")]}
    out = borrow_stops(day, [other])
    assert out["trains"][0]["stops"] == known
    assert "stops" not in out["trains"][1]                     # 출발 시각이 달라 빌리지 않음
    assert out["trains"][2]["stops"] == [{"name": "오송", "arr": "09:40"}]
    assert day["trains"][0]["stops"] is None                   # 원본 불변
