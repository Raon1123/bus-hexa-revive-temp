"""자동 브라우저(스크래퍼)용 교란 출발 게시판 뷰모델.

웹 계층(web/scrape_guard.py)이 요청 User-Agent 로 자동 브라우저를 판별하면, 진짜
BoardSnapshot 대신 이 모듈이 만든 스냅샷을 렌더한다(/board, /partial/board, /lite).

만드는 방법:
  1. 진짜 출발 행마다 시각을 앞뒤로 몇 분 옮기고, 일부(SWAP_PROBABILITY)는 다른 노선·방면으로 바꾼다.
  2. 가짜 출발을 EXTRA_ROWS 범위의 건수만큼 더한다.
  3. 표시 시각(HH:MM)은 진짜 행의 시각과 하나도 겹치지 않는다(겹치는 후보는 버린다).
  4. 이른 순으로 KEEP_ROWS 행만 남긴다. 화면에는 "로드가 중단되어 일부만 표시" 안내가 붙는다.

같은 seed 면 같은 결과다. 웹 계층은 분 단위 seed 를 써서 같은 분 안의 새로고침과 HTMX
폴링이 같은 표를 보게 한다. 진짜 행이 없어도(막차 뒤) 가짜 행을 만든다.

순수 함수 — data.constants 와 domain.board 만 import 한다(architecture §3 의존 규칙).
"""
from __future__ import annotations

import random

from bushexa.data.constants import ROUTEID
from bushexa.domain.board import (
    _UNIST_BUSNOS,
    BoardRow,
    BoardSnapshot,
    merge_live_rows,
    via_default,
)

# 남길 행 수 — 2026-12 실험(scrape-defense-lab F3)에서 "편집·추가 후 3행 + 로드 중단 안내"를 시험했다.
KEEP_ROWS = 3
# 진짜 행 시각을 옮기는 폭(분). 0 은 없다 — 진짜 시각을 그대로 두지 않는다.
SHIFT_CHOICES: tuple[int, ...] = (-5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 6, 7, 8, 9)
# 진짜 행을 다른 노선·방면으로 바꿀 확률.
SWAP_PROBABILITY = 0.3
# 더할 가짜 출발 건수(양끝 포함)와 그 시각 범위(현재로부터 분).
EXTRA_ROWS = (2, 4)
EXTRA_MINUTES = (1, 45)
# 진짜 시각과 겹치지 않는 후보를 찾는 시도 횟수 상한(무한 반복 방지).
_MAX_TRIES = 30

_DAY_MINUTES = 24 * 60

# (bus_number, terminal, via_string, present, source)
_Combo = tuple[str, str, str, str, str]


def _timetable_combos() -> list[_Combo]:
    """출발 게시판에 나올 수 있는 노선·방면 조합(시간표 행과 같은 규칙: UNIST 종점 노선은 UNIST 출발만)."""
    combos: list[_Combo] = []
    for route_id, (busno, terminal, departure, _ids) in ROUTEID.items():
        if busno in _UNIST_BUSNOS and departure != "UNIST":
            continue
        combos.append((
            busno, terminal, via_default(route_id, busno, terminal),
            f"{departure} 출발 예정", "timetable",
        ))
    return combos


def _clock_minutes(hhmm: str) -> int:
    """"HH:MM" → 자정부터의 분."""
    return int(hhmm[:2]) * 60 + int(hhmm[3:5])


def _hhmm(total: int) -> str:
    """자정부터의 분(하루를 넘으면 접는다) → "HH:MM"."""
    total %= _DAY_MINUTES
    return f"{total // 60:02d}:{total % 60:02d}"


def _row(combo: _Combo, minutes: int, now_total: int) -> BoardRow:
    busno, terminal, via, present, source = combo
    return BoardRow(
        arrival_time=_hhmm(now_total + minutes),
        bus_number=busno,
        present=present,
        via_string=via,
        source=source,  # type: ignore[arg-type]
        arrival_minutes=minutes,
        terminal=terminal,
    )


def decoy_snapshot(snapshot: BoardSnapshot, seed: int) -> BoardSnapshot:
    """진짜 스냅샷에서 교란 스냅샷을 만든다. 진짜 행 시각은 화면에 하나도 남지 않는다.

    current_time·weekday_str·error 는 그대로 둔다(시계 표시와 오류 배너가 진짜와 달라
    보이지 않게). rows 는 KEEP_ROWS 행 이하이고 FIRST/SECOND 는 merge_live_rows 로 다시 매긴다.
    """
    rng = random.Random(seed)
    now_total = _clock_minutes(snapshot.current_time)
    real_times = {r.arrival_time for r in snapshot.rows}

    real_combos: list[_Combo] = [
        (r.bus_number, r.terminal, r.via_string, r.present, r.source) for r in snapshot.rows
    ]
    combos = list(dict.fromkeys(real_combos + _timetable_combos()))

    def free_minutes(pick) -> int | None:
        """pick() 이 주는 분 가운데 1분 이상이고 진짜 시각과 겹치지 않는 첫 값. 못 찾으면 None."""
        for _ in range(_MAX_TRIES):
            m = pick()
            if m >= 1 and _hhmm(now_total + m) not in real_times:
                return m
        return None

    rows: list[BoardRow] = []
    # 1) 진짜 행 편집: 시각을 옮기고, 일부는 다른 노선·방면으로 바꾼다.
    for real, combo in zip(snapshot.rows, real_combos):
        m = free_minutes(lambda: real.arrival_minutes + rng.choice(SHIFT_CHOICES))
        if m is None:
            continue
        if rng.random() < SWAP_PROBABILITY:
            combo = rng.choice(combos)
        rows.append(_row(combo, m, now_total))

    # 2) 가짜 출발 추가.
    for _ in range(rng.randint(*EXTRA_ROWS)):
        m = free_minutes(lambda: rng.randint(*EXTRA_MINUTES))
        if m is not None:
            rows.append(_row(rng.choice(combos), m, now_total))

    # 같은 (시각, 노선, 방면) 은 한 번만. 정렬·FIRST/SECOND 는 진짜 게시판과 같은 함수로.
    unique = list({(r.arrival_time, r.bus_number, r.terminal): r for r in rows}.values())
    shown = merge_live_rows(unique)[:KEEP_ROWS]

    return BoardSnapshot(
        current_time=snapshot.current_time,
        weekday_str=snapshot.weekday_str,
        rows=shown,
        error=snapshot.error,
        is_last_bus=not shown,
    )
