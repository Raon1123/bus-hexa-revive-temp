"""도착정보 poller 의 통과 기록(명세 04 §3.0): 실패 응답 처리·14곳 추가 조회 주기·기록 실패 격리. 네트워크 없음."""
from __future__ import annotations

import datetime
import logging
import sqlite3
import threading
from types import SimpleNamespace

import requests

from bushexa.api_clients.errors import UlsanBisError
from bushexa.api_clients.ulsan_bis import Arrival
from bushexa.crawler.arrival_poller import PassageRecorder, _fetch_extra, run_arrival_poller
from bushexa.data.constants import (
    PASSAGE_AUX_STOPS,
    PASSAGE_EXTRA_STOPS,
    PASSAGE_FETCH_TIMEOUT_SECONDS,
    PASSAGE_STOPS,
    SERACH_STOPS,
)
from bushexa.db.repo_passage import StopPassageRepo
from bushexa.db.schema import create_schema
from bushexa.time_utils import KST

STOP = "196040236"       # 진목회관(UNIST 방면) — SERACH_STOPS 에도 있는 고정점


class _Clock:
    def __init__(self, hour=8):
        self.t = datetime.datetime(2026, 6, 1, hour, 0, 0, tzinfo=KST)

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += datetime.timedelta(seconds=seconds)


class _ScriptClient:
    """정류장 STOP 은 사이클마다 대본(목록 또는 예외)을, 나머지는 빈 목록을 돌려준다."""

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[str] = []

    def fetch_arrivals_strict(self, stop_id):
        self.calls.append(stop_id)
        if stop_id != STOP:
            return []
        item = self.script.pop(0) if self.script else []
        if isinstance(item, Exception):
            raise item
        return item

    def fetch_arrivals(self, stop_id):
        raise AssertionError("poller 는 오류를 구별하는 조회 경로를 써야 한다")


class _Repo:
    def __init__(self):
        self.upserts = []

    def upsert(self, stop_id, payload, fetched_at):
        self.upserts.append((stop_id, payload))

    def of(self, stop_id):
        return [p for s, p in self.upserts if s == stop_id]


BUS = [Arrival(route_id="196000421", present_stop="진목", vehicle_no="A", arrival_time=20,
               stops_left=0, route_name="513")]


def run(client, repo, passage, clock, cycles, poll=10, **kw):
    run_arrival_poller(config=None, repo=repo, client=client, clock=clock, sleep=clock.sleep,
                       stop_event=threading.Event(), max_cycles=cycles, poll_seconds=poll,
                       passage=passage, **kw)


def passage_db(tmp_path):
    conn = sqlite3.connect(tmp_path / "p.db")
    create_schema(conn)
    return conn


def rows(conn):
    return conn.execute("SELECT passed_at, stop_id, route_id, route_name, vehicle_number, first_seen_at, "
                        "first_stops_left FROM stop_passage").fetchall()


def test_passage_is_written_from_two_successful_misses(tmp_path):
    """성공 응답에서 두 번 연속 사라진 차가 stop_passage 에 KST 벽시계 문자열로 적히고 bus_timelog 는 그대로다."""
    conn = passage_db(tmp_path)
    clock = _Clock()
    run(_ScriptClient([BUS, [], []]), _Repo(), PassageRecorder(StopPassageRepo(conn)), clock, 3)
    assert rows(conn) == [("20260601_08:00:10", STOP, "196000421", "513", "A", "20260601_08:00:00", 0)]
    assert conn.execute("SELECT COUNT(*) FROM bus_timelog").fetchone() == (0,)


def test_failed_fetch_keeps_cache_and_is_not_a_disappearance(tmp_path):
    """호출 실패는 '버스 없음'이 아니다 — 캐시를 덮지 않고(직전 도착정보 유지) 통과 판정에도 넣지 않는다."""
    conn = passage_db(tmp_path)
    repo, clock = _Repo(), _Clock()
    error = UlsanBisError("300", "실패")
    run(_ScriptClient([BUS, error, error, BUS]), repo, PassageRecorder(StopPassageRepo(conn)), clock, 4)
    assert [len(p) for p in repo.of(STOP)] == [1, 1]        # 실패한 두 사이클은 upsert 가 없다
    assert rows(conn) == []


def test_extra_stops_are_polled_every_30_seconds_and_not_cached(tmp_path):
    """SERACH_STOPS 밖 14곳은 30초가 지난 사이클에만 끼워 부르고(10초 주기면 3번에 1번) 캐시에는 넣지 않는다.
    기존 정류장은 사이클마다 그대로 부른다."""
    client, repo, clock = _ScriptClient([]), _Repo(), _Clock()
    run(client, repo, PassageRecorder(StopPassageRepo(passage_db(tmp_path))), clock, 7)
    assert len(PASSAGE_EXTRA_STOPS) == 14 and not set(PASSAGE_EXTRA_STOPS) & set(SERACH_STOPS)
    assert set(PASSAGE_EXTRA_STOPS) < set(PASSAGE_STOPS + PASSAGE_AUX_STOPS)
    assert {s: client.calls.count(s) for s in PASSAGE_EXTRA_STOPS} == {s: 3 for s in PASSAGE_EXTRA_STOPS}
    assert all(client.calls.count(s) == 7 for s in SERACH_STOPS)
    assert {s for s, _p in repo.upserts} == set(SERACH_STOPS)


def test_extra_stops_rest_between_1_and_5():
    """01시부터 05시 전까지는 추가 14곳을 부르지 않는다(경계: 00:59 부름, 01:00·04:59 쉼, 05:00 부름)."""
    recorder = PassageRecorder(repo=None)
    day = datetime.datetime(2026, 6, 1, tzinfo=KST)
    due = [bool(recorder.due_stops(day.replace(hour=h, minute=m)))
           for h, m in ((0, 59), (1, 0), (4, 59), (5, 0))]
    assert due == [True, False, False, True]


def test_record_failure_is_logged_and_polling_continues():
    """통과 기록 저장이 실패해도 poller 는 계속 돌고 캐시도 갱신되며, 실패는 로그에 남는다."""
    class _Broken:
        def insert_batch(self, events):
            raise sqlite3.OperationalError("database is locked")

    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    log = logging.getLogger("bushexa.crawler.arrival_poller")
    handler = _Capture()
    log.addHandler(handler)
    try:
        repo = _Repo()
        run(_ScriptClient([BUS, [], [], BUS]), repo, PassageRecorder(_Broken()), _Clock(), 4)
    finally:
        log.removeHandler(handler)
    assert len(repo.of(STOP)) == 4
    assert [r for r in records if r.levelno == logging.ERROR and "통과 기록 실패" in r.getMessage()]


def test_no_passage_recording_without_recorder():
    """``repo`` 를 주입한 호출(기존 테스트·단발 점검)은 추가 정류장을 부르지 않는다."""
    client, clock = _ScriptClient([]), _Clock()
    run(client, _Repo(), None, clock, 2)
    assert set(client.calls) == set(SERACH_STOPS)


def test_production_wiring_records_passages(tmp_path):
    """repo 를 주입하지 않으면(운영) 설정의 DB 로 통과 기록까지 배선한다 — 배선이 빠지면 조용히 안 쌓인다."""
    class _Cfg:
        database_url = f"sqlite:///{tmp_path / 'prod.db'}"
        api_key = "k"
        data_dir = None

    client, clock = _ScriptClient([BUS, [], []]), _Clock()
    run_arrival_poller(config=_Cfg(), client=client, clock=clock, sleep=clock.sleep,
                       stop_event=threading.Event(), max_cycles=3, poll_seconds=10)
    conn = sqlite3.connect(tmp_path / "prod.db")
    assert [r[1:5] for r in rows(conn)] == [(STOP, "196000421", "513", "A")]
    assert set(PASSAGE_EXTRA_STOPS) <= set(client.calls)


def test_existing_database_gets_the_new_table(tmp_path):
    """stop_passage 가 없는 옛 DB 에 create_schema 를 다시 돌리면 테이블만 더해지고 기존 기록은 남는다."""
    conn = sqlite3.connect(tmp_path / "old.db")
    conn.execute("CREATE TABLE bus_timelog (idx VARCHAR(40), stop_id VARCHAR(20), route_id VARCHAR(20), "
                 "route_nm VARCHAR(20), vehicle_number VARCHAR(20), stop_name VARCHAR(50))")
    conn.execute("INSERT INTO bus_timelog VALUES ('20260601_07:00:00','s','r','1','v','n')")
    conn.commit()
    create_schema(conn)
    create_schema(conn)
    assert rows(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM bus_timelog").fetchone() == (1,)


def test_extra_stops_use_a_short_timeout(tmp_path, monkeypatch):
    """운영 경로(클라이언트 주입 없음)에서 추가 14곳은 시간 초과가 짧은 클라이언트로, 기존 정류장은
    기본 시간 초과로 부른다 — 추가 조회가 기존 정류장 갱신을 붙잡지 않게."""
    calls: dict[object, list[str]] = {None: [], PASSAGE_FETCH_TIMEOUT_SECONDS: []}

    class _Client:
        def __init__(self, api_key, *, timeout=None):
            self.timeout = timeout

        def fetch_arrivals_strict(self, stop_id):
            calls[self.timeout].append(stop_id)
            return []

    monkeypatch.setattr("bushexa.api_clients.ulsan_bis.UlsanBisClient", _Client)
    config = SimpleNamespace(api_key="key", database_url=f"sqlite:///{tmp_path / 'a.db'}", data_dir=tmp_path)
    clock = _Clock()
    run_arrival_poller(config, clock=clock, sleep=clock.sleep, stop_event=threading.Event(),
                       max_cycles=1, poll_seconds=10)
    assert sorted(calls[PASSAGE_FETCH_TIMEOUT_SECONDS]) == sorted(PASSAGE_EXTRA_STOPS)
    assert calls[None] == list(SERACH_STOPS)


def test_extra_round_stops_on_network_error_and_resumes(tmp_path):
    """추가 정류장에서 네트워크 오류가 나면 그 회차를 바로 멈춰 기존 정류장 갱신을 붙잡지 않고,
    다음 회차(30초 뒤)는 못 부른 곳부터 부른다. 기존 정류장 조회는 영향이 없다."""
    broken = PASSAGE_EXTRA_STOPS[2]

    class _Client(_ScriptClient):
        def fetch_arrivals_strict(self, stop_id):
            super().fetch_arrivals_strict(stop_id)
            if stop_id == broken and self.calls.count(broken) == 1:
                raise requests.exceptions.ConnectTimeout("timed out")
            return []

    client, clock = _Client([]), _Clock()
    run(client, _Repo(), PassageRecorder(StopPassageRepo(passage_db(tmp_path))), clock, 4)
    extra = [s for s in client.calls if s in PASSAGE_EXTRA_STOPS]
    assert extra[:3] == list(PASSAGE_EXTRA_STOPS[:3])
    assert extra[3:] == list(PASSAGE_EXTRA_STOPS[3:] + PASSAGE_EXTRA_STOPS[:3])
    assert all(client.calls.count(s) == 4 for s in SERACH_STOPS)


def test_extra_round_has_a_time_limit():
    """응답이 느리면(한 곳 3초) 상한 4초를 넘긴 시점에 회차를 끝낸다 — 두 곳만 부른다."""
    now = [0.0]

    class _Slow:
        def fetch_arrivals_strict(self, stop_id):
            now[0] += 3
            return []

    got = list(_fetch_extra(_Slow(), list(PASSAGE_EXTRA_STOPS), monotonic=lambda: now[0]))
    assert [s for s, _a, _e in got] == list(PASSAGE_EXTRA_STOPS[:2])
