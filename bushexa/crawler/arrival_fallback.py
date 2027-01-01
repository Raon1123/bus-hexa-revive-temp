"""울산 도착정보를 받지 못할 때 국토부 도착정보로 대신한다(PM-019). arrival poller 가 쓴다.

- 울산이 답하지 않은 정류장만 부른다. 평소에는 부르지 않는다.
- 한 정류장을 ``MOLIT_ARRIVAL_MIN_INTERVAL_SECONDS`` 보다 자주 부르지 않는다(수집 주기를 짧게 저장해도).
- 하루 호출 수는 파일에 남겨 재시작해도 이어 세고, 상한에 닿으면 그날은 멈춘다.
- 01~05시에는 부르지 않는다.
"""
from __future__ import annotations

import datetime
import logging
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterator

import requests

from bushexa.api_clients.errors import QUOTA_EXCEEDED
from bushexa.api_clients.ulsan_bis import Arrival
from bushexa.crawler.state import JSONFileStore
from bushexa.data.constants import (
    MOLIT_ARRIVAL_DAILY_CALLS,
    MOLIT_ARRIVAL_MIN_INTERVAL_SECONDS,
    PASSAGE_NIGHT_HOURS,
    STOP_IDS,
)
from bushexa.fileio import atomic_write_json, read_json

logger = logging.getLogger("bushexa.crawler.arrival_fallback")

_POSITION_MAX_AGE_SECONDS = 180

Positions = dict[tuple[str, str], str]


def govtrack_positions(state_path: Path, now: datetime.datetime) -> Positions:
    """위치 수집기가 최근에 본 (route_id, 차량) → 정류장 이름. 국토부 도착정보에 없는 현재 위치를 채운다."""
    out: Positions = {}
    for key, (node_id, _ord, seen_at) in JSONFileStore(state_path).load().items():
        name = STOP_IDS.get(node_id)
        if not name or not seen_at:
            continue
        try:
            age = (now - datetime.datetime.fromisoformat(seen_at)).total_seconds()
        except (TypeError, ValueError):
            continue
        if age <= _POSITION_MAX_AGE_SECONDS:
            out[key] = name
    return out


class ArrivalFallback:
    """국토부 호출의 시기와 하루 호출 수를 정한다. 상태는 poller 실행 하나에 속하고 호출 수만 파일에 남는다."""

    def __init__(self, client, *, usage_path: Path | None = None,
                 positions: Callable[[datetime.datetime], Positions] | None = None,
                 daily_calls: int = MOLIT_ARRIVAL_DAILY_CALLS):
        self.client = client
        self.usage_path = usage_path
        self.positions = positions
        self.daily_calls = daily_calls
        self._next_at: dict[str, datetime.datetime] = {}   # 국토부를 다시 불러도 되는 때
        self._serving: set[str] = set()                    # 지금 국토부 정보로 채운 정류장
        self._exhausted_on: str | None = None              # 국토부가 한도 초과로 답한 날
        saved = read_json(usage_path, {}, expect=dict, warn_label="국토부 호출 수", logger=logger) \
            if usage_path else {}
        self._date = str(saved.get("date", ""))
        calls = saved.get("calls", 0)
        self._calls = calls if isinstance(calls, int) else 0

    @property
    def serving(self) -> int:
        """지금 국토부 정보로 채운 정류장 수."""
        return len(self._serving)

    def calls_on(self, now: datetime.datetime) -> int:
        """``now`` 날짜에 부른 횟수."""
        return self._calls if self._date == now.date().isoformat() else 0

    def ulsan_ok(self, stop_id: str) -> None:
        self._serving.discard(stop_id)

    def fetch(self, failed_stops: list[str], clock) -> Iterator[tuple[str, list[Arrival]]]:
        """울산이 실패한 정류장 가운데 부를 때가 된 곳을 차례로 불러 성공한 것만 yield한다.

        네트워크 오류나 한도 초과에서 그 회차를 멈춘다. 어떤 실패도 예외로 내지 않는다(ADR-013).
        """
        now = clock.now()
        today = now.date().isoformat()
        if PASSAGE_NIGHT_HOURS[0] <= now.hour < PASSAGE_NIGHT_HOURS[1] or self._exhausted_on == today:
            self._serving.clear()
            return
        if self._date != today:
            self._date, self._calls = today, 0
        due = [s for s in failed_stops if s not in self._next_at or now >= self._next_at[s]]
        if not due:
            return
        # 회차가 중간에 멈춰도 다음에는 못 부른 곳부터 — 답이 없는 한 곳이 나머지를 막지 않게.
        due.sort(key=lambda s: self._next_at.get(s, now - datetime.timedelta(days=1)))
        interval = datetime.timedelta(seconds=MOLIT_ARRIVAL_MIN_INTERVAL_SECONDS)
        positions = self._read_positions(now)
        before = self._calls
        try:
            for stop_id in due:
                if self._calls >= self.daily_calls:
                    logger.error("국토부 도착정보 하루 상한 %d회에 닿아 멈춤", self.daily_calls)
                    self._exhausted_on = today
                    return
                self._calls += 1
                self._next_at[stop_id] = now + interval
                self._serving.discard(stop_id)
                try:
                    arrivals = self.client.fetch_arrivals_strict(stop_id)
                except requests.exceptions.RequestException as exc:
                    logger.error("국토부 도착정보 호출 실패 stop=%s (이번 회차 중단): %s", stop_id, exc)
                    return
                except Exception as exc:
                    logger.error("국토부 도착정보 오류 stop=%s: %s", stop_id, exc)
                    if getattr(exc, "result_code", None) == QUOTA_EXCEEDED:
                        self._exhausted_on = today
                        return
                    continue
                self._serving.add(stop_id)
                yield stop_id, [replace(a, present_stop=positions.get((a.route_id, a.vehicle_no))
                                        or a.present_stop) for a in arrivals]
        finally:
            if self._calls != before:
                self._save()
                logger.info("국토부 도착정보 %d곳 조회(오늘 %d회)", self._calls - before, self._calls)

    def _read_positions(self, now: datetime.datetime) -> Positions:
        if self.positions is None:
            return {}
        try:
            return self.positions(now)
        except Exception as exc:
            logger.warning("차량 위치를 읽지 못함(남은 정류장 수로 표시): %s", exc)
            return {}

    def _save(self) -> None:
        if self.usage_path is None:
            return
        try:
            atomic_write_json(self.usage_path, {"date": self._date, "calls": self._calls})
        except OSError as exc:
            logger.error("국토부 호출 수 저장 실패: %s", exc)
