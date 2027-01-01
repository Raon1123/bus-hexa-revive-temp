"""울산 BIS 도착정보 poller (W9, ADR-010).

화면이 울산 API를 직접·빈번히 호출하면 시간 오차가 발생한다(사용자 보고). 그래서 도착정보는
**사용자 트래픽과 무관한 데몬**이 사이클 사이에 45초 간격을 두고 폴링해 ``bus_arrival_cache``에
백업하고, 화면은 그 백업본만 읽는다. 호출 빈도는 화면 요청 수가 아니라 사이클 수에만 비례한다.

graceful 종료·sleep 주입 패턴은 govtrack daemon과 동일(테스트 결정성). 정류장별 호출 실패는
로그만 남기고 다음 정류장으로 계속한다(ADR-013).

실패한 정류장은 캐시를 덮지 않는다: 클라이언트에 ``fetch_arrivals_strict`` 가 있으면 그것을 써서 오류를
'도착 버스 없음'과 구별한다(화면은 낡은 스냅샷을 ``ARRIVAL_CACHE_MAX_AGE_SECONDS`` 뒤에 숨긴다).

정류장 통과 기록(``PassageRecorder``, docs/busan-routes/04 §3.0): ``PASSAGE_STOPS``·``PASSAGE_AUX_STOPS``
의 성공 응답을 판정기에 넣어 ``stop_passage`` 에 적는다. SERACH_STOPS 밖의 14곳은 캐시에 넣지 않고
``PASSAGE_POLL_SECONDS`` 가 지난 사이클에만 끼워 부르며 야간에는 부르지 않는다. 이 정류장들은 기존 정류장을
처리한 뒤 연결 하나로 차례로 부르고, 네트워크 오류나 시간 상한에서 멈춰 다음 회차에 잇는다(``_fetch_extra``).

병렬화(E4, scatter-fetch/sequential-process): 워커 스레드는 ``fetch_arrivals`` 호출만 수행하고
결과/예외만 반환한다 — upsert·ok/last_error 집계는 메인 스레드에서 ``stops`` 순서로 순차 처리해
출력 결정성과 정류장별 격리(ADR-013)를 유지한다. 기본 ``fetch_workers=1``은 executor 없이
기존 순차 루프 그대로(배포 무변경 — 라이브 게이트 통과 전 운영자가 env로 켠다). DB 쓰기를
메인 스레드에 묶는 건 sqlite3 기본 ``check_same_thread=True`` 제약이기도 하다.
"""
from __future__ import annotations

import datetime
import itertools
import logging
import os
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import requests

from bushexa.api_clients.errors import QUOTA_EXCEEDED
from bushexa.crawler.arrival_fallback import ArrivalFallback, govtrack_positions
from bushexa.crawler.stop_passage import StopPassageDetector
from bushexa.data.constants import (
    ARRIVAL_MAX_NETWORK_ERRORS,
    MOLIT_ARRIVAL_TIMEOUT_SECONDS,
    PASSAGE_AUX_STOPS,
    PASSAGE_EXTRA_STOPS,
    PASSAGE_FETCH_BUDGET_SECONDS,
    PASSAGE_FETCH_TIMEOUT_SECONDS,
    PASSAGE_NIGHT_HOURS,
    PASSAGE_POLL_SECONDS,
    PASSAGE_STOPS,
    SERACH_STOPS,
    ULSAN_QUOTA_RECHECK_SECONDS,
)
from bushexa.services.crawl_settings import CrawlSettingsStore, default_crawl_settings_path
from bushexa.time_utils import KSTClock

logger = logging.getLogger("bushexa.crawler.arrival_poller")

# 사이클을 마친 뒤의 휴식(초). 7초(ADR-010)는 하루 약 25만 회까지 불러 울산 일일 한도 10만 회를 넘는다.
# 55초를 넘기면 호출이 한 번 실패할 때 통과 판정의 120초 간격 상한을 넘는다(PM-019).
_DEFAULT_POLL = 45.0
# E4: fetch 동시성 기본값. 1=기존 순차 루프와 동일(배포 무변경 — 게이트 방식).
# 라이브 smoke 게이트 통과 전에는 운영자가 env로 켠다(BUSHEXA_ARRIVAL_FETCH_WORKERS=4).
_DEFAULT_FETCH_WORKERS = 1


def _resolve_poll_seconds(explicit=None) -> float:
    if explicit is not None:
        return float(explicit)
    return float(os.environ.get("BUSHEXA_ARRIVAL_POLL_SECONDS", _DEFAULT_POLL))


def _resolve_fetch_workers(explicit=None) -> int:
    if explicit is not None:
        return max(1, int(explicit))
    return max(1, int(os.environ.get("BUSHEXA_ARRIVAL_FETCH_WORKERS", _DEFAULT_FETCH_WORKERS)))


def _scatter_fetch(client, stops, workers):
    """``stops`` 순서로 ``(stop_id, arrivals|None, exc|None)``를 yield한다(E4).

    워커는 fetch만 수행하고 공유 상태를 건드리지 않는다 — 예외는 future에 캡처되어
    호출자에게 값으로 전달된다(정류장별 격리, ADR-013). workers<=1이면 executor 없이
    기존 순차 호출 그대로다.
    """
    fetch = getattr(client, "fetch_arrivals_strict", None) or client.fetch_arrivals
    if workers <= 1 or len(stops) <= 1:
        for stop_id in stops:
            try:
                yield stop_id, fetch(stop_id), None
            except Exception as exc:
                yield stop_id, None, exc
        return
    with ThreadPoolExecutor(max_workers=min(workers, len(stops))) as ex:
        futures = [(stop_id, ex.submit(fetch, stop_id)) for stop_id in stops]
        for stop_id, fut in futures:
            try:
                yield stop_id, fut.result(), None
            except Exception as exc:
                yield stop_id, None, exc


def _is_quota_error(exc) -> bool:
    return getattr(exc, "result_code", None) == QUOTA_EXCEEDED


def _until_blocked(fetched, *, max_network_errors: int | None = None):
    """``fetched`` 를 그대로 넘기다가 울산이 막힌 것이 분명하면 멈춘다(나머지는 yield하지 않는다).

    일일 한도 초과(코드 22)는 남은 정류장도 같은 답이므로 바로 멈춘다. ``max_network_errors`` 를 주면
    네트워크 오류가 그만큼 이어질 때도 멈춘다 — 무응답 18곳을 모두 기다리면 한 회차가 몇 분이 된다.
    """
    network_errors = 0
    for item in fetched:
        yield item
        exc = item[2]
        if _is_quota_error(exc):
            return
        network_errors = network_errors + 1 if isinstance(exc, requests.exceptions.RequestException) else 0
        if max_network_errors is not None and network_errors >= max_network_errors:
            return


def _fetch_extra(client, stops, *, monotonic=_time.monotonic):
    """추가 정류장을 차례로 불러 ``_scatter_fetch`` 와 같은 꼴로 yield한다.

    기존 정류장 갱신을 붙잡지 않도록 첫 네트워크 오류나 시간 상한에서 멈춘다(나머지는 yield하지 않는다).
    """
    fetch = getattr(client, "fetch_arrivals_strict", None) or client.fetch_arrivals
    started = monotonic()
    for stop_id in stops:
        if monotonic() - started >= PASSAGE_FETCH_BUDGET_SECONDS:
            return
        try:
            yield stop_id, fetch(stop_id), None
        except requests.exceptions.RequestException as exc:
            yield stop_id, None, exc
            return
        except Exception as exc:
            yield stop_id, None, exc


class PassageRecorder:
    """판정기와 저장소를 잇는다. 상태는 poller 실행 하나에 속하고, 기록 실패는 로그만 남긴다."""

    def __init__(self, repo, *, detector: StopPassageDetector | None = None):
        self.repo = repo
        self.detector = detector or StopPassageDetector()
        self._watched = frozenset(PASSAGE_STOPS + PASSAGE_AUX_STOPS)
        self._extra_at = None   # 새 정류장을 마지막으로 부른 사이클 시각
        self._extra_stops = list(PASSAGE_EXTRA_STOPS)   # 다음 회차에 부를 순서

    def due_stops(self, now) -> list[str]:
        """이번 사이클에 SERACH_STOPS 뒤에 끼워 부를 정류장. 주기 전이거나 야간이면 빈 목록."""
        start, end = PASSAGE_NIGHT_HOURS
        if start <= now.hour < end:
            return []
        if self._extra_at is not None and (now - self._extra_at).total_seconds() < PASSAGE_POLL_SECONDS:
            return []
        self._extra_at = now
        return list(self._extra_stops)

    def attempted(self, stop_id: str) -> None:
        """부른 정류장을 순서 끝으로 보낸다 — 회차가 중간에 멈추면 다음 회차는 못 부른 곳부터다."""
        self._extra_stops.remove(stop_id)
        self._extra_stops.append(stop_id)

    def observe(self, stop_id: str, arrivals, at) -> None:
        """성공한 응답 하나를 반영한다. 어떤 예외도 밖으로 내지 않는다(ADR-013)."""
        if stop_id not in self._watched:
            return
        events = []
        try:
            events = self.detector.observe(stop_id, arrivals, at)
            if events:
                self.repo.insert_batch(events)
        except Exception as exc:
            logger.error("통과 기록 실패 stop=%s (계속): %s — 저장 못 한 기록: %s", stop_id, exc,
                         [(e.route_id, e.vehicle_number, e.passed_at.isoformat()) for e in events],
                         exc_info=True)


def _extra_unless_blocked(client, stops, *, blocked):
    """앞의 정류장에서 울산 한도 초과를 알았으면 추가 정류장을 부르지 않는다."""
    if stops and not blocked():
        yield from _until_blocked(_fetch_extra(client, stops))


def _build_fallback(config) -> ArrivalFallback:
    from bushexa.api_clients.tago_arrival import TagoArrivalClient
    data_dir = Path(config.data_dir)
    return ArrivalFallback(
        TagoArrivalClient(config.api_key, timeout=MOLIT_ARRIVAL_TIMEOUT_SECONDS),
        usage_path=data_dir / "molit_arrival_usage.json",
        positions=lambda now: govtrack_positions(data_dir / "govtrack_state.json", now),
    )


def _fill_from_fallback(fallback, failed, repo, clock, *, ulsan_blocked: bool) -> None:
    """울산이 답하지 않은 정류장의 캐시를 국토부 정보로 채운다. 실패해도 수집을 멈추지 않는다."""
    try:
        for stop_id, arrivals in fallback.fetch(failed, clock, ulsan_blocked=ulsan_blocked):
            repo.upsert(stop_id, [asdict(a) for a in arrivals], clock.now().isoformat())
    except Exception as exc:
        logger.error("국토부 도착정보 저장 실패(계속): %s", exc)


def run_arrival_poller(config, *, repo=None, client=None, clock=None, sleep=None,
                       stop_event=None, poll_seconds=None, stops=None,
                       max_cycles=None, on_cycle=None, status_writer=None,
                       settings_store=None, fetch_workers=None, passage=None,
                       fallback=None) -> int:
    """도착정보 poller 루프. 반환: 수행한 사이클 수. ``stop_event.set()`` 시 현재 사이클 후 종료.

    설정 파일(``crawl_settings.json``)을 매 사이클 재읽으므로 arrival 폴링 주기 변경은
    다음 사이클부터(최대 현재 주기만큼 지연) 적용된다(ADR-013).

    Parameters
    ----------
    status_writer : optional
        ArrivalStatusWriter 인스턴스. 각 사이클 결과를 기록한다.
        None이면 기록하지 않는다(기존 동작 유지 — 기존 테스트 무영향).
    fetch_workers : optional
        fetch 동시성(E4). 기본 env ``BUSHEXA_ARRIVAL_FETCH_WORKERS``(=1, 순차 —
        라이브 게이트 통과 전 배포 무변경). >1이면 fetch만 병렬, 처리는 순차.
    passage : optional
        PassageRecorder. None 이고 ``repo`` 도 주지 않았으면(운영) 같은 DB 연결로 만든다.
        ``repo`` 를 주입하면 통과 기록을 하지 않는다.
    fallback : optional
        ArrivalFallback. 울산이 실패한 정류장을 국토부 도착정보로 채운다. None 이고 ``repo``·``client`` 도
        주지 않았으면(운영) 만든다. 국토부 정보는 통과 기록에 쓰지 않는다.
    """
    clock = clock or KSTClock()
    sleep = sleep or _time.sleep
    stop_event = stop_event or threading.Event()
    stops = list(stops) if stops is not None else list(SERACH_STOPS)
    poll_seconds = _resolve_poll_seconds(poll_seconds)
    fetch_workers = _resolve_fetch_workers(fetch_workers)
    if settings_store is None:
        data_dir = getattr(config, "data_dir", None)
        if data_dir is not None:
            settings_store = CrawlSettingsStore(default_crawl_settings_path(data_dir))

    extra_client = client
    if repo is None or client is None:
        from bushexa.api_clients.ulsan_bis import UlsanBisClient
        from bushexa.db.connection import create_connection
        from bushexa.db.repo_arrival import BusArrivalRepo
        from bushexa.db.repo_passage import StopPassageRepo
        from bushexa.db.schema import create_schema
        if repo is None:
            conn = create_connection(config.database_url)
            create_schema(conn)
            repo = BusArrivalRepo(conn)
            if passage is None:
                passage = PassageRecorder(StopPassageRepo(conn))
        if client is None:
            client = UlsanBisClient(config.api_key)
            # 추가 정류장은 기존 정류장 갱신을 붙잡지 않도록 시간 초과를 짧게 둔다.
            extra_client = UlsanBisClient(config.api_key, timeout=PASSAGE_FETCH_TIMEOUT_SECONDS)
            if fallback is None:
                fallback = _build_fallback(config)

    cycles = 0
    quota_recheck_at = None   # 울산 한도 초과 중이면 다시 확인할 때
    while not stop_event.is_set():
        cycle_started = clock.now()
        ok = 0
        last_error: str | None = None
        # E4: fetch는 분산, upsert·집계는 메인 스레드에서 stops 순서로 순차(결정성 유지).
        # 울산이 일일 한도를 넘긴 동안은 부르지 않고, 확인할 때가 되면 한 곳씩 부른다(처음 막히면 거기서 멈춘다).
        over_quota = quota_recheck_at is not None
        calling = not over_quota or cycle_started >= quota_recheck_at
        extra = ([s for s in passage.due_stops(cycle_started) if s not in stops]
                 if passage and not over_quota else [])
        tried = len(stops)
        answered: set[str] = set()
        fetched = _until_blocked(
            _scatter_fetch(client, stops, 1 if over_quota else fetch_workers),
            max_network_errors=ARRIVAL_MAX_NETWORK_ERRORS if fallback is not None else None,
        ) if calling else iter(())
        if calling:
            quota_recheck_at = None
        else:
            last_error = f"울산 일일 한도 초과, {quota_recheck_at:%H:%M} 에 다시 확인"
        fetched = itertools.chain(fetched, _extra_unless_blocked(
            extra_client, extra, blocked=lambda: quota_recheck_at is not None))
        for stop_id, arrivals, fetch_exc in fetched:
            if stop_id in extra:
                tried += 1
                passage.attempted(stop_id)
            try:
                if fetch_exc is not None:
                    raise fetch_exc
                if stop_id not in extra:   # 통과 기록용 정류장은 화면이 읽지 않아 캐시에 넣지 않는다
                    payload = [asdict(a) for a in arrivals]
                    repo.upsert(stop_id, payload, clock.now().isoformat())   # 화면이 흐른 시간을 뺀다
                    answered.add(stop_id)
                    if fallback is not None:
                        fallback.ulsan_ok(stop_id, clock.now())
                ok += 1
            except Exception as exc:
                # ADR-013: 한 정류장 실패가 루프를 죽이지 않게 — 로그 후 다음 정류장.
                last_error = str(exc)
                logger.error("arrival poll 실패 stop=%s (계속): %s", stop_id, exc)
                if _is_quota_error(exc):
                    quota_recheck_at = clock.now() + datetime.timedelta(seconds=ULSAN_QUOTA_RECHECK_SECONDS)
                    logger.error("울산 일일 한도 초과 — %s 까지 부르지 않음", f"{quota_recheck_at:%H:%M}")
            if passage is not None and fetch_exc is None:
                passage.observe(stop_id, arrivals, clock.now())
        if fallback is not None:
            _fill_from_fallback(fallback, [s for s in stops if s not in answered], repo, clock,
                                ulsan_blocked=quota_recheck_at is not None)
        logger.info("arrival cycle: %d/%d 정류장 조회 성공", ok, tried)
        # 상태 기록 (주입된 writer가 있을 때만 — 기존 테스트 무영향)
        if status_writer is not None:
            try:
                status_writer.write(
                    cycle_started_at=cycle_started,
                    stops_ok=ok,
                    stops_total=tried,
                    last_error_msg=last_error,
                    **({} if fallback is None else {
                        "stops_fallback": fallback.serving,
                        "fallback_calls": fallback.calls_on(clock.now()),
                    }),
                )
            except Exception as exc:
                logger.warning("arrival status 기록 실패: %s", exc)
        if on_cycle is not None:
            on_cycle(cycles)
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        sleep(settings_store.arrival_poll_seconds(poll_seconds) if settings_store else poll_seconds)
    logger.info("arrival poller 종료(사이클 %d회 수행)", cycles)
    return cycles
