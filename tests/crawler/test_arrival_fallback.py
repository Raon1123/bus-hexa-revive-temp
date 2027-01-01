"""울산 도착정보가 막혔을 때 국토부로 대신하기(PM-019): 언제 부르고, 얼마나 부르고, 무엇을 기록하지 않는가."""
from __future__ import annotations

import datetime
import json
import threading

import requests

from bushexa.api_clients.errors import TagoError, UlsanBisError
from bushexa.api_clients.ulsan_bis import Arrival
from bushexa.crawler.arrival_fallback import ArrivalFallback, govtrack_positions
from bushexa.crawler.arrival_poller import run_arrival_poller
from bushexa.data.constants import (
    MOLIT_ARRIVAL_DAILY_CALLS,
    MOLIT_ARRIVAL_MAX_AGE_SECONDS,
    SERACH_STOPS,
    STOP_IDS,
)
from bushexa.time_utils import KST

NOON = datetime.datetime(2027, 1, 1, 12, 0, tzinfo=KST)
QUOTA = UlsanBisError("22", "LIMITED NUMBER OF SERVICE REQUESTS EXCEEDS ERROR")


class _Clock:
    def __init__(self, at=NOON):
        self.at = at

    def now(self):
        return self.at

    def sleep(self, seconds):
        self.at += datetime.timedelta(seconds=seconds)


class _Ulsan:
    """``answer(stop_id, 몇 번째 호출)`` 이 예외면 올리고 아니면 돌려준다."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def fetch_arrivals_strict(self, stop_id):
        self.calls.append(stop_id)
        out = self.answer(stop_id, len(self.calls))
        if isinstance(out, Exception):
            raise out
        return out


class _Molit(_Ulsan):
    def __init__(self, answer=None):
        super().__init__(answer or (lambda stop, n: [Arrival("R", "3개 정류장 전", "울산1", 300, source="molit")]))


class _Repo:
    def __init__(self):
        self.rows = []

    def upsert(self, stop_id, payload, fetched_at):
        self.rows.append((stop_id, [p["source"] for p in payload]))


class _Passage:
    def __init__(self):
        self.seen, self.asked = [], 0

    def due_stops(self, now):
        self.asked += 1
        return ["EXTRA"]

    def attempted(self, stop_id):
        pass

    def observe(self, stop_id, arrivals, at):
        self.seen.append(stop_id)


class _Status:
    def __init__(self):
        self.records = []

    def write(self, **record):
        self.records.append(record)


def _run(ulsan, molit, *, cycles=1, clock=None, **kwargs):
    clock = clock or _Clock()
    repo = _Repo()
    fallback = kwargs.pop("fallback", None) or ArrivalFallback(molit)
    run_arrival_poller(None, repo=repo, client=ulsan, clock=clock, sleep=clock.sleep,
                       stop_event=threading.Event(), max_cycles=cycles, poll_seconds=45,
                       fallback=fallback, **kwargs)
    return repo


def test_healthy_ulsan_never_calls_molit():
    """평소에는 국토부를 부르지 않는다 — 울산이 막혔을 때 쓸 호출을 남긴다."""
    molit = _Molit()
    _run(_Ulsan(lambda *_: []), molit, cycles=10)
    assert molit.calls == []


def test_quota_exceeded_switches_every_stop_at_once():
    """울산이 한도 초과로 답하면 한 번만 부르고 멈추며, 같은 회차에 18곳을 모두 국토부로 채운다."""
    ulsan, molit, passage = _Ulsan(lambda *_: QUOTA), _Molit(), _Passage()
    repo = _run(ulsan, molit, passage=passage)
    assert len(ulsan.calls) == 1
    assert repo.rows == [(s, ["molit"]) for s in SERACH_STOPS]
    assert passage.seen == []   # 통과 판정에는 울산 정보만 쓴다


def test_blocked_ulsan_is_rechecked_every_ten_minutes_and_resumes():
    """막힌 동안 울산은 10분에 한 번, 한 곳만 불러 본다. 풀리면 그 회차부터 모두 울산으로 돌아간다."""
    clock = _Clock()
    reopened = NOON + datetime.timedelta(minutes=25)
    ulsan = _Ulsan(lambda *_: QUOTA if clock.at < reopened else [])
    molit = _Molit()
    status = _Status()
    _run(ulsan, molit, cycles=50, clock=clock, status_writer=status)   # 37분
    blocked = [r for r in status.records if r["cycle_started_at"] < reopened]
    assert len([r for r in blocked if "22" in r["last_error_msg"] or "LIMITED" in r["last_error_msg"]]) == 3
    assert all(r["stops_fallback"] == len(SERACH_STOPS) for r in blocked)
    assert status.records[-1]["stops_ok"] == len(SERACH_STOPS)
    assert status.records[-1]["stops_fallback"] == 0


def test_passage_only_stops_are_not_called_while_blocked():
    """한도 초과 중에는 통과 기록용 정류장도 부르지 않는다."""
    ulsan, passage = _Ulsan(lambda *_: QUOTA), _Passage()
    _run(ulsan, _Molit(), cycles=3, passage=passage)
    assert "EXTRA" not in ulsan.calls and len(ulsan.calls) == 1


def test_single_stop_failure_waits_before_using_molit():
    """정류장 하나가 한 번 실패했다고 부르지 않는다. 2분 넘게 답이 없을 때 그 정류장만 부른다."""
    bad = SERACH_STOPS[3]
    clock = _Clock()
    ulsan = _Ulsan(lambda stop, n: UlsanBisError("300") if stop == bad and clock.at > NOON else [])
    molit = _Molit()
    _run(ulsan, molit, cycles=3, clock=clock)   # 실패 45·90초째
    assert molit.calls == []
    clock.at = NOON
    _run(ulsan, molit, cycles=4, clock=clock)   # 135초째
    assert molit.calls == [bad]


def test_unresponsive_ulsan_does_not_hold_the_cycle():
    """울산이 아예 답하지 않으면 세 곳까지만 기다리고 그 회차를 멈춘 뒤 국토부로 채운다."""
    ulsan, molit = _Ulsan(lambda *_: requests.exceptions.ConnectTimeout("timed out")), _Molit()
    repo = _run(ulsan, molit)
    assert len(ulsan.calls) == 3
    assert len(repo.rows) == len(SERACH_STOPS)


def test_daily_calls_stay_within_limit_and_screen_stays_filled():
    """울산이 하루 종일 막혀도 국토부 호출은 상한 안이고, 낮 동안 어느 정류장도 화면에서 숨는 시간(5분)보다
    오래 비지 않는다."""
    clock = _Clock(NOON.replace(hour=0))
    filled = []

    def answer(stop, n):
        filled.append((stop, clock.at))
        return []

    molit = _Molit(answer)
    fallback = ArrivalFallback(molit)
    _run(_Ulsan(lambda *_: QUOTA), molit, clock=clock, fallback=fallback, cycles=24 * 3600 // 45 - 1)
    assert MOLIT_ARRIVAL_DAILY_CALLS * 0.8 < len(molit.calls) <= MOLIT_ARRIVAL_DAILY_CALLS
    for stop in SERACH_STOPS:
        times = [at for s, at in filled if s == stop and at.hour >= 5]
        assert max((b - a).total_seconds() for a, b in zip(times, times[1:])) <= MOLIT_ARRIVAL_MAX_AGE_SECONDS
        assert times[-1].hour == 23 and times[-1].minute >= 55
    assert not [1 for _s, at in filled if 1 <= at.hour < 5]


def test_call_count_survives_restart_and_resets_next_day(tmp_path):
    """오늘 부른 수를 파일에 남겨 재시작해도 이어 세고, 상한에 닿으면 멈춘다. 날짜가 바뀌면 0부터 센다."""
    path = tmp_path / "usage.json"
    path.write_text(json.dumps({"date": "2027-01-01", "calls": MOLIT_ARRIVAL_DAILY_CALLS - 2}))
    molit = _Molit()
    fallback = ArrivalFallback(molit, usage_path=path)
    _run(_Ulsan(lambda *_: QUOTA), molit, fallback=fallback, cycles=3)
    assert len(molit.calls) == 2
    assert json.loads(path.read_text()) == {"date": "2027-01-01", "calls": MOLIT_ARRIVAL_DAILY_CALLS}
    tomorrow = _Clock(NOON + datetime.timedelta(days=1))
    _run(_Ulsan(lambda *_: QUOTA), molit, fallback=fallback, clock=tomorrow)
    assert json.loads(path.read_text()) == {"date": "2027-01-02", "calls": len(SERACH_STOPS)}


def test_molit_limit_or_outage_does_not_stop_the_poller():
    """국토부도 한도 초과면 그날은 더 부르지 않고, 무응답이면 그 회차만 멈춘다. 수집은 이어진다."""
    limited = _Molit(lambda *_: TagoError("22", "한도 초과"))
    status = _Status()
    _run(_Ulsan(lambda *_: QUOTA), limited, cycles=5, status_writer=status)
    assert len(limited.calls) == 1
    assert (len(status.records), status.records[-1]["stops_fallback"]) == (5, 0)
    down = _Molit(lambda *_: requests.exceptions.ReadTimeout("timed out"))
    _run(_Ulsan(lambda *_: QUOTA), down, cycles=2)
    assert down.calls == list(SERACH_STOPS[:2])


def test_position_comes_from_location_tracker_when_recent(tmp_path):
    """위치 수집기가 3분 안에 본 차는 그 정류장 이름을, 아니면 남은 정류장 수를 현재 위치로 쓴다."""
    node, name = next(iter(STOP_IDS.items()))
    state = tmp_path / "govtrack_state.json"

    def shown(seen_at):
        state.write_text(json.dumps([["R", "울산1", node, 5, seen_at.isoformat()]]))
        fallback = ArrivalFallback(_Molit(), positions=lambda now: govtrack_positions(state, now))
        [(_, [arrival])] = list(fallback.fetch(["S"], _Clock(), ulsan_blocked=True))
        return arrival.present_stop

    assert shown(NOON - datetime.timedelta(seconds=60)) == name
    assert shown(NOON - datetime.timedelta(seconds=600)) == "3개 정류장 전"
