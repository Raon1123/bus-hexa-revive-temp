"""/info 노선도 A/B 테스트 카운터 — A(개략 지도) vs B(노선별 정류장 목록).

첫 방문에 A·B 중 하나를 무작위로 보여 주고(쿠키로 유지), 날짜별로 센다.
  - 노출: 보여 줄 때마다 view_a / view_b
  - 전환: 사용자가 다른 쪽으로 넘어갈 때 switch_to_a / switch_to_b
  - 참고: 지도 조작(map_*)·목록 링크(list_link) 사용 횟수
개인 식별 정보는 저장하지 않는다(이벤트 이름과 횟수만).

저장: SQLite ``route_map_ab_counter(day, event, n)``. 기록은 UPSERT 1회
(``n = n + 1``, WAL + synchronous=NORMAL)이며, 여러 gunicorn 워커가 동시에 써도 정확하다.
쓰기 연결은 워커 프로세스마다 하나를 (pid, 경로) 키로 프로세스 수명 동안 캐시한다(``_conns``). 요청마다
열고 닫으면 마지막 연결이 닫힐 때 WAL 체크포인트가 돌아 261 ms 걸리고 유지 연결은 0.02 ms 다.
캐시에는 카운트가 아니라 파일 핸들만 있어 CLAUDE.md 규칙 4 를 어기지 않는다.
예전 ``<data_dir>/route_map_ab.json``(``{"YYYY-MM-DD": {event: count}}``) 이력은
``ensure_counter_store`` 가 한 번만 더해 옮기고, 이후 그 파일은 읽지도 쓰지도 않는다(백업으로만 남는다).
파일이 없으면 이력 0행으로 완료 표시를 남기지만, 파일이 있는데 읽거나 파싱하지 못하면 예외를 내고 표시를 남기지 않는다.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import date, timedelta
from pathlib import Path


log = logging.getLogger("bushexa.services.route_map_ab")

# 이벤트 → (방식, 설명). 이 목록 밖의 이벤트는 받지 않는다.
EVENTS: dict[str, tuple[str, str]] = {
    "view_a": ("A 지도", "노출"),
    "view_b": ("B 목록", "노출"),
    "switch_to_b": ("A 지도", "B 목록으로 전환"),
    "switch_to_a": ("B 목록", "A 지도로 전환"),
    "map_line": ("A 지도", "노선 선택(번호 칩·pill·선)"),
    "map_stop": ("A 지도", "정류장 선택"),
    "map_link": ("A 지도", "지도 패널에서 링크 이동"),
    "list_link": ("B 목록", "목록에서 링크 이동"),
}

# (노출 이벤트, 다른 쪽으로 떠난 이벤트, 이름) — 관리자 표의 방식별 전환율
ARMS = (("view_a", "switch_to_b", "A 지도"), ("view_b", "switch_to_a", "B 목록"))

VARIANTS = ("a", "b")
# 브라우저(sendBeacon)가 보낼 수 있는 이벤트. 노출(view_*)은 서버만 센다.
CLIENT_EVENTS = frozenset(EVENTS) - {"view_a", "view_b"}

KEEP_DAYS = 400


MIGRATED_KEY = "legacy_json_migrated"
_BUSY_TIMEOUT_MS = 1000

_DDL = (
    """CREATE TABLE IF NOT EXISTS route_map_ab_counter (
        day TEXT NOT NULL,
        event TEXT NOT NULL,
        n INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, event)
    )""",
    """CREATE TABLE IF NOT EXISTS route_map_ab_meta (
        key TEXT PRIMARY KEY,
        value TEXT
    )""",
)


def default_path(data_dir) -> Path:
    """예전 JSON 카운터 파일 경로(이관 원본)."""
    return Path(data_dir) / "route_map_ab.json"


def db_path_for(config) -> str:
    """카운터 DB 파일 경로. 설정의 SQLite 파일 DB 를 쓰고, 인메모리·PostgreSQL 이면 data_dir 의 파일."""
    dsn = config.database_url
    if dsn.startswith("sqlite://"):
        rest = dsn[len("sqlite://"):]
        rest = rest[1:] if rest.startswith("/") else rest
        if rest and rest != ":memory:" and not rest.startswith("file::memory"):
            return rest
    return str(Path(config.data_dir) / "route_map_ab.db")


# 워커(프로세스) 수명 연결 캐시. 카운트·요약 상태가 아니라 파일 핸들일 뿐이다(board_support 의 read 연결
# 캐시와 같은 취지). 요청마다 열고 닫으면 DB 의 마지막 연결이 닫힐 때 WAL 체크포인트(fsync)가 돌아
# 기록이 수백 ms 걸린다(실측: 열고 닫기 261 ms, 유지 연결 약 0.02 ms).
_conns: dict[tuple[int, str], sqlite3.Connection] = {}
_conns_lock = threading.Lock()


def _connect(db_path) -> sqlite3.Connection:
    """(프로세스, 경로)별 쓰기 연결. autocommit(문장 1개 = 트랜잭션 1개), busy_timeout 1초."""
    key = (os.getpid(), str(db_path))
    with _conns_lock:
        conn = _conns.get(key)
        if conn is None:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(db_path), timeout=_BUSY_TIMEOUT_MS / 1000,
                                   isolation_level=None, check_same_thread=False)
            conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA synchronous=NORMAL")
            _conns[key] = conn
        return conn


def close_connections() -> None:
    """캐시된 연결을 모두 닫는다(테스트 격리용)."""
    with _conns_lock:
        conns = list(_conns.values())
        _conns.clear()
    for c in conns:
        try:
            c.close()
        except sqlite3.Error:
            pass


def _legacy_counts(legacy_json) -> dict[tuple[str, str], int]:
    if legacy_json is None:
        return {}
    # 파일 없음은 정상(이관할 이력 없음). 읽기·파싱 실패는 예외로 올려 완료 표시가 남지 않게 한다
    # (0행 이관 + 완료 표시는 이력을 영구히 잃는다). fileio.read_json 은 둘을 구분하지 못해 쓰지 않는다.
    try:
        text = Path(legacy_json).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"legacy route_map_ab json: top-level is not an object: {legacy_json}")
    out: dict[tuple[str, str], int] = {}
    for day, bucket in data.items():
        if not isinstance(bucket, dict):
            continue
        for ev, cnt in bucket.items():
            try:
                c = int(cnt)
            except (TypeError, ValueError):
                continue
            if c > 0:
                out[(str(day), str(ev))] = c
    return out


def _create_tables(conn: sqlite3.Connection) -> None:
    for ddl in _DDL:
        conn.execute(ddl)


def window_start(today: date, days: int) -> str:
    """오늘을 포함한 최근 days일의 첫날."""
    return (today - timedelta(days=days - 1)).isoformat()


def _cutoff(today: date) -> str:
    return (today - timedelta(days=KEEP_DAYS)).isoformat()


def ensure_counter_store(conn: sqlite3.Connection, legacy_json=None) -> None:
    """테이블을 만들고(IF NOT EXISTS) 예전 JSON 이력을 정확히 한 번만 더한다. 몇 번을 불러도 안전.

    legacy_json 이 None 이면 이관 원본을 모르는 호출이므로 테이블만 만들고 완료 표시를 남기지 않는다.
    BEGIN IMMEDIATE 안에서 완료 표시를 확인하므로 워커가 동시에 기동해도 한 번만 더해진다.
    이미 기록된 (day, event) 행은 덮지 않고 합산한다.
    """
    _create_tables(conn)
    if legacy_json is None:
        return
    if conn.execute("SELECT 1 FROM route_map_ab_meta WHERE key=?", (MIGRATED_KEY,)).fetchone():
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not conn.execute("SELECT 1 FROM route_map_ab_meta WHERE key=?",
                            (MIGRATED_KEY,)).fetchone():
            conn.executemany(
                "INSERT INTO route_map_ab_counter(day, event, n) VALUES(?, ?, ?) "
                "ON CONFLICT(day, event) DO UPDATE SET n = n + excluded.n",
                [(d, e, n) for (d, e), n in _legacy_counts(legacy_json).items()],
            )
            conn.execute("INSERT INTO route_map_ab_meta(key, value) VALUES(?, '1')",
                         (MIGRATED_KEY,))
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            log.exception("route_map_ab 이관 ROLLBACK 실패")
        raise


def ensure_store(db_path, legacy_json=None, today: date | None = None) -> None:
    """앱 기동용: 연결을 열어 ``ensure_counter_store`` 를 실행한다. WAL 도 켠다.

    today 를 주면 보존 기간(KEEP_DAYS)보다 오래된 행을 지운다(요청 경로에서는 지우지 않는다).
    """
    conn = _connect(db_path)
    # 워커가 동시에 기동하면 journal_mode 전환 중의 "database is locked" 는 busy_timeout 이 듣지
    # 않을 수 있다. 짧게 재시도한다.
    for attempt in range(6):
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            ensure_counter_store(conn, legacy_json)
            if today is not None:
                conn.execute("DELETE FROM route_map_ab_counter WHERE day < ?", (_cutoff(today),))
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or attempt == 5:
                raise
            time.sleep(0.1 * (attempt + 1))


_UPSERT = ("INSERT INTO route_map_ab_counter(day, event, n) VALUES(?, ?, 1) "
           "ON CONFLICT(day, event) DO UPDATE SET n = n + 1")


def record(db_path, event: str, today: date, *, events=EVENTS) -> None:
    """이벤트 1회를 센다. ``events`` 밖의 이벤트는 ValueError(다른 A/B 테스트는 자기 목록을 넘긴다).

    테이블이 없으면(안전망) 테이블만 만들고 다시 시도한다. 이력 이관은 기동·요약 때 한다.
    """
    if event not in events:
        raise ValueError(f"unknown event: {event}")
    day = today.isoformat()
    conn = _connect(db_path)
    try:
        conn.execute(_UPSERT, (day, event))
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        _create_tables(conn)
        conn.execute(_UPSERT, (day, event))


def load_counts(db_path, legacy_json, today: date, events) -> dict:
    """보존 기간 안의 ``events`` 행만 읽는다(같은 표를 쓰는 다른 A/B 테스트의 행은 뺀다). 이관이 실패하면 로그만 남기고(완료 표시 없음) 테이블 값을 읽는다."""
    conn = _connect(db_path)
    try:
        ensure_counter_store(conn, legacy_json)
    except Exception:  # noqa: BLE001 — 깨진 JSON 때문에 관리자 화면이 막히면 안 된다
        log.exception("route_map_ab JSON 이력 이관 실패(다음 기동·조회 때 다시 시도)")
        _create_tables(conn)
    rows = conn.execute("SELECT day, event, n FROM route_map_ab_counter WHERE day >= ?",
                        (_cutoff(today),)).fetchall()
    data: dict = {}
    for day, ev, n in rows:
        if ev not in events:
            continue
        data.setdefault(day, {})[ev] = int(n)
    return data


def summary(db_path, today: date, days: int = 7, legacy_json=None, *,
            events=EVENTS, arms=ARMS) -> dict:
    """관리자 화면용 요약: 이벤트별 (최근 days일, 전체) 합계, 방식별 노출·전환·전환율."""
    data = load_counts(db_path, legacy_json, today, events)
    since = window_start(today, days)
    rows = []
    for ev, (variant, desc) in events.items():
        total = sum(int(v.get(ev, 0)) for v in data.values() if isinstance(v, dict))
        recent = sum(int(v.get(ev, 0)) for d, v in data.items()
                     if d >= since and isinstance(v, dict))
        rows.append({"event": ev, "variant": variant, "desc": desc,
                     "recent": recent, "total": total})
    daily = [
        {"day": d, **{ev: int(data[d].get(ev, 0)) for ev in events}}
        for d in sorted(data, reverse=True)[:days] if isinstance(data[d], dict)
    ]
    by = {r["event"]: r for r in rows}

    def arm(view: str, switch_away: str, name: str) -> dict:
        out = {"name": name}
        for span in ("recent", "total"):
            shown, left = by[view][span], by[switch_away][span]
            out[span] = {"views": shown, "switches": left,
                         "rate": (left / shown) if shown else None}
        return out

    return {
        "days": days,
        "rows": rows,
        "daily": daily,
        "arms": [arm(*a) for a in arms],
    }
