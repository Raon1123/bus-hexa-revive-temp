"""교란 출발 게시판(domain/board_decoy.py) 검증.

자동 브라우저에게 보내는 표는 (1) 진짜 출발 시각을 하나도 남기지 않고, (2) 시각·남은 분·순위가
서로 맞는 그럴듯한 표여야 하며, (3) 같은 seed 면 같은 표여야 한다(같은 분의 새로고침·폴링이 같은 표).
기대값은 아래에서 손으로 만든 스냅샷과 시계 산술로 정한다(도메인 구현값을 읽어 기대값을 세우지 않음).
"""
from __future__ import annotations

from bushexa.domain.board import BoardRow, BoardSnapshot, merge_live_rows
from bushexa.domain.board_decoy import KEEP_ROWS, decoy_snapshot

_CLOCKS = ("08:30", "13:07", "23:55", "00:00")
# 진짜 행이 촘촘할수록 "진짜 시각과 겹치지 않기" 조건이 어렵다 — 일부러 촘촘하게 둔다.
_DENSE_MINUTES = (0, 1, 2, 3, 5, 8, 12, 20, 33, 47)
_COMBOS = (("513", "삼남 (울산역) 방면", "live"), ("713", "신복로터리 방면", "timetable"),
           ("743", "태화강역 방면", "timetable"), ("1115", "남목 방면", "timetable"))


def _hhmm(total: int) -> str:
    total %= 24 * 60
    return f"{total // 60:02d}:{total % 60:02d}"


def _now(clock: str) -> int:
    return int(clock[:2]) * 60 + int(clock[3:])


def _snapshot(clock: str, minutes=_DENSE_MINUTES, error=None) -> BoardSnapshot:
    rows = []
    for i, m in enumerate(minutes):
        bus, terminal, source = _COMBOS[i % len(_COMBOS)]
        rows.append(BoardRow(
            arrival_time=_hhmm(_now(clock) + m), bus_number=bus, present="시험 위치",
            via_string="시험 경유", source=source, arrival_minutes=m, terminal=terminal,
        ))
    ranked = merge_live_rows(rows)
    return BoardSnapshot(current_time=clock, weekday_str="평일", rows=ranked,
                         error=error, is_last_bus=not ranked)


def test_no_real_departure_time_survives():
    """여러 시각·seed 300개에서 교란 표의 어떤 시각도 진짜 행 시각과 같지 않다(실험판의 '가짜 시각이 진짜와 겹침' 결함 회귀 방지)."""
    for clock in _CLOCKS:
        real = _snapshot(clock)
        real_times = {r.arrival_time for r in real.rows}
        for seed in range(300):
            shown = {r.arrival_time for r in decoy_snapshot(real, seed).rows}
            assert not shown & real_times, (clock, seed, shown & real_times)


def test_rows_are_self_consistent():
    """교란 행도 진짜 게시판 규칙을 지킨다: 시각 = 현재 + 남은 분(자정 넘김 포함), 남은 분 1 이상, 이른 순, KEEP_ROWS 행 이하, 첫 행 FIRST."""
    for clock in _CLOCKS:
        real = _snapshot(clock)
        for seed in range(200):
            decoy = decoy_snapshot(real, seed)
            assert 1 <= len(decoy.rows) <= KEEP_ROWS
            minutes = [r.arrival_minutes for r in decoy.rows]
            assert minutes == sorted(minutes)
            for r in decoy.rows:
                assert r.arrival_minutes >= 1
                assert r.arrival_time == _hhmm(_now(clock) + r.arrival_minutes)
            assert decoy.rows[0].rank == "FIRST"
            assert decoy.is_last_bus is False


def test_same_seed_same_board_and_seeds_differ():
    """같은 seed 는 같은 표(워커·폴링 사이 일관), 서로 다른 seed 들은 서로 다른 표를 낸다."""
    real = _snapshot("08:30")
    assert decoy_snapshot(real, 7) == decoy_snapshot(real, 7)
    boards = {tuple((r.arrival_time, r.bus_number) for r in decoy_snapshot(real, s).rows)
              for s in range(20)}
    assert len(boards) > 1


def test_empty_board_still_gets_fake_rows():
    """진짜 행이 없어도(막차 뒤) 예외 없이 가짜 출발을 만든다 — 빈 목록에서 무작위 선택하다 500 이 나지 않게."""
    real = _snapshot("02:10", minutes=())
    assert real.rows == [] and real.is_last_bus
    for seed in range(100):
        decoy = decoy_snapshot(real, seed)
        assert decoy.rows, seed
        assert decoy.is_last_bus is False


def test_single_row_and_header_fields_kept():
    """진짜 행 1건에서도 동작하고, 현재 시각·요일·오류 문구는 진짜 스냅샷 값을 그대로 둔다."""
    real = _snapshot("23:58", minutes=(1,), error="BIS API 오류: 시험")
    for seed in range(100):
        decoy = decoy_snapshot(real, seed)
        assert decoy.current_time == "23:58"
        assert decoy.weekday_str == "평일"
        assert decoy.error == "BIS API 오류: 시험"
        assert real.rows[0].arrival_time not in {r.arrival_time for r in decoy.rows}
