"""/timetable 보기 방식 A/B 테스트 — A(시간순: 철도 시각표처럼 분 아래 노선 번호) vs B(노선별 열).

세는 방법·저장소는 /info 노선도 테스트(``services/route_map_ab``)와 같고 같은 SQLite 표에 쌓는다.
이벤트 이름 앞에 ``tt_`` 를 붙여 섞이지 않게 한다. 전환은 ``?view=`` 링크로만 일어나 서버가 모두 세므로
브라우저가 보내는 이벤트는 머무른 시간뿐이다(``services/ab_dwell``).
"""

from __future__ import annotations

from datetime import date

from bushexa.services import route_map_ab

VARIANTS = route_map_ab.VARIANTS

EVENTS: dict[str, tuple[str, str]] = {
    "tt_view_a": ("A 시간순", "노출"),
    "tt_view_b": ("B 노선별", "노출"),
    "tt_switch_to_b": ("A 시간순", "B 노선별로 전환"),
    "tt_switch_to_a": ("B 노선별", "A 시간순으로 전환"),
}
ARMS = (("tt_view_a", "tt_switch_to_b", "A 시간순"), ("tt_view_b", "tt_switch_to_a", "B 노선별"))

db_path_for = route_map_ab.db_path_for


def record(db_path, event: str, today: date) -> None:
    """이벤트 1회를 센다. 알 수 없는 이벤트는 ValueError."""
    route_map_ab.record(db_path, event, today, events=EVENTS)


def summary(db_path, today: date, days: int = 7) -> dict:
    """관리자 화면용 요약(형식은 route_map_ab.summary 와 같다)."""
    return route_map_ab.summary(db_path, today, days, events=EVENTS, arms=ARMS)
