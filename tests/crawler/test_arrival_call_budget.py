"""arrival poller 의 기본 휴식값이 울산 도착정보 일일 한도 안에 드는지 검증한다(PM-019). 네트워크 없음.

폴러는 '사이클을 마치고 휴식'하므로 응답이 빠를수록 호출이 는다. 그래서 응답 시간 0 을 상한으로 본다.
"""
from __future__ import annotations

import datetime
import threading

from bushexa import cli
from bushexa.crawler import arrival_poller
from bushexa.crawler.arrival_poller import PassageRecorder, run_arrival_poller
from bushexa.data.constants import PASSAGE_FETCH_BUDGET_SECONDS, PASSAGE_MAX_GAP_SECONDS
from bushexa.time_utils import KST

# data.go.kr 울산 버스도착정보의 하루 한도(2027-01-01 운영에서 확인).
ULSAN_DAILY_LIMIT = 100_000
# 국토부 위치조회가 실패할 때 쓰는 울산 대체 조회의 몫(휴일 하루 표본 약 2.8만 회).
FALLBACK_RESERVE = 30_000


def _default_poll() -> float:
    """운영(supervisord)은 ``--poll`` 없이 띄우므로 파서 기본값이 실제 휴식값이다."""
    return cli.build_parser().parse_args(["arrival-loop"]).poll


class _Clock:
    def __init__(self, start):
        self.t = start

    def now(self):
        return self.t


class _CountingClient:
    def __init__(self):
        self.calls = 0

    def fetch_arrivals_strict(self, stop_id):
        self.calls += 1
        return []


class _NullRepo:
    def upsert(self, stop_id, payload, fetched_at):
        pass

    def insert_batch(self, events):
        pass


def test_default_rest_keeps_daily_calls_within_quota():
    """기본 휴식값으로 24시간(통과 기록용 14곳 포함)을 돌린 호출 수가, 대체 조회 몫을 뺀 한도를 넘지 않는다."""
    start = datetime.datetime(2027, 1, 4, 0, 0, 0, tzinfo=KST)
    clock = _Clock(start)
    stop = threading.Event()
    client = _CountingClient()

    def sleep(seconds):
        clock.t += datetime.timedelta(seconds=seconds)
        if clock.t - start >= datetime.timedelta(days=1):
            stop.set()

    run_arrival_poller(config=None, repo=_NullRepo(), client=client, clock=clock, sleep=sleep,
                       stop_event=stop, poll_seconds=_default_poll(),
                       passage=PassageRecorder(_NullRepo()))

    assert client.calls <= ULSAN_DAILY_LIMIT - FALLBACK_RESERVE


def test_default_rest_survives_one_missed_call_in_passage_detection():
    """한 번 호출이 실패해 두 사이클이 걸려도 통과 판정의 최대 간격 안이다."""
    assert 2 * (_default_poll() + PASSAGE_FETCH_BUDGET_SECONDS) < PASSAGE_MAX_GAP_SECONDS


def test_cli_and_poller_defaults_are_the_same():
    """CLI 기본값과 폴러 모듈 기본값이 따로 바뀌지 않는다."""
    assert _default_poll() == arrival_poller._DEFAULT_POLL
