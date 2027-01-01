"""board_support — 게시판·도착 라우트 공용 팩토리 (리뷰 E6/altitude, #8).

세 가지 책임을 한곳에서 해결한다:

1. **timetable_provider_for** — 날짜별 시간표 선택: 특별편 지정일 > 방학 기간의 방학 표 > 평상시 표.
   특별편 지정일이면 edition provider(폴백: KeyError·FileNotFoundError 모두 평일 코드 0), 아니면
   ``regular_timetable_provider`` (방학이면 방학 표, 그 외에는 기본 get_timetable). 기존 board/busno/
   unist_timetable 3벌의 복제 래퍼를 제거하고 여기서 단 한 번 정의한다(리뷰 E6).
   D8 수정: 기존 래퍼는 KeyError만 잡았으나 edition_exists가 디렉터리 존재만 검사하므로
   부분 편성 edition에서 FileNotFoundError가 도메인 catch로 흘러 빈 행이 됐다.
   여기서는 KeyError와 FileNotFoundError 모두를 잡아 weekday 0 폴백을 보장한다.

2. **get_read_connection** — 프로세스(워커) 수명 재사용 read 연결.
   gunicorn sync 워커는 요청을 단일 스레드로 직렬 처리하므로 모듈 레벨 dict 캐시가
   안전하다(스레드 경합 없음). 매 요청마다 connect + PRAGMA 3회를 제거해 리뷰 #8에서
   지적한 cold 18.7초의 PRAGMA 비용을 없앤다. 크롤 데몬 writer와는 WAL로 공존한다.
   sqlite3 OperationalError 발생 시 1회 재연결한다. 연결을 닫지 않는 것이 의도이며
   워커 종료 시 OS가 정리한다.

3. **arrival_client** — 위 영속 연결로 BusArrivalRepo → CachedArrivalClient를 만드는
   일반 함수(contextmanager 아님 — 연결을 닫지 않으므로).
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import date
from typing import Callable

from bushexa.api_clients.cached_arrival import CachedArrivalClient
from bushexa.data.constants import ARRIVAL_CACHE_MAX_AGE_SECONDS
from bushexa.data.timetable import get_timetable, timetable_dir, vacation_timetable_dir
from bushexa.db.connection import create_connection
from bushexa.db.repo_arrival import BusArrivalRepo
from bushexa.db.schema import create_schema
from bushexa.services.crawl_settings import CrawlSettingsStore, default_crawl_settings_path
from bushexa.services.special_timetable import SpecialTimetableService, default_special_path
from bushexa.services.vacation_periods import VacationPeriodStore, default_vacation_path

log = logging.getLogger("bushexa.services.board_support")

# ---------------------------------------------------------------------------
# 모듈 레벨 읽기 전용 연결 캐시 {database_url: sqlite3.Connection}
# gunicorn sync 워커는 단일 스레드 — 동시 접근 없어 dict 캐시 안전(리뷰 #8).
# ---------------------------------------------------------------------------
_READ_CONN_CACHE: dict[str, sqlite3.Connection] = {}


def get_read_connection(database_url: str):
    """프로세스(워커) 수명 재사용 SQLite read 연결을 반환한다.

    첫 호출에서 create_connection(database_url)로 연결을 생성·캐시한다.
    이후 호출은 캐시된 연결을 그대로 반환한다(PRAGMA 재실행 없음 — 리뷰 #8).

    sqlite3.OperationalError 발생 시 1회 재연결한다. 연결을 close하지 않는 것이
    의도이며, 워커 종료(gunicorn graceful shutdown) 시 OS가 파일 핸들을 정리한다.

    WAL 모드(create_connection에서 설정)로 크롤 데몬 writer와 동시 공존한다.
    """
    conn = _READ_CONN_CACHE.get(database_url)
    if conn is not None:
        # 연결 생존 여부 확인 — 깨진 연결은 재생성.
        # SQLite 닫힌 연결은 ProgrammingError, 잠금/파일 오류는 OperationalError.
        try:
            conn.execute("SELECT 1")
            return conn
        except (sqlite3.OperationalError, sqlite3.ProgrammingError):
            log.warning("read 연결이 끊겼습니다. 재연결합니다. url=%s", database_url)
            _READ_CONN_CACHE.pop(database_url, None)

    conn = create_connection(database_url)
    # 웹이 데몬 부팅 순서에 의존하지 않게 스키마를 멱등 보장(CREATE IF NOT EXISTS).
    # 라이브 스모크(3차 웨이브 감리)에서 arrival 데몬이 한 번도 안 돈 DB의 /lite가
    # 'no such table: bus_arrival_cache'로 500 — 데몬만 create_schema를 호출하던 비대칭 제거.
    create_schema(conn)
    _READ_CONN_CACHE[database_url] = conn
    log.debug("read 연결 신규 생성 및 캐시. url=%s", database_url)
    return conn


def _reset_read_connections() -> None:
    """모듈 캐시를 비운다 — **테스트 격리 전용** (3차 웨이브 감리).

    캐시 키가 database_url이므로, 한 pytest 프로세스에서 여러 테스트가 같은
    ``sqlite:///:memory:`` URL을 쓰면 단일 인메모리 DB를 공유하게 된다(교차 오염).
    tests/conftest.py의 autouse fixture가 테스트마다 이 함수를 호출한다.
    운영 코드에서는 호출하지 말 것 — 연결 재사용(리뷰 #8)이 목적이다.
    """
    for conn in _READ_CONN_CACHE.values():
        try:
            conn.close()
        except Exception:  # noqa: BLE001 — 격리 정리 중 오류는 무시
            pass
    _READ_CONN_CACHE.clear()


def arrival_max_age_seconds(data_dir) -> float:
    """도착정보가 낡았다고 보는 나이(초). 공개 화면의 숨김과 관리자 워커 상태의 경고가 같은 값을 쓴다."""
    if data_dir is None:
        return ARRIVAL_CACHE_MAX_AGE_SECONDS
    poll = CrawlSettingsStore(default_crawl_settings_path(data_dir)).arrival_poll_seconds(0)
    return max(ARRIVAL_CACHE_MAX_AGE_SECONDS, 3 * poll)


def arrival_client(config) -> CachedArrivalClient:
    """config.database_url로 영속 read 연결을 얻어 CachedArrivalClient를 반환한다.

    연결은 get_read_connection으로 워커 수명 동안 재사용된다(close하지 않음).
    리뷰 E6: board/board_lite/unist_board/stops의 `create_connection→BusArrivalRepo
    →CachedArrivalClient→close` 배선 4벌을 여기서 단일화한다.

    ``ARRIVAL_CACHE_MAX_AGE_SECONDS``(관리자가 폴링 주기를 늘렸으면 주기의 3배) 보다 오래된 스냅샷은 내지 않는다.
    """
    conn = get_read_connection(config.database_url)
    max_age = arrival_max_age_seconds(getattr(config, "data_dir", None))
    return CachedArrivalClient(BusArrivalRepo(conn), max_age_seconds=max_age)


class _VacationProvider:
    """방학 기간의 provider. 방학 표 파일이 없는 노선은 평상시 표를 읽는다.

    파일은 있는데 그 요일·출발지가 없으면 KeyError 다(모름). 평상시 시각으로 채우면 한 노선에 두 표가 섞인다 —
    2026-12-31 의 1413 방학 표에는 UNIST 출발만 있고 꽃바위 출발이 없었다.

    ``vacation_hits`` 는 실제로 방학 표에서 읽은 노선 번호다(화면의 '방학 시간표' 표시용, 요청마다 새로 만든다).
    """

    def __init__(self):
        self.dir = vacation_timetable_dir()
        self.vacation_hits: set[str] = set()

    def __call__(self, busno, weekday, departure):
        try:
            times = get_timetable(busno, weekday, departure, dir=self.dir)
        except FileNotFoundError:
            return get_timetable(busno, weekday, departure)
        except KeyError:
            raise KeyError(f"방학 시간표에 {busno} {departure} 출발이 없습니다") from None
        self.vacation_hits.add(str(busno))
        return times


def regular_timetable_provider(config, day: date) -> Callable:
    """특별편을 뺀 ``day`` 의 provider — 방학 기간이면 방학 표, 아니면 get_timetable.

    평일·토·휴일 탭을 직접 고른 화면은 오늘 날짜를 넘겨 방학 여부만 적용한다.
    """
    if VacationPeriodStore(default_vacation_path(config.data_dir)).is_vacation(day):
        return _VacationProvider()
    return get_timetable


def timetable_provider_for(
    config,
    today: date,
    holiday_set: set[str],
) -> Callable:
    """``today``(운행일)에 맞는 시간표 provider를 반환한다.

    특별편 지정일이면 edition provider를 반환하고, 그렇지 않으면
    ``regular_timetable_provider`` (방학 표 또는 get_timetable)를 반환한다. 라우트별로 복제되던 3벌의 래퍼(board.py:57-64, busno.py:55-59,
    unist_timetable.py:56-60)를 단일화한다(리뷰 E6).

    D8 수정: 기존 래퍼는 KeyError만 잡았으나 edition_exists는 디렉터리 존재만 검사하므로
    부분 편성 edition에서 FileNotFoundError가 래퍼를 건너뛰었다. 여기서는 KeyError와
    FileNotFoundError 모두 잡아 weekday=0(평일) 폴백을 보장한다.

    Parameters
    ----------
    config :
        AppConfig. data_dir을 특별편 경로 탐색에 사용한다.
    today : date
        오늘 날짜. 특별편 배정 조회에 사용한다.
    holiday_set : set[str]
        공휴일 YYYYMMDD 문자열 집합. 현재 함수에서 직접 쓰지는 않지만 API 일관성을
        위해 시그니처에 포함한다(caller가 이미 읽은 집합을 전달하면 된다).
    """
    tt_dir = timetable_dir()
    svc = SpecialTimetableService(
        map_path=default_special_path(config.data_dir),
        timetable_dir=tt_dir,
    )
    date_str = today.strftime("%Y%m%d")
    edition_id = svc.get_edition_for_date(date_str)
    base = regular_timetable_provider(config, today)

    if edition_id and svc.edition_exists(edition_id):
        edition_dir = svc.edition_dir(edition_id)

        def _edition_provider(busno, weekday, departure, *, _dir=edition_dir):
            """특별편 provider.

            요청된 weekday 키를 먼저 시도하고 없으면 weekday=0(평일)으로 폴백한다.
            이로써 관리자가 평일 탭만 채운 에디션도 공휴일·토요일에 정상 작동한다.

            D8 수정(리뷰 D8): 폴백 분기를 두 가지로 구분한다.
            - KeyError: edition 디렉터리 내에 JSON은 있으나 weekday 키가 없음.
              → 동일 edition_dir에서 weekday=0(평일) 폴백 (기존 라우트 3벌의 동작 유지).
            - FileNotFoundError: edition 디렉터리에 해당 노선 JSON 자체가 없음 (부분 편성).
              → 특별편이 아닌 시간표(방학 기간이면 방학 표)의 weekday=0 데이터로 폴백.
              기존 래퍼(KeyError만 catch)에서 이 경로는 도메인까지 전파돼 빈 행이 됐다.
            """
            try:
                return get_timetable(busno, weekday, departure, dir=_dir)
            except KeyError:
                # edition 내 weekday 키 없음 → 같은 edition의 평일(0) 폴백 (기존 동작)
                return get_timetable(busno, 0, departure, dir=_dir)
            except FileNotFoundError:
                # D8: 노선 JSON이 edition에 없음 → 특별편이 아닌 시간표(평일-0) 폴백
                return base(busno, 0, departure)

        _edition_provider.vacation_hits = getattr(base, "vacation_hits", set())
        log.debug(
            "특별편 provider 적용: date=%s edition=%s", date_str, edition_id
        )
        return _edition_provider

    return base
