"""방학 기간 저장소와 방학 시간표 선택 규칙(특별편 > 방학 > 평상시). 네트워크 없음."""
from __future__ import annotations

import datetime
import json
import logging
from types import SimpleNamespace

import pytest

from bushexa.data.timetable import get_timetable, vacation_timetable_dir
from bushexa.services.board_support import regular_timetable_provider, timetable_provider_for
from bushexa.services.leg_profile import Passage, build_leg_profile
from bushexa.services.vacation_periods import VacationPeriodStore, default_vacation_path

START, END = datetime.date(2026, 6, 2), datetime.date(2026, 6, 5)
NORMAL, VACATION, SPECIAL = "07:00", "07:03", "09:00"


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _table(time, keys=("명촌",), days=("0", "1", "2")):
    return {day: {key: [time] for key in keys} for day in days}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """평상시 513·327 표, 방학 513 표(327 은 방학 파일 없음), 방학 기간 06-02~06-05."""
    tt = tmp_path / "timetable"
    monkeypatch.setenv("BUSHEXA_TIMETABLE_DIR", str(tt))
    _write(tt / "513.json", _table(NORMAL))
    _write(tt / "327.json", _table(NORMAL))
    _write(vacation_timetable_dir() / "513.json", _table(VACATION))
    config = SimpleNamespace(data_dir=tmp_path / "data")
    VacationPeriodStore(default_vacation_path(config.data_dir)).add(START.isoformat(), END.isoformat())
    return config, tt


def test_vacation_dir_is_sibling_of_timetable_dir(env):
    """방학 표 폴더는 평상시 폴더 안이 아니라 형제 폴더여야 평상시 표와 섞이지 않는다."""
    _config, tt = env
    assert vacation_timetable_dir() == tt.parent / "timetable_vacation"


@pytest.mark.parametrize("day, expected", [
    (START - datetime.timedelta(days=1), NORMAL), (START, VACATION),
    (END, VACATION), (END + datetime.timedelta(days=1), NORMAL),
])
def test_period_includes_both_ends(env, day, expected):
    """방학 시작일과 끝 날은 방학 표, 그 바깥 하루는 평상시 표를 쓴다."""
    config, _tt = env
    assert timetable_provider_for(config, day, set())("513", 0, "명촌") == [expected]


def test_route_without_vacation_file_uses_normal_table(env):
    """327 처럼 방학 파일이 없는 노선은 방학 기간에도 평상시 표를 쓰고, 방학 표를 읽었다고 표시하지 않는다."""
    config, _tt = env
    provider = timetable_provider_for(config, START, set())
    assert provider("327", 0, "명촌") == [NORMAL]
    assert not provider.vacation_hits
    provider("513", 0, "명촌")
    assert provider.vacation_hits == {"513"}


def test_missing_key_in_vacation_table_is_unknown_not_normal(env):
    """방학 표가 있는 노선에서 빠진 출발지·요일은 평상시 시각으로 채우지 않고 KeyError(모름)로 알린다.
    1413 방학 표처럼 한 방향만 있을 때 두 표가 섞이면 틀린 시각이 나온다."""
    config, tt = env
    _write(tt / "513.json", _table(NORMAL, keys=("명촌", "삼남")))
    _write(vacation_timetable_dir() / "513.json", _table(VACATION, days=("0",)))
    provider = timetable_provider_for(config, START, set())
    for day, origin in ((0, "삼남"), (1, "명촌")):
        with pytest.raises(KeyError, match="방학 시간표에 513"):
            provider("513", day, origin)
    assert provider("513", 0, "명촌") == [VACATION]


def test_special_edition_wins_over_vacation(env):
    """방학 기간 안의 특별편 지정일에는 특별편이 방학 표보다 우선한다."""
    config, tt = env
    _write(tt / "special" / "exam" / "513.json", _table(SPECIAL))
    _write(config.data_dir / "special_timetables.json", {START.strftime("%Y%m%d"): "exam"})
    provider = timetable_provider_for(config, START, set())
    assert provider("513", 0, "명촌") == [SPECIAL]
    assert not provider.vacation_hits
    assert provider("327", 0, "명촌") == [NORMAL]     # 특별편에 없는 노선
    # 요일 탭을 고른 화면은 특별편을 쓰지 않고 방학 여부만 본다
    assert regular_timetable_provider(config, START)("513", 0, "명촌") == [VACATION]


def test_special_edition_missing_route_falls_back_to_vacation(env):
    """특별편에 없는 노선은 방학 기간이면 방학 표(평일)를 쓴다."""
    config, tt = env
    _write(tt / "special" / "exam" / "327.json", _table(SPECIAL))
    _write(config.data_dir / "special_timetables.json", {START.strftime("%Y%m%d"): "exam"})
    assert timetable_provider_for(config, START, set())("513", 0, "명촌") == [VACATION]


def test_without_periods_provider_is_plain_get_timetable(tmp_path):
    """방학 기간이 없으면 기존 조회 함수를 그대로 돌려준다(평상시 동작 불변)."""
    config = SimpleNamespace(data_dir=tmp_path / "data")
    assert regular_timetable_provider(config, START) is get_timetable


@pytest.mark.parametrize("start, end", [
    ("2026-07-10", "2026-07-01"),      # 역순
    ("2026-06-05", "2026-06-10"),      # 끝 날이 겹침
    ("2026-05-01", "2026-06-30"),      # 감싸는 겹침
    ("20260701", "2026-07-10"),        # 형식 오류
    ("2026-02-30", "2026-03-10"),      # 없는 날짜
    ("", "2026-07-10"),
])
def test_invalid_period_is_rejected_and_file_unchanged(env, start, end):
    """겹침·역순·형식 오류는 저장을 거부하고 기존 파일을 바꾸지 않는다."""
    config, _tt = env
    path = default_vacation_path(config.data_dir)
    before = path.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        VacationPeriodStore(path).add(start, end)
    assert path.read_text(encoding="utf-8") == before


def test_multiple_periods_and_remove(env):
    """겹치지 않는 기간은 여러 개 저장되고 시작일 순으로 읽히며 하나만 지울 수 있다."""
    config, _tt = env
    store = VacationPeriodStore(default_vacation_path(config.data_dir))
    store.add("2025-12-20", "2026-02-28")
    assert [p["start"] for p in store.load()] == ["2025-12-20", "2026-06-02"]
    assert store.remove("2025-12-20", "2026-02-28")
    assert not store.remove("2025-12-20", "2026-02-28")
    assert store.load() == [{"start": "2026-06-02", "end": "2026-06-05"}]


@pytest.mark.parametrize("content", ["{not json", '{"start": "x"}', '[1, {"start": "2026-06-09"}]'])
def test_broken_file_reads_as_no_vacation_with_warning(tmp_path, content):
    """파손·형식 오류 파일은 예외 없이 빈 목록으로 읽고 경고를 남긴다."""
    path = default_vacation_path(tmp_path)
    path.write_text(content, encoding="utf-8")
    warnings = []

    class _Catch(logging.Handler):
        def emit(self, record):
            warnings.append(record)

    logger = logging.getLogger("bushexa.services.vacation_periods")
    handler = _Catch(level=logging.WARNING)
    logger.addHandler(handler)
    try:
        assert VacationPeriodStore(path).load() == []
    finally:
        logger.removeHandler(handler)
    assert warnings


def test_trip_matching_uses_the_table_of_the_service_day(env):
    """편 맞추기는 운행일의 표를 쓴다. 방학 전날은 평상시 07:00, 첫날은 방학 07:03 출발에 맞춘다."""
    config, _tt = env
    _write(vacation_timetable_dir() / "327.json", _table(VACATION))
    passages = []
    for day in (START - datetime.timedelta(days=1), START):
        def at(hhmm, day=day):
            h, m = map(int, hhmm.split(":"))
            return datetime.datetime.combine(day, datetime.time(h, m))
        passages += [Passage(at("07:40"), "196040236", "196900819", "A", True, at("07:00"), 39),
                     Passage(at("07:55"), "196015429", "196900819", "A", True, at("07:41"), 13)]
    profile = build_leg_profile(passages, set(), generated_at="x", sources=[],
                                timetable_for=lambda d: timetable_provider_for(config, d, set()))
    stats = profile["legs"]["t327_origin_jinmok"]["by_day"]["0"]["all"]
    assert (stats["n"], stats["min"], stats["max"]) == (2, 37, 40)
