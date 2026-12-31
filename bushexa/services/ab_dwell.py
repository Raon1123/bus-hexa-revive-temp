"""A/B 테스트 방식별 머무른 시간 — 화면을 처음 벗어날 때까지 보고 있던 시간을 구간별로 센다.

브라우저(static/js/ab_dwell.js)가 화면을 연 뒤 처음 벗어날 때(탭 전환·닫기·다른 화면으로 이동) 한 번
밀리초를 보낸다. 시간 값이나 개인 식별 정보는 저장하지 않고, 아래 구간 중 하나의 횟수만 1 늘린다.
구간으로 세므로 오래 켜 둔 화면 하나가 결과를 크게 바꾸지 않고, 중앙값이 어느 구간인지 알 수 있다.

저장은 ``services/route_map_ab`` 의 표를 함께 쓴다(이벤트 ``<접두어>dwell_<방식>_<구간>``).
"""

from __future__ import annotations

import re
from datetime import date

from bushexa.services import route_map_ab

# (구간 이름, 상한 초(미만), 표시). 마지막은 상한 없음. 이름을 바꾸면 쌓인 기록과 끊긴다.
BUCKETS: tuple[tuple[str, float, str], ...] = (
    ("lt5", 5, "5초 미만"),
    ("lt10", 10, "5~10초"),
    ("lt20", 20, "10~20초"),
    ("lt30", 30, "20~30초"),
    ("lt60", 60, "30초~1분"),
    ("lt120", 120, "1~2분"),
    ("lt300", 300, "2~5분"),
    ("ge300", float("inf"), "5분 이상"),
)
# A/B 테스트마다 다른 접두어. 이벤트 접두어(route_map_ab: 없음, timetable_ab: tt_)와 같다.
ROUTE_MAP = ""
TIMETABLE = "tt_"

_MS_RE = re.compile(r"[0-9]{1,9}")


def _event(prefix: str, variant: str, bucket: str) -> str:
    return f"{prefix}dwell_{variant}_{bucket}"


def _events(prefix: str) -> frozenset[str]:
    return frozenset(_event(prefix, v, b) for v in route_map_ab.VARIANTS for b, _, _ in BUCKETS)


def event_from_form(prefix: str, form) -> str | None:
    """브라우저가 보낸 ``e=dwell&v=a|b&ms=<밀리초>`` → 이벤트 이름. 형식이 틀리면 None."""
    variant, ms = form.get("v", ""), form.get("ms", "")
    if form.get("e") != "dwell" or variant not in route_map_ab.VARIANTS or not _MS_RE.fullmatch(ms):
        return None
    seconds = int(ms) / 1000
    return _event(prefix, variant, next(b for b, upper, _ in BUCKETS if seconds < upper))


def record(db_path, prefix: str, event: str, today: date) -> None:
    """머무른 시간 1건을 센다. 그 테스트의 이벤트가 아니면 ValueError."""
    route_map_ab.record(db_path, event, today, events=_events(prefix))


def _spread(counts: list[int]) -> dict:
    n = sum(counts)
    median, seen = None, 0
    for (_, _, label), c in zip(BUCKETS, counts):
        seen += c
        if n and seen * 2 >= n:
            median = label
            break
    return {"n": n, "median": median, "shares": [c / n if n else None for c in counts]}


def summary(db_path, prefix: str, names: dict[str, str], today: date, days: int = 7) -> dict:
    """관리자 화면용: 방식별 (최근 days일, 전체) 표본 수·중앙값 구간·구간별 비율."""
    data = route_map_ab.load_counts(db_path, None, today, _events(prefix))
    since = route_map_ab.window_start(today, days)

    def counts(variant: str, first_day: str) -> list[int]:
        return [sum(day.get(_event(prefix, variant, b), 0) for d, day in data.items() if d >= first_day)
                for b, _, _ in BUCKETS]

    return {
        "days": days,
        "labels": [label for _, _, label in BUCKETS],
        "arms": [{"name": names[v], "recent": _spread(counts(v, since)), "total": _spread(counts(v, ""))}
                 for v in route_map_ab.VARIANTS],
    }
